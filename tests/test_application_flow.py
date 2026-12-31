"""Rules the CLI, the API and the shared pipeline all have to follow when they write to the tracker."""
from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date
from io import StringIO
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from rich.console import Console
from typer.testing import CliRunner

from server import dependencies
from server.routers import applications, dashboard
from src import browser_apply, config, main, notifications, pipeline, tracker
from src.models import AuditReport, AuditVerdict, CoverLetter, TrackerEntry, TrackerStatus

JOB_TEXT = """Location: San Francisco, CA (Hybrid)
Requirements
- Experience with React and Python
- Experience with SQL databases
"""
URL = "https://boards.greenhouse.io/exampleco/jobs/1"


@pytest.fixture
def workspace(tmp_path, monkeypatch, sample_profile, sample_projects, sample_rules, sample_resume_config):
    """Point every path at tmp_path and use the sample YAML data."""
    monkeypatch.setattr(config, "JOBS_DIR", tmp_path / "jobs")
    monkeypatch.setattr(config, "JOBS_RAW_DIR", tmp_path / "jobs" / "raw")
    monkeypatch.setattr(config, "RESUMES_DIR", tmp_path / "resumes")
    monkeypatch.setattr(config, "COVER_LETTERS_DIR", tmp_path / "cover_letters")
    monkeypatch.setattr(config, "TRACKER_PATH", tmp_path / "jobs" / "tracker.csv")
    config.ensure_directories()
    for name, value in {
        "profile": sample_profile,
        "projects": sample_projects,
        "rules": sample_rules,
        "resume_config": sample_resume_config,
    }.items():
        monkeypatch.setattr(config, f"load_{name}", lambda value=value: value)
        monkeypatch.setattr(dependencies, f"get_{name}", lambda value=value: value)
    return tmp_path


@pytest.fixture
def pings(monkeypatch) -> list[str]:
    """Collect notifications instead of sending them."""
    sent: list[str] = []
    monkeypatch.setattr(notifications, "should_notify", lambda score: True)
    monkeypatch.setattr(
        notifications, "send_new_job_notification", lambda **kwargs: sent.append(kwargs["job_id"])
    )
    return sent


@pytest.fixture
def api(workspace, pings) -> TestClient:
    # Not server.app: that needs a token and reads the settings of the real server.
    app = FastAPI()
    app.include_router(applications.router, prefix="/api")
    app.include_router(dashboard.router, prefix="/api")
    return TestClient(app, raise_server_exceptions=False)


def _set_today(monkeypatch, day: date) -> None:
    class FakeDate(date):
        @classmethod
        def today(cls):
            return day

    for module in (tracker, pipeline, main, applications):
        monkeypatch.setattr(module, "date", FakeDate)


def _discover(api, title="Software Engineer", url=URL, source="greenhouse:exampleco", text=JOB_TEXT) -> dict:
    response = api.post("/api/applications/discover", json={
        "company": "ExampleCo", "title": title, "url": url, "raw_text": text, "source": source,
    })
    assert response.status_code == 200
    return response.json()


def _confirm(api, url=URL, text=JOB_TEXT) -> dict:
    response = api.post("/api/applications/confirm", json={
        "company": "ExampleCo", "title": "Software Engineer", "url": url, "raw_text": text,
    })
    assert response.status_code == 200
    return response.json()


def _entries() -> list[TrackerEntry]:
    return tracker.list_entries(config.TRACKER_PATH)


def _add(job_id="job-a", status=TrackerStatus.FOUND, **fields) -> None:
    tracker.add_entry(config.TRACKER_PATH, TrackerEntry(
        job_id=job_id, date_added=date.today(), company="ExampleCo", role="Software Engineer",
        status=status, **fields,
    ))


class TestDiscover:
    def test_same_posting_on_a_later_day_is_not_added_again(self, api, pings, monkeypatch):
        _set_today(monkeypatch, date(2026, 12, 28))
        first = _discover(api)
        assert first["status"] == "saved"
        assert first["job_id"] == "exampleco-software-engineer-20261228"
        tracker.update_status(config.TRACKER_PATH, first["job_id"], TrackerStatus.ARCHIVED)

        _set_today(monkeypatch, date(2026, 12, 29))
        again = _discover(api, url=URL + ".")  # the tracker stores cleaned URLs

        assert (again["status"], again["job_id"]) == ("exists", first["job_id"])
        assert len(_entries()) == 1
        assert pings == [first["job_id"]]

    def test_same_title_with_another_url_is_kept(self, api, monkeypatch):
        _set_today(monkeypatch, date(2026, 12, 28))
        results = [_discover(api, url=f"{URL}{n}", text=f"{JOB_TEXT}\nOffice {n}") for n in (1, 2, 3, 2)]
        base = "exampleco-software-engineer-20261228"
        assert [(r["job_id"], r["status"]) for r in results] == [
            (base, "saved"), (f"{base}-2", "saved"), (f"{base}-3", "saved"), (f"{base}-2", "exists"),
        ]
        raw = (config.JOBS_RAW_DIR / f"{base}.txt").read_text(encoding="utf-8")
        assert raw.endswith("Office 1")

    def test_job_added_by_hand_is_not_added_again_by_the_scraper(self, api, monkeypatch):
        _set_today(monkeypatch, date(2026, 12, 28))
        job_id = _confirm(api)["job_id"]
        _set_today(monkeypatch, date(2026, 12, 29))
        assert _discover(api) == {
            "job_id": job_id, "status": "exists", "fit_score": None,
            "recommendation": None, "reason": None, "auto_tailored": False,
        }

    def test_posting_without_url_is_not_added_twice(self, api):
        assert _discover(api, url="")["status"] == "saved"
        assert _discover(api, url="")["status"] == "exists"

    def test_new_hn_thread_with_the_same_generic_link_is_kept(self, api, monkeypatch):
        _set_today(monkeypatch, date(2026, 11, 2))
        _discover(api, title="(see post)", url="https://example.com", source="hn:1")
        _set_today(monkeypatch, date(2026, 12, 1))
        assert _discover(api, title="(see post)", url="https://example.com", source="hn:2")["status"] == "saved"

    def test_same_link_from_another_source_on_the_same_day_is_kept(self, api):
        results = [_discover(api, source=source, text=f"{JOB_TEXT}\n{source}") for source in ("hn:1", "hn:2", "hn:2")]
        first = results[0]["job_id"]
        assert [(r["job_id"], r["status"]) for r in results] == [
            (first, "saved"), (f"{first}-2", "saved"), (f"{first}-2", "exists"),
        ]
        for entry in _entries():
            assert (config.JOBS_RAW_DIR / f"{entry.job_id}.txt").read_text(encoding="utf-8").endswith(entry.source)

        assert _confirm(api)["job_id"] == first
        assert len(_entries()) == 2

    @pytest.fixture
    def discover_together(self, api, monkeypatch):
        """Discover two URLs at once: neither is saved before both have looked for a free ID."""
        real = applications.fit_scorer.score_fit
        both_scoring = threading.Barrier(2, timeout=30)

        def score_together(*args):
            both_scoring.wait()
            return real(*args)

        def run(*urls: str) -> list[dict]:
            monkeypatch.setattr(applications.fit_scorer, "score_fit", score_together)
            with ThreadPoolExecutor(2) as pool:
                return list(pool.map(lambda url: _discover(api, url=url, text=f"{JOB_TEXT}\n{url}"), urls))

        return run

    def test_two_jobs_found_at_the_same_moment_are_both_kept(self, discover_together, pings):
        results = discover_together(f"{URL}/a", f"{URL}/b")
        assert [r["status"] for r in results] == ["saved", "saved"]
        assert [tracker.get_entry(config.TRACKER_PATH, r["job_id"]).url for r in results] == [f"{URL}/a", f"{URL}/b"]
        for entry in _entries():
            assert (config.JOBS_RAW_DIR / f"{entry.job_id}.txt").read_text(encoding="utf-8").endswith(entry.url)
        assert sorted(pings) == sorted(r["job_id"] for r in results)

    def test_one_job_found_twice_at_the_same_moment_is_added_once(self, discover_together, pings):
        results = discover_together(URL, URL)
        assert sorted(r["status"] for r in results) == ["exists", "saved"]
        assert [e.job_id for e in _entries()] == pings == [results[0]["job_id"]]

    @pytest.mark.parametrize("step", [1, 2])
    def test_job_saved_between_two_tracker_steps_does_not_hide_this_one(self, api, monkeypatch, step):
        """Job /b is saved right after job /a has used the tracker for the step-th time."""
        real = tracker.tracker_lock
        uses = 0
        other: list[dict] = []

        @contextmanager
        def lock_then_let_the_other_job_in():
            nonlocal uses
            with real():
                yield
            uses += 1
            if uses == step:
                other.append(_discover(api, url=f"{URL}/b"))

        monkeypatch.setattr(tracker, "tracker_lock", lock_then_let_the_other_job_in)
        results = [_discover(api, url=f"{URL}/a"), *other]
        assert [r["status"] for r in results] == ["saved", "saved"]
        assert [tracker.get_entry(config.TRACKER_PATH, r["job_id"]).url for r in results] == [f"{URL}/a", f"{URL}/b"]


class TestConfirm:
    def test_submitted_job_stays_submitted(self, api):
        job_id = _confirm(api)["job_id"]
        tracker.update_status(config.TRACKER_PATH, job_id, TrackerStatus.SUBMITTED)

        assert _confirm(api)["version"] == 2

        [entry] = _entries()
        assert entry.status == TrackerStatus.SUBMITTED
        assert entry.latest_resume_version == 2

    def test_found_job_moves_to_prepared(self, api):
        job_id = _discover(api)["job_id"]
        assert _confirm(api, url=None)["job_id"] == job_id
        assert [e.status for e in _entries()] == [TrackerStatus.PREPARED]

    def test_another_url_does_not_overwrite_the_first_job(self, api):
        first = _confirm(api)["job_id"]
        second = _confirm(api, url=URL + "2", text=JOB_TEXT + "\nSecond office")["job_id"]
        assert second == f"{first}-2"
        assert (config.JOBS_RAW_DIR / f"{first}.txt").read_text(encoding="utf-8") == JOB_TEXT

    @pytest.mark.parametrize("typed", [f"{URL} ", f" {URL}", f"{URL}\n", f"{URL}\u00a0", f"{URL} .", f"{URL}]."])
    def test_untidy_url_does_not_make_a_new_job(self, api, pings, typed):
        assert [_confirm(api, url=typed)["version"] for _ in range(3)] == [1, 2, 3]
        assert [_discover(api, url=url)["status"] for url in (URL, typed)] == ["exists", "exists"]
        assert len(_entries()) == 1
        assert pings == []

    def test_blank_url_counts_as_no_url(self, api):
        assert [_confirm(api, url=url)["version"] for url in (" ", URL)] == [1, 2]
        assert len(_entries()) == 1

    def test_known_posting_keeps_its_row(self, api):
        # The row is from an earlier day or has a long ID that generate_job_id no longer makes.
        _add("old-id", url=URL, source="hn:1")
        assert _confirm(api, url=f"{URL}.")["job_id"] == "old-id"
        assert [(e.job_id, e.status) for e in _entries()] == [("old-id", TrackerStatus.PREPARED)]

        tracker.update_status(config.TRACKER_PATH, "old-id", TrackerStatus.SUBMITTED)
        assert _confirm(api)["version"] == 2
        assert [(e.job_id, e.status) for e in _entries()] == [("old-id", TrackerStatus.SUBMITTED)]

    def test_job_archived_for_its_age_is_shown_again(self, api, monkeypatch):
        _set_today(monkeypatch, date(2026, 12, 1))
        job_id = _discover(api)["job_id"]
        _set_today(monkeypatch, date(2026, 12, 10))
        assert api.post("/api/applications/archive-stale").json() == {"archived": 1}
        assert api.get("/api/applications/").json() == []

        assert _confirm(api)["job_id"] == job_id
        assert [(e["job_id"], e["status"]) for e in api.get("/api/applications/").json()] == [(job_id, "prepared")]
        assert _discover(api)["status"] == "exists"

    @pytest.mark.parametrize("november, december, used", [
        ("archived", "found", 1), ("rejected", "found", 1), ("found", "archived", 0),
    ])
    def test_newest_row_that_is_not_archived_is_used(self, api, monkeypatch, november, december, used):
        job_ids = []
        for source, day, status in (("hn:1", date(2026, 11, 2), november), ("hn:2", date(2026, 12, 1), december)):
            _set_today(monkeypatch, day)
            job_ids.append(_discover(api, source=source)["job_id"])
            tracker.update_status(config.TRACKER_PATH, job_ids[-1], TrackerStatus(status))

        assert [_confirm(api)["job_id"] for _ in range(2)] == [job_ids[used]] * 2
        expected = [(november, None), (december, None)]
        expected[used] = ("prepared", 2)
        assert [(e.status.value, e.latest_resume_version) for e in _entries()] == expected

    def test_old_row_without_url_is_not_reused(self, api):
        _add("old-id")
        assert _confirm(api, url=" ")["job_id"] != "old-id"
        assert len(_entries()) == 2

    def test_location_is_stored(self, api):
        _confirm(api)
        assert _entries()[0].location == "San Francisco, CA (Hybrid)"


class TestStatusIsNotRolledBack:
    """The user changes the status while slower work on the same job is running."""

    def test_rescore(self, api, monkeypatch):
        job_id = _discover(api)["job_id"]
        tracker.update_status(config.TRACKER_PATH, job_id, TrackerStatus.FOUND, fit_score=0.1)
        real = applications.fit_scorer.score_fit

        def score_while_user_archives(*args):
            tracker.update_status(config.TRACKER_PATH, job_id, TrackerStatus.ARCHIVED)
            return real(*args)

        monkeypatch.setattr(applications.fit_scorer, "score_fit", score_while_user_archives)
        assert api.post("/api/applications/rescore").json()["updated"] == 1
        assert _entries()[0].status == TrackerStatus.ARCHIVED

    def test_tailor(self, api, monkeypatch):
        job_id = _discover(api)["job_id"]
        real = applications.resume_tailor.tailor_resume

        def tailor_while_user_submits(*args):
            tracker.update_status(config.TRACKER_PATH, job_id, TrackerStatus.SUBMITTED)
            return real(*args)

        monkeypatch.setattr(applications.resume_tailor, "tailor_resume", tailor_while_user_submits)
        assert api.post(f"/api/applications/{job_id}/tailor").status_code == 200
        [entry] = _entries()
        assert (entry.status, entry.latest_resume_version) == (TrackerStatus.SUBMITTED, 1)

    def test_cover_letter(self, api, monkeypatch, sample_profile, sample_projects, sample_rules):
        job_id = _confirm(api)["job_id"]

        async def write_while_user_logs_interview(*args, **kwargs):
            tracker.update_status(config.TRACKER_PATH, job_id, TrackerStatus.INTERVIEW)
            return CoverLetter(
                job_id=job_id, company="ExampleCo", title="Software Engineer",
                intro="I am excited to apply.", body_paragraphs=[], closing="Thank you.",
            )

        monkeypatch.setattr(pipeline.cover_letter_mod, "generate_cover_letter", write_while_user_logs_interview)
        asyncio.run(
            pipeline.generate_cover_letter_for_job(job_id, sample_profile, sample_projects, sample_rules)
        )
        [entry] = _entries()
        assert entry.status == TrackerStatus.INTERVIEW
        assert entry.cover_letter_path


class TestOtherRoutes:
    def test_saving_notes_without_a_status_keeps_the_status(self, api):
        _add("job-a", status=TrackerStatus.SUBMITTED)
        for payload in ({"notes": "Called back"}, {"response_type": "recruiter_screen"}):
            assert api.put("/api/applications/job-a/status", json=payload).status_code == 200
        [entry] = _entries()
        assert (entry.status, entry.notes, entry.response_type) == (
            TrackerStatus.SUBMITTED, "Called back", "recruiter_screen",
        )
        moved = api.put("/api/applications/job-a/status", json={"status": "interview"}).json()
        assert (moved["status"], moved["notes"]) == ("interview", "Called back")

    def test_raw_text_route_stays_inside_its_folder(self, api):
        (config.JOBS_DIR / "outside.txt").write_text("private", encoding="utf-8")
        # On Windows a backslash is a path separator too.
        assert api.get("/api/applications/..%5Coutside/raw").status_code == 404

    @pytest.mark.parametrize("days", [-1, 99999999999])
    def test_archive_stale_rejects_impossible_ages(self, api, days):
        response = api.post("/api/applications/archive-stale", params={"max_age_days": days})
        assert response.status_code == 422

    def test_response_rate_never_exceeds_100_percent(self, api):
        _add("job-a", response_type="recruiter_screen")
        _add("job-b", response_date=date(2026, 12, 28))
        assert api.get("/api/dashboard/stats").json()["response_rate"] == 1.0
        _add("job-c", status=TrackerStatus.SUBMITTED)
        _add("job-d", status=TrackerStatus.GHOSTED)
        assert api.get("/api/dashboard/stats").json()["response_rate"] == 0.5

    def test_browser_apply_renders_a_missing_pdf_first(self, api, monkeypatch):
        job_id = _confirm(api)["job_id"]
        pdf = config.version_paths(job_id, 1)["pdf"]
        prefill = AsyncMock(side_effect=lambda job_id, *args, **kwargs: browser_apply.PrefillResult(
            job_id=job_id, url=URL, resume_attached=pdf.exists(),
        ))
        monkeypatch.setattr(browser_apply, "prefill_application", prefill)
        monkeypatch.setattr(pipeline.pdf_renderer, "render_pdf", AsyncMock(side_effect=RuntimeError("no Chromium")))

        failed = api.post(f"/api/applications/{job_id}/browser-apply", json={}).json()
        assert "no Chromium" in failed["error"]
        prefill.assert_not_awaited()

        async def fake_pdf(html_path, pdf_path):
            pdf_path.write_bytes(b"%PDF")
            return pdf_path

        monkeypatch.setattr(pipeline.pdf_renderer, "render_pdf", fake_pdf)
        assert api.post(f"/api/applications/{job_id}/browser-apply", json={}).json()["resume_attached"]

    @pytest.mark.parametrize("url, renders", [
        ("https://example.com/jobs/1", False),
        ("https://[example.com/jobs/1", False),
        ("https://example.com/jobs/1?gh_jid=1", True),  # a Greenhouse job on the company's own site
    ])
    def test_browser_apply_makes_no_pdf_for_an_unsupported_site(self, api, monkeypatch, url, renders):
        job_id = _confirm(api, url=url)["job_id"]
        render = AsyncMock(side_effect=RuntimeError("no Chromium"))
        monkeypatch.setattr(pipeline.pdf_renderer, "render_pdf", render)
        error = api.post(f"/api/applications/{job_id}/browser-apply", json={}).json()["error"]
        assert ("no Chromium" if renders else "Unsupported ATS") in error
        assert render.await_count == int(renders)


class TestCli:
    @pytest.fixture(autouse=True)
    def _workspace(self, workspace):
        self.job_file = workspace / "job.txt"
        self.job_file.write_text(JOB_TEXT, encoding="utf-8")

    def _run(self, *args: str, exit_code: int = 0) -> str:
        result = CliRunner().invoke(main.app, list(args))
        assert result.exit_code == exit_code, result.output
        return result.output

    def test_tailor_uses_the_given_job_on_a_later_day(self, monkeypatch):
        _set_today(monkeypatch, date(2026, 12, 27))
        self._run("ingest-job", "-f", str(self.job_file), "-c", "ExampleCo", "-t", "Software Engineer", "-u", URL)
        [found] = _entries()
        assert found.location == "San Francisco, CA (Hybrid)"

        _set_today(monkeypatch, date(2026, 12, 28))
        self._run("tailor", found.job_id)
        [prepared] = _entries()
        assert prepared.job_id == found.job_id
        assert (prepared.status, prepared.latest_resume_version) == (TrackerStatus.PREPARED, 1)

    def test_ingest_finds_the_job_again_on_a_later_day(self, monkeypatch):
        args = ("ingest-job", "-f", str(self.job_file), "-c", "ExampleCo", "-t", "Software Engineer", "-u", URL)
        _set_today(monkeypatch, date(2026, 12, 27))
        self._run(*args)
        _set_today(monkeypatch, date(2026, 12, 28))
        assert "already exists" in self._run(*args)
        assert len(_entries()) == 1

    def test_rescore_does_not_undo_a_status_change(self, monkeypatch):
        _add("job-a", fit_score=0.1)
        (config.JOBS_RAW_DIR / "job-a.txt").write_text(JOB_TEXT, encoding="utf-8")
        real = main.fit_scorer.score_fit

        def score_while_user_archives(*args):
            tracker.update_status(config.TRACKER_PATH, "job-a", TrackerStatus.ARCHIVED)
            return real(*args)

        monkeypatch.setattr(main.fit_scorer, "score_fit", score_while_user_archives)
        self._run("rescore")
        [entry] = _entries()
        assert entry.status == TrackerStatus.ARCHIVED
        assert entry.fit_score != 0.1

    def test_log_with_unknown_job_id_fails(self):
        assert "not found" in self._run("log", "nope", "submitted", exit_code=1)

    def test_status_shows_the_whole_job_id(self, monkeypatch):
        job_id = "exampleco-software-engineer-20260514"
        _add(job_id)
        output = StringIO()
        monkeypatch.setattr(tracker, "console", Console(file=output, width=140))
        self._run("status")
        assert job_id in output.getvalue()

    def test_cover_letter_pdf_with_warnings_needs_allow_warn(self, monkeypatch, sample_tailored_job):
        report = AuditReport(
            total_claims=1, passed=0, warned=1, failed=0, entries=[],
            hard_constraint_violations=[], overall_verdict=AuditVerdict.WARN,
        )
        monkeypatch.setattr(pipeline.cover_letter_mod, "audit_cover_letter", lambda *args, **kwargs: report)
        render = AsyncMock(side_effect=lambda html_path, pdf_path: pdf_path)
        monkeypatch.setattr(pipeline.pdf_renderer, "render_pdf", render)

        output = self._run("render-cover-letter-pdf", sample_tailored_job, exit_code=1)
        assert "--allow-warn" in output
        render.assert_not_awaited()
        assert not config.cover_letter_version_paths(sample_tailored_job, 1)["html"].exists()

        self._run("render-cover-letter-pdf", sample_tailored_job, "--allow-warn")
        render.assert_awaited_once()

    @pytest.fixture
    def sample_tailored_job(self, sample_profile, sample_projects, sample_rules, sample_resume_config) -> str:
        """A job with resume v001 and cover letter v001 on disk."""
        job_id = pipeline.confirm_application(
            JOB_TEXT, sample_profile, sample_projects, sample_rules, sample_resume_config,
        ).job_id
        letter = CoverLetter(
            job_id=job_id, company="ExampleCo", title="Software Engineer", resume_version=1,
            intro="I am excited to apply.", body_paragraphs=[], closing="Thank you.",
        )
        pipeline.cover_letter_mod.save_cover_letter(letter, "letter", job_id, 1)
        return job_id

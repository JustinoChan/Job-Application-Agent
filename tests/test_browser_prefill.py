"""Browser pre-fill, run against a stand-in for Playwright: no browser and no network."""
from __future__ import annotations

import asyncio
from datetime import date
from types import SimpleNamespace

import playwright.async_api
import pytest

from src import browser_apply, config, tracker
from src.models import TrackerEntry, TrackerStatus

GREENHOUSE_JOB = "https://job-boards.greenhouse.io/acme/jobs/1"
# selector -> number of matching elements on a current Greenhouse form
GREENHOUSE_FORM = {"#first_name": 1, "#last_name": 1, "#email": 1}
# its upload fields: [own id, name and label, text of the group around it]
RESUME = ["resume  Attach", "Resume/CV Attach Dropbox"]
COVER_LETTER = ["cover_letter  Attach", "Cover Letter Attach Dropbox"]
UNMARKED = [" file ", ""]


class FakeLocator:
    def __init__(self, page, selector, matches):
        self.page, self.selector, self.matches = page, selector, matches

    def nth(self, index):
        return FakeLocator(self.page, f"upload {index}", 1)

    async def evaluate_all(self, script):
        return self.page.uploads

    async def count(self):
        return self.matches

    async def fill(self, value):
        assert self.matches == 1
        self.page.filled[self.selector] = value

    async def set_input_files(self, path):
        await self.fill(path)


class FakePage:
    def __init__(self, form, uploads, status, lands_on):
        self.form, self.uploads, self.status, self.lands_on = form, uploads, status, lands_on
        self.opened, self.url, self.filled, self.closed = None, "about:blank", {}, False

    async def goto(self, url, **kwargs):
        self.opened, self.url = url, self.lands_on or url
        return SimpleNamespace(status=self.status)

    def locator(self, selector):
        return FakeLocator(self, selector, self.form.get(selector, 0))

    async def wait_for_timeout(self, ms):
        pass

    async def pause(self):
        pass

    # one object plays playwright, chromium, browser, context and page
    async def __aenter__(self):
        return SimpleNamespace(chromium=self)

    async def __aexit__(self, *exc):
        return None

    async def launch(self, **kwargs):
        return self

    new_context = launch

    async def new_page(self):
        return self

    async def close(self):
        self.closed = True


@pytest.fixture
def prefill(tmp_path, monkeypatch, sample_profile):
    """prefill(url) -> (result, page); the job has resume v001 with the given files."""
    monkeypatch.setattr(config, "RESUMES_DIR", tmp_path)
    (tmp_path / "job").mkdir()

    def run(url, form=GREENHOUSE_FORM, uploads=(RESUME, COVER_LETTER), status=200, lands_on=None, source=None,
            files=("md", "html", "pdf")):
        for ext in files:
            (tmp_path / "job" / f"resume_v001.{ext}").write_text("x")
        entry = TrackerEntry(
            job_id="job", date_added=date.today(), company="Acme", role="Engineer",
            url=url, status=TrackerStatus.FOUND, source=source,
        )
        monkeypatch.setattr(tracker, "get_entry", lambda path, job_id: entry)
        page = FakePage(form, uploads, status, lands_on)
        monkeypatch.setattr(playwright.async_api, "async_playwright", lambda: page)
        return asyncio.run(browser_apply.prefill_application("job", sample_profile)), page

    return run


@pytest.mark.parametrize("url, expected", [
    ("https://boards.greenhouse.io/acme/jobs/1", "greenhouse"),
    ("https://job-boards.eu.greenhouse.io/acme/jobs/1", "greenhouse"),
    ("https://JOBS.LEVER.CO/acme/1", "lever"),
    ("https://evil.example/jobs/greenhouse.io", None),
    ("https://greenhouse.io.evil.example/x", None),
    ("https://greenhouse.io@evil.example/x", None),
    ("https://notgreenhouse.io/x", None),
    ("https://clever.com/careers/1", None),
])
def test_only_the_real_hosts_are_supported(url, expected):
    assert browser_apply._detect_ats(url) == expected


def test_greenhouse_form_is_on_the_job_page_and_gets_the_resume(prefill):
    result, page = prefill(GREENHOUSE_JOB)
    assert page.opened == GREENHOUSE_JOB
    assert page.filled["upload 0"].endswith("resume_v001.pdf")
    assert result.resume_attached and result.paused and result.error is None


@pytest.mark.parametrize("uploads, attached_to", [
    ([COVER_LETTER, RESUME], "upload 1"),
    ([UNMARKED], "upload 0"),
    ([["", "Resume/CV"], ["", "Cover Letter"]], "upload 0"),
    ([["resume", "Resume and Cover Letter"], ["cover_letter", "Resume and Cover Letter"]], "upload 0"),
    ([["portfolio", "Resume and portfolio"], ["resume", "Resume and portfolio"]], "upload 1"),
    ([COVER_LETTER], None),
    ([["", "Cover Letter"]], None),
    ([["coverLetterUpload", ""]], None),
    ([UNMARKED, UNMARKED], None),
    ([], None),
])
@pytest.mark.parametrize("url", [GREENHOUSE_JOB, "https://jobs.lever.co/acme/1"])
def test_resume_never_goes_into_the_cover_letter_field(prefill, url, uploads, attached_to):
    result, page = prefill(url, form={"#email": 1, "input[name='email']": 1}, uploads=uploads)
    assert [key for key in page.filled if key.startswith("upload")] == ([attached_to] if attached_to else [])
    assert result.resume_attached == bool(attached_to)


def test_greenhouse_job_on_the_company_site_uses_the_greenhouse_form(prefill):
    url = "https://careers.acme.example/positions/8485116?gh_jid=8485116"
    result, page = prefill(url, source="greenhouse:acme")
    assert page.opened == "https://boards.greenhouse.io/embed/job_app?for=acme&token=8485116"
    assert result.resume_attached and result.error is None

    result, page = prefill(url, source="hn:1")
    assert page.opened is None and "Unsupported" in result.error


def test_broken_address_is_reported(prefill):
    result, page = prefill("https://[broken", source="greenhouse:acme")
    assert page.opened is None and "Unsupported" in result.error


@pytest.mark.parametrize("url, opened", [
    ("https://jobs.lever.co/acme/1", "https://jobs.lever.co/acme/1/apply"),
    ("https://jobs.lever.co/acme/1/", "https://jobs.lever.co/acme/1/apply"),
    ("https://jobs.lever.co/acme/1/apply", "https://jobs.lever.co/acme/1/apply"),
    ("https://jobs.lever.co/acme/1?lever-source=site", "https://jobs.lever.co/acme/1/apply?lever-source=site"),
    ("https://jobs.lever.co/acme/1/apply?a=1", "https://jobs.lever.co/acme/1/apply?a=1"),
    ("https://jobs.lever.co/acme/1?from=/apply", "https://jobs.lever.co/acme/1/apply?from=/apply"),
])
def test_lever_form_is_one_step_after_the_job_page(prefill, url, opened):
    result, page = prefill(url, form={"input[name='name']": 1}, uploads=[RESUME])
    assert page.opened == opened
    assert result.resume_attached and result.error is None


def test_missing_page_is_reported(prefill):
    result, page = prefill(GREENHOUSE_JOB, status=404)
    assert "404" in result.error
    assert page.filled == {} and page.closed and not result.paused


@pytest.mark.parametrize("url", [GREENHOUSE_JOB, "https://evil.example\\.greenhouse.io/acme/jobs/1"])
def test_nothing_is_typed_when_the_browser_ends_up_on_another_site(prefill, url):
    result, page = prefill(url, lands_on="https://evil.example/.greenhouse.io/acme/jobs/1")
    assert "another site" in result.error
    assert page.filled == {} and page.closed


def test_page_without_a_form_is_reported(prefill):
    result, _ = prefill(GREENHOUSE_JOB, form={}, uploads=())
    assert "No known form fields" in result.error


def test_only_a_pdf_is_ever_attached(prefill):
    result, page = prefill(GREENHOUSE_JOB, files=("md", "html"))
    assert browser_apply._latest_resume_pdf("job") is None
    assert page.opened is None and "Download PDF" in result.error

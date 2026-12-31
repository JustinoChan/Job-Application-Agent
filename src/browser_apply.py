"""Browser form-filling for Greenhouse and Lever apply pages.

Uses Playwright to open the apply page in a real browser, pre-fill
personal information from the master profile, attach the latest
tailored resume PDF, then **pause** so the user can review and click
Submit themselves. We never auto-submit.

Supported ATS platforms:
  - Greenhouse (boards.greenhouse.io, also when the job link is on the company's own site)
  - Lever      (jobs.lever.co)

Usage from the API:
    result = await prefill_application(job_id, profile)
"""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from src import config, tracker
from src.models import MasterProfile

log = logging.getLogger(__name__)


@dataclass
class PrefillResult:
    job_id: str
    url: str
    fields_filled: list[str] = field(default_factory=list)
    resume_attached: bool = False
    paused: bool = False
    error: str | None = None


def _detect_ats(url: str) -> str | None:
    # Compare the host, not the whole URL: the page gets the user's name, email and resume.
    host = urlparse(url).hostname or ""
    for domain, ats in (("greenhouse.io", "greenhouse"), ("lever.co", "lever")):
        if host == domain or host.endswith("." + domain):
            return ats
    return None


def _greenhouse_form_url(url: str, source: str | None) -> str:
    """Greenhouse's own form page for a job that links to the company's site, or "" if it is not one."""
    kind, _, board = (source or "").partition(":")
    job = parse_qs(urlparse(url).query).get("gh_jid", [""])[0]
    if kind != "greenhouse" or not board or not job.isdecimal():
        return ""
    return f"https://boards.greenhouse.io/embed/job_app?for={quote(board, safe='')}&token={job}"


def _latest_resume_pdf(job_id: str) -> Path | None:
    version = config.next_resume_version(job_id) - 1
    if version < 1:
        return None
    paths = config.version_paths(job_id, version)
    pdf = paths["pdf"]
    return pdf if pdf.exists() else None


# For each upload field: its own id, name and label, then the text of the group
# around it, if the group has no other upload field that the text may be about.
_UPLOAD_HINTS_JS = """fields => fields.map(f => {
    const labels = (f.getAttribute("aria-labelledby") ?? "").split(" ").map(id => document.getElementById(id));
    const group = f.closest("fieldset, [role=group]");
    return [
        [f.id, f.name, f.ariaLabel, ...[...f.labels, ...labels].map(l => l?.textContent)].join(" "),
        group?.querySelectorAll("input[type=file]").length === 1 ? group.textContent : "",
    ];
})"""


def _upload_kind(hint: str) -> str:
    if re.search(r"cover[\s_-]*letter|(?<![a-z])cover", hint, re.IGNORECASE):
        return "cover letter"
    return "resume" if re.search(r"r[eé]sum[eé]|(?<![a-z])cv(?![a-z])", hint, re.IGNORECASE) else ""


async def _resume_field(page):
    """The upload field marked as resume, or else the only one, unless its own marks or group say cover letter."""
    fields = page.locator("input[type='file']")
    hints = await fields.evaluate_all(_UPLOAD_HINTS_JS)
    kinds = [_upload_kind(own) for own, _ in hints]
    if "resume" not in kinds:
        kinds = [_upload_kind(own) or _upload_kind(group) for own, group in hints]
    if "resume" in kinds:
        return fields.nth(kinds.index("resume"))
    return fields.nth(0) if kinds == [""] else None


async def _fill_greenhouse(page, profile: MasterProfile, resume_path: Path | None) -> list[str]:
    filled: list[str] = []

    field_map = {
        "#first_name": profile.name.split()[0] if profile.name else "",
        "#last_name": " ".join(profile.name.split()[1:]) if profile.name else "",
        "#email": profile.email or "",
        "#phone": getattr(profile, "phone", "") or "",
    }

    for selector, value in field_map.items():
        if not value:
            continue
        try:
            el = page.locator(selector)
            if await el.count() > 0:
                await el.fill(value)
                filled.append(selector)
        except Exception:
            pass

    location_val = profile.location or ""
    if location_val:
        for sel in ["#job_application_location", "input[name*='location']"]:
            try:
                el = page.locator(sel)
                if await el.count() > 0:
                    await el.fill(location_val)
                    filled.append("location")
                    break
            except Exception:
                pass

    if resume_path and resume_path.exists():
        try:
            el = await _resume_field(page)
            if el:
                await el.set_input_files(str(resume_path))
                filled.append("resume")
        except Exception:
            pass

    education = profile.education[0] if getattr(profile, "education", None) else None
    if education:
        school = getattr(education, "school", "") or (education.get("school", "") if isinstance(education, dict) else "")
        degree = getattr(education, "degree", "") or (education.get("degree", "") if isinstance(education, dict) else "")
        for sel in ["input[name*='school']", "#education_school_name_0"]:
            try:
                el = page.locator(sel)
                if await el.count() > 0 and school:
                    await el.fill(school)
                    filled.append("school")
                    break
            except Exception:
                pass
        for sel in ["input[name*='degree']", "#education_degree_0"]:
            try:
                el = page.locator(sel)
                if await el.count() > 0 and degree:
                    await el.fill(degree)
                    filled.append("degree")
                    break
            except Exception:
                pass

    return filled


async def _fill_lever(page, profile: MasterProfile, resume_path: Path | None) -> list[str]:
    filled: list[str] = []

    field_map = {
        "input[name='name']": profile.name or "",
        "input[name='email']": profile.email or "",
        "input[name='phone']": getattr(profile, "phone", "") or "",
        "input[name='org']": "",
        "input[name='urls[LinkedIn]']": getattr(profile, "linkedin", "") or "",
        "input[name='urls[GitHub]']": getattr(profile, "github", "") or "",
    }

    for selector, value in field_map.items():
        if not value:
            continue
        try:
            el = page.locator(selector)
            if await el.count() > 0:
                await el.fill(value)
                filled.append(selector.split("'")[1] if "'" in selector else selector)
        except Exception:
            pass

    location_val = profile.location or ""
    if location_val:
        try:
            el = page.locator("input[name='location']")
            if await el.count() > 0:
                await el.fill(location_val)
                filled.append("location")
        except Exception:
            pass

    if resume_path and resume_path.exists():
        try:
            el = await _resume_field(page)
            if el:
                await el.set_input_files(str(resume_path))
                filled.append("resume")
        except Exception:
            pass

    return filled


async def prefill_application(
    job_id: str,
    profile: MasterProfile,
    *,
    url_override: str | None = None,
    headless: bool = False,
) -> PrefillResult:
    """Open the apply page, pre-fill fields, attach resume, then pause.

    The browser stays open so the user can review, fix anything, and
    click Submit themselves. Returns only after they resume or close it.
    """
    entry = tracker.get_entry(config.TRACKER_PATH, job_id)
    url = url_override or (entry.url if entry else None)
    if not url:
        return PrefillResult(job_id=job_id, url="", error="No apply URL found")

    apply_url = url
    try:
        ats = _detect_ats(url)
        if not ats:
            apply_url = _greenhouse_form_url(url, entry.source if entry else None)
            ats = _detect_ats(apply_url)
    except ValueError:  # not a valid address, for example "https://[x"
        ats = None
    if not ats:
        return PrefillResult(job_id=job_id, url=url, error=f"Unsupported ATS platform for URL: {url}")

    resume_path = _latest_resume_pdf(job_id)
    if resume_path is None:
        return PrefillResult(
            job_id=job_id, url=url,
            error="There is no PDF of the latest resume yet. Click Download PDF on the Resume tab, then try again.",
        )

    try:
        from playwright.async_api import async_playwright
    except ImportError:
        return PrefillResult(
            job_id=job_id, url=url,
            error="Playwright not installed. Run: pip install playwright && python -m playwright install chromium",
        )

    result = PrefillResult(job_id=job_id, url=url)

    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=headless)
            context = await browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
            )
            page = await context.new_page()

            # Greenhouse has the form on the job page itself; Lever has it one step further.
            parts = urlparse(url)
            path = parts.path.rstrip("/")
            if ats == "lever" and not path.endswith("/apply"):
                apply_url = parts._replace(path=path + "/apply").geturl()

            response = await page.goto(apply_url, wait_until="networkidle", timeout=30000)
            await page.wait_for_timeout(1500)

            if response and response.status >= 400:
                result.error = f"The apply page answered with HTTP {response.status}. The job may be closed."
            elif _detect_ats(page.url) != ats:
                result.error = "The job link leads to another site, so nothing was filled in. Please apply there by hand."
            if result.error:
                await browser.close()
                return result

            if ats == "greenhouse":
                result.fields_filled = await _fill_greenhouse(page, profile, resume_path)
            elif ats == "lever":
                result.fields_filled = await _fill_lever(page, profile, resume_path)

            if not result.fields_filled:
                result.error = "No known form fields were found on the page. The job may be closed."
            result.resume_attached = "resume" in result.fields_filled
            result.paused = True

            log.info(
                "browser prefill done for %s — filled %d fields, resume=%s, waiting for user",
                job_id, len(result.fields_filled), result.resume_attached,
            )

            await page.pause()
            await browser.close()

    except Exception as exc:
        result.error = str(exc)
        log.exception("browser prefill failed for %s", job_id)

    return result

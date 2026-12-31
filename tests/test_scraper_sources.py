"""Source adapters, run on small sample responses shaped like the live APIs."""
from __future__ import annotations

import time
from datetime import date, timedelta

import pytest

from scraper.sources import REGISTRY, WatchlistEntry
from scraper.sources import hn_who_is_hiring as hn
from scraper.sources._html import html_to_text


class FakeResponse:
    status_code = 200

    def __init__(self, data):
        self.data = data

    def raise_for_status(self):
        pass

    def json(self):
        return self.data


class FakePoliteness:
    """Answers every POST with `listing` and every GET with `detail`."""

    def __init__(self, detail, listing=None):
        self.detail, self.listing = detail, listing

    def get(self, http, url, **kwargs):
        return FakeResponse(self.detail)

    def post(self, http, url, **kwargs):
        return FakeResponse(self.listing)


def scrape(kind, detail, listing=None, **extras):
    entry = WatchlistEntry(kind, company_slug="acme", label="Acme", extras=extras)
    return list(REGISTRY[kind](entry, None, FakePoliteness(detail, listing)))


def test_ashby_posting_has_its_location():
    [posting] = scrape("ashby", {"jobs": [{
        "title": "Engineer", "location": "Europe", "isListed": True, "jobUrl": "https://jobs.ashbyhq.com/acme/1",
        "descriptionHtml": "<h2>Location &amp; work mode</h2><p>Remote.</p>", "publishedAt": "2026-12-01T10:00:00.000+00:00",
    }]})
    assert "\nLocation: Europe\n" in posting.raw_text
    assert posting.posted_at == date(2026, 12, 1)


def test_lever_list_items_become_lines():
    [posting] = scrape("lever", [{
        "text": "Engineer", "hostedUrl": "https://jobs.lever.co/acme/1", "categories": {"location": "Berlin"},
        "descriptionPlain": "We build things.", "createdAt": 1764583200000,
        "lists": [{"text": "Requirements", "content": "<li>BS degree in CS</li><li>Rust</li><li>C++ &amp; Go</li>"}],
    }])
    assert "Requirements\nBS degree in CS\nRust\nC++ & Go" in posting.raw_text
    assert "\nLocation: Berlin\n" in posting.raw_text
    assert posting.posted_at == date(2025, 12, 1)


@pytest.mark.parametrize("dates, expected", [
    ({"first_published": "2019-03-05T10:00:00-05:00", "updated_at": "2026-11-19T10:00:00-05:00"}, date(2019, 3, 5)),
    ({"updated_at": "2026-11-19T10:00:00-05:00"}, date(2026, 11, 19)),
    ({"first_published": "unknown", "updated_at": "2026-11-19T10:00:00-05:00"}, date(2026, 11, 19)),
])
def test_greenhouse_posted_date_is_the_first_publish_date(dates, expected):
    [posting] = scrape("greenhouse", {"jobs": [{
        "title": "Engineer", "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/1",
        "location": {"name": "Berlin"}, "content": "&lt;ul&gt;&lt;li&gt;Python&lt;/li&gt;&lt;/ul&gt;", **dates,
    }]})
    assert posting.posted_at == expected
    assert posting.raw_text == "Engineer | Acme\nLocation: Berlin\n\nPython"


@pytest.mark.parametrize("posted_on, days", [
    ("Posted Today", 0),
    ("Posted 30 Days Ago", 30),
    ("Posted 30+ Days Ago", 31),  # must fall outside the default 30-day limit
])
def test_workday_posted_date(posted_on, days):
    job = {"title": "Engineer", "externalPath": "/job/1", "locationsText": "Berlin", "postedOn": posted_on}
    [posting] = scrape(
        "workday", {"jobPostingInfo": {"jobDescription": "<p>Python</p>"}},
        listing={"total": 1, "jobPostings": [job]}, workday_host="acme.wd5.myworkdayjobs.com",
    )
    assert posting.posted_at == date.today() - timedelta(days=days)


def test_cut_off_link_text_is_replaced_by_the_full_address():
    comment = (
        'Apply: <a href="https:&#x2F;&#x2F;jobs.example.com&#x2F;acme&#x2F;a45da573?a=1&amp;b=2" rel="nofollow">'
        "https:&#x2F;&#x2F;jobs.example.com&#x2F;acme&#x2F;a45...</a> now"
    )
    assert html_to_text(comment) == "Apply: https://jobs.example.com/acme/a45da573?a=1&b=2 now"
    assert html_to_text('<a href="https://example.com/x">Read more...</a>') == "Read more..."


def test_broken_links_do_not_slow_the_clean_up():
    start = time.perf_counter()
    html_to_text('<a href="' * 3000)
    assert time.perf_counter() - start < 1


@pytest.mark.parametrize("header, title, location", [
    ("Acme | Software Engineer, Backend | NYC | Full-time", "Software Engineer, Backend", ""),
    ("Acme | Software Engineer Intern | Remote", "Software Engineer Intern", "Remote"),
    ("Acme | Smart Contract Engineer | Remote", "Smart Contract Engineer", "Remote"),
    ("Acme | Senior Backend Engineer | San Francisco, CA | $150k", "Senior Backend Engineer", "San Francisco, CA"),
    ("Acme | https://radar.com | Remote", "(see post)", "Remote"),
    ("Acme | https://radar.ai | Data Engineer | Remote", "Data Engineer", "Remote"),
    ("Acme | Remote | Full-time", "(see post)", "Remote"),
    ("Acme | Remote (US engineering team) | Software Engineer", "Software Engineer", "Remote (US engineering team)"),
    ("Acme | Hybrid, NYC data team | Backend Engineer", "Backend Engineer", "Hybrid, NYC data team"),
    ("Acme | Remote US engineering team | Full-time", "(see post)", "Remote US engineering team"),
    ("Acme | Remote Backend Engineer | Berlin, Germany", "Remote Backend Engineer", "Berlin, Germany"),
    ("Acme | Hybrid Cloud Architect | On-site", "Hybrid Cloud Architect", "On-site"),
    ("Acme | Remote Frontend Developers | US", "Remote Frontend Developers", "US"),
    ("Acme | New York, NY (head office) | Software Engineer", "Software Engineer", "New York, NY (head office)"),
    ("Acme | Software Engineer | London, UK (engineering HQ)", "Software Engineer", "London, UK (engineering HQ)"),
    ("Acme | Boston (hybrid, data team) | Data Engineer", "Data Engineer", "Boston (hybrid, data team)"),
    ("Acme | Berlin, Germany - AI lab | Backend Engineer", "Backend Engineer", "Berlin, Germany - AI lab"),
    ("Acme | London, UK (AI lab) | Full-time", "(see post)", "London, UK (AI lab)"),
    ("Acme | Fully remote, data team in EU | Backend Engineer", "Backend Engineer", "Fully remote, data team in EU"),
    ("Acme | US citizens only (security clearance) | Data Engineer", "Data Engineer",
     "US citizens only (security clearance)"),
    ("Acme | Full-time (staff or contract) | Backend Engineer", "Backend Engineer", ""),
    ("Acme | Arlington, VA, active security clearance | SWE", "SWE", "Arlington, VA, active security clearance"),
    ("Acme | Head office: London, UK | Product Owner", "Product Owner", "Head office: London, UK"),
    ("Acme | Research, ML, infra | Remote", "Research, ML, infra", "Remote"),
    ("Acme | Multiple roles (engineering, data) | Remote", "Multiple roles (engineering, data)", "Remote"),
    ("Acme | Software Engineers (ML, backend) | Remote", "Software Engineers (ML, backend)", "Remote"),
])
def test_hn_header(header, title, location):
    assert hn._parse_header(header) == ("Acme", title, location)

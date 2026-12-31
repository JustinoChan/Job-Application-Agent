from __future__ import annotations

import pytest

from src.job_parser import (
    _extract_bullet_lines,
    _extract_company_and_title,
    _extract_location,
    _term_re,
    parse_job_description,
)
from tests.conftest import AMAZON_JOB_TEXT, JAVA_JOB_TEXT, REACT_JOB_TEXT


class TestCompanyTitleParsing:
    def test_pipe_separator(self):
        company, title = _extract_company_and_title("Software Engineer - New Grad | ExampleCo")
        assert company == "ExampleCo"
        assert title == "Software Engineer - New Grad"

    def test_at_separator(self):
        company, title = _extract_company_and_title("Backend Engineer at Google")
        assert company == "Google"
        assert title == "Backend Engineer"

    def test_dash_separator_no_pipe(self):
        company, title = _extract_company_and_title("Software Engineer - Google")
        assert company == "Google"
        assert title == "Software Engineer"

    def test_dash_in_title_with_pipe(self):
        """Hyphens in the title should not split when pipe is present."""
        company, title = _extract_company_and_title("Software Engineer - New Grad | Acme Corp")
        assert company == "Acme Corp"
        assert "New Grad" in title

    def test_unknown_fallback(self):
        company, title = _extract_company_and_title("Just some random text")
        assert title == "Just some random text"

    def test_empty_input(self):
        company, title = _extract_company_and_title("")
        assert company == "Unknown"
        assert title == "Unknown"


class TestJobParsing:
    def test_react_job_extracts_keywords(self, sample_profile, sample_projects, sample_rules):
        job = parse_job_description(REACT_JOB_TEXT, sample_profile, sample_projects, sample_rules)
        kw_lower = {k.lower() for k in job.extracted_keywords}
        assert "react" in kw_lower or "react.js" in kw_lower
        assert "python" in kw_lower
        assert "sql" in kw_lower
        assert "git" in kw_lower

    def test_react_job_has_requirements(self, sample_profile, sample_projects, sample_rules):
        job = parse_job_description(REACT_JOB_TEXT, sample_profile, sample_projects, sample_rules)
        assert len(job.requirements) > 0
        assert len(job.nice_to_haves) > 0

    def test_java_job_extracts_unknown_skills(self, sample_profile, sample_projects, sample_rules):
        """Skills not in the candidate's profile should still be extracted."""
        job = parse_job_description(JAVA_JOB_TEXT, sample_profile, sample_projects, sample_rules)
        kw_lower = {k.lower() for k in job.extracted_keywords}
        assert "spring boot" in kw_lower or "spring" in kw_lower
        assert "kubernetes" in kw_lower
        assert "docker" in kw_lower
        assert "kafka" in kw_lower or "aws" in kw_lower

    def test_amazon_style_sections_ignore_page_chrome(self, sample_profile, sample_projects, sample_rules):
        job = parse_job_description(AMAZON_JOB_TEXT, sample_profile, sample_projects, sample_rules)

        requirement_text = "\n".join(req.text for req in job.requirements)
        nice_text = "\n".join(req.text for req in job.nice_to_haves)
        responsibility_text = "\n".join(job.responsibilities)

        assert "Experience with at least one general-purpose programming language" in requirement_text
        assert "Experience with one or more of the following" in nice_text
        assert "Design and develop scalable solutions" in responsibility_text
        assert "Skip to main content" not in requirement_text
        assert "Home" not in requirement_text
        assert "Sign out" not in requirement_text

    def test_company_override(self, sample_profile, sample_projects, sample_rules):
        job = parse_job_description(
            REACT_JOB_TEXT, sample_profile, sample_projects, sample_rules,
            company_override="OverrideCo",
        )
        assert job.company == "OverrideCo"

    def test_location_extraction(self, sample_profile, sample_projects, sample_rules):
        job = parse_job_description(REACT_JOB_TEXT, sample_profile, sample_projects, sample_rules)
        assert job.location is not None
        assert "San Francisco" in job.location or "Hybrid" in job.location

    def test_same_posting_twice_compiles_no_new_patterns(self, sample_profile, sample_projects, sample_rules):
        """There are more skill terms than Python's own regex cache holds, so the parser needs its own."""
        parse_job_description(REACT_JOB_TEXT, sample_profile, sample_projects, sample_rules)
        compiled = _term_re.cache_info().misses
        parse_job_description(REACT_JOB_TEXT, sample_profile, sample_projects, sample_rules)
        assert _term_re.cache_info().misses == compiled


@pytest.mark.parametrize("line, expected", [
    ("5+ years of Python experience", "5+ years of Python experience"),
    ("3-5 years with Django", "3-5 years with Django"),
    ("401(k) match", "401(k) match"),
    ("24/7 on-call", "24/7 on-call"),
    (".NET", ".NET"),
    ("- 5+ years of Python", "5+ years of Python"),
    ("• Python", "Python"),
    ("* Python", "Python"),
    ("+ Python", "Python"),
    ("1. Python", "Python"),
    ("2) Rust", "Rust"),
])
def test_bullet_marks_are_removed_but_numbers_stay(line, expected):
    assert _extract_bullet_lines(line) == [expected]


def test_leftover_marks_without_text_are_dropped():
    assert _extract_bullet_lines("Python\n.\n-\n1.\n12\nRust") == ["Python", "Rust"]


@pytest.mark.parametrize("text, expected", [
    ("Location: Berlin, Germany\nPython", "Berlin, Germany"),
    ("Location\nBerlin, Germany\nPython", "Berlin, Germany"),
    ("Location\n- Berlin, Germany\nPython", "Berlin, Germany"),
    ("Location(s): Berlin or Paris", "Berlin or Paris"),
    ("Office Location - Berlin", "Berlin"),
    ("Office Location: remote", "remote"),
    ("Location-based pay\nAustin, TX", "Austin, TX"),
    ("Location & work mode\nThis role is based in Europe. You can work from anywhere.", "Europe"),
    ("This role is based in San Francisco, CA. We use a hybrid work model.", "San Francisco, CA"),
    ("Candidates based in the U.S. or Canada", "the U.S. or Canada"),
    ("Relocation assistance may be available.\nAustin, TX", "Austin, TX"),
    ("Canvas-based interfaces\nAustin, TX", "Austin, TX"),
    ("This role is based in St. Louis, MO. We offer hybrid work.", "St. Louis, MO"),
    ("Our office is located in Ft. Worth, TX", "Ft. Worth, TX"),
    ("Workplace & Location\nSeoul, South Korea", "Seoul, South Korea"),
    ("Primary Work Location\nAustin, Texas", "Austin, Texas"),
    ("Location\nÖrebro, Sweden", "Örebro, Sweden"),
    ("**Location**: Berlin, Germany", "Berlin, Germany"),
    ("**Location:** Berlin, Germany", "Berlin, Germany"),
    ("Location (hybrid): Berlin, Germany", "Berlin, Germany"),
    ("Work location remote within Canada", "remote within Canada"),
    ("Location\nhybrid, 2 days in Berlin", "hybrid, 2 days in Berlin"),
    ("Location\n100% Remote (US)", "100% Remote (US)"),
    ("Work location fully remote within Canada", "fully remote within Canada"),
    ("Location\n12 Example Street, Berlin", "12 Example Street, Berlin"),
    ("Based in: Berlin", "Berlin"),
    ("**Located in:** Berlin", "Berlin"),
    ("Locations\nJob categories\nRemote", "Remote"),
])
def test_location_is_not_taken_from_headings_or_whole_sentences(text, expected):
    assert _extract_location(text) == expected

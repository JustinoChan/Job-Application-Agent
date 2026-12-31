from __future__ import annotations

import pytest

from src.fit_scorer import score_fit
from src.job_parser import parse_job_description
from src.models import JobPosting, JobRequirement
from tests.conftest import AMAZON_JOB_TEXT, JAVA_JOB_TEXT, REACT_JOB_TEXT


class TestFitScoring:
    def test_react_job_scores_moderate_or_strong(self, sample_profile, sample_projects, sample_rules):
        job = parse_job_description(REACT_JOB_TEXT, sample_profile, sample_projects, sample_rules)
        fit = score_fit(job, sample_profile, sample_projects, sample_rules)
        assert fit.recommendation in ("moderate", "strong")
        assert fit.overall_score >= 0.4

    def test_java_job_scores_weak_or_skip(self, sample_profile, sample_projects, sample_rules):
        """A senior Java/Spring/K8s/AWS role should score low for a new grad with no Java focus."""
        job = parse_job_description(JAVA_JOB_TEXT, sample_profile, sample_projects, sample_rules)
        fit = score_fit(job, sample_profile, sample_projects, sample_rules)
        assert fit.recommendation in ("weak", "skip")
        assert fit.overall_score < 0.50

    def test_java_job_missing_requirements_not_empty(self, sample_profile, sample_projects, sample_rules):
        """Spring Boot, Kubernetes, Docker, AWS etc should show as missing."""
        job = parse_job_description(JAVA_JOB_TEXT, sample_profile, sample_projects, sample_rules)
        fit = score_fit(job, sample_profile, sample_projects, sample_rules)
        missing_lower = {m.lower() for m in fit.missing_required}
        assert len(missing_lower) >= 3
        has_infra_missing = any(
            term in missing_lower
            for term in ["spring boot", "spring", "kubernetes", "docker", "aws", "kafka"]
        )
        assert has_infra_missing, f"Expected infra skills in missing, got: {fit.missing_required}"

    def test_react_job_project_relevance(self, sample_profile, sample_projects, sample_rules):
        """Capstone (React/Django) should score higher than Search Engine for a React job."""
        job = parse_job_description(REACT_JOB_TEXT, sample_profile, sample_projects, sample_rules)
        fit = score_fit(job, sample_profile, sample_projects, sample_rules)
        scores_by_id = {ps.project_id: ps.relevance_score for ps in fit.project_scores}
        assert scores_by_id["capstone-archive"] > scores_by_id["search-engine"]

    def test_skill_match_rate_bounded(self, sample_profile, sample_projects, sample_rules):
        job = parse_job_description(REACT_JOB_TEXT, sample_profile, sample_projects, sample_rules)
        fit = score_fit(job, sample_profile, sample_projects, sample_rules)
        assert 0.0 <= fit.skill_match_rate <= 1.0
        assert 0.0 <= fit.nice_to_have_match_rate <= 1.0
        assert 0.0 <= fit.overall_score <= 1.0

    def test_any_of_language_requirement_does_not_require_every_language(
        self, sample_profile, sample_projects, sample_rules
    ):
        job = parse_job_description(AMAZON_JOB_TEXT, sample_profile, sample_projects, sample_rules)
        fit = score_fit(job, sample_profile, sample_projects, sample_rules)

        assert "Python" in [match.skill for match in fit.skill_matches if match.matched]
        assert "Rust" not in fit.missing_required
        assert "Go" not in fit.missing_required
        assert "C#" not in fit.missing_required

    def test_amazon_admin_and_education_requirements_do_not_pollute_missing(
        self, sample_profile, sample_projects, sample_rules
    ):
        job = parse_job_description(AMAZON_JOB_TEXT, sample_profile, sample_projects, sample_rules)
        fit = score_fit(job, sample_profile, sample_projects, sample_rules)
        missing_text = "\n".join(fit.missing_required)

        assert "18 years" not in missing_text
        assert "bachelor" not in missing_text.lower()
        assert "Skip to main content" not in missing_text

    @pytest.mark.parametrize("requirement, matched", [
        ("Bachelor's degree in Computer Science", True),
        ("Bachelors or equivalent experience", True),
        ("B.S. or higher", True),
        ("Undergrad or graduate degree in Computer Science", True),
        ("Bachelor's or Master's degree", True),
        ("CS degree or equivalent experience", True),
        ("4-year degree", True),
        ("Degree in Computer Science and ability to master new tools", True),
        ("PhD degree in Machine Learning required", False),
        ("Master's degree in Computer Science or Electrical Engineering", False),
        ("M.S. degree required", False),
        ("MBA degree required", False),
        ("M.Eng. degree required", False),
        ("Postgraduate degree required", False),
        ("High degree of proficiency in Rust, Kubernetes and Go", False),
    ])
    def test_only_bachelor_level_lines_match_a_bachelor(
        self, requirement, matched, sample_profile, sample_projects, sample_rules
    ):
        assert _matches_degree(requirement, sample_profile, sample_projects, sample_rules) is matched

    @pytest.mark.parametrize("requirement", [
        "BS/MS in Computer Science with 3+ years of experience in Go, Rust and Kubernetes",
        "B.S. in Computer Science or equivalent, with experience in Go, Rust and Kubernetes",
    ])
    def test_degree_abbreviation_does_not_hide_missing_skills(
        self, requirement, sample_profile, sample_projects, sample_rules
    ):
        job = JobPosting(raw_text="", requirements=[
            JobRequirement(text=requirement, keywords=["Go", "Rust", "Kubernetes"]),
        ])
        fit = score_fit(job, sample_profile, sample_projects, sample_rules)
        assert [m.skill for m in fit.skill_matches if m.matched] == ["Bachelor's degree"]
        assert fit.missing_required == ["Go", "Rust", "Kubernetes"]

    @pytest.mark.parametrize("requirement, missing", [
        ("Bachelor's degree and Kubernetes proficiency", ["Kubernetes"]),
        ("Bachelor's degree in Computer Science or related field, with Python and Kubernetes", ["Kubernetes"]),
        ("Ph.D. degree required, with Python and Kubernetes", ["Doctorate", "Kubernetes"]),
        ("Bachelor's degree and experience with at least one of Python, Go or Rust", []),
        ("Bachelor's degree in Statistics, Data Science, Machine Learning or equivalent training", []),
    ])
    def test_skills_on_a_degree_line_are_scored(
        self, requirement, missing, sample_profile, sample_projects, sample_rules
    ):
        job = parse_job_description(
            f"Engineer | ExampleCo\n\nRequirements\n- {requirement}\n", sample_profile, sample_projects, sample_rules)
        fit = score_fit(job, sample_profile, sample_projects, sample_rules)
        assert sorted(fit.missing_required) == missing

    @pytest.mark.parametrize("degree, lowest_missed", [
        (None, 1),
        ("A.S. Computer Science", 2),
        ("Associate of Science", 2),
        ("B.S. Computer Science", 3),
        ("Licenciatura en Informatica", 3),  # unknown wording counts as a bachelor's
        ("MS Computer Science", 4),
        ("Master of Science", 4),
        ("Ph.D. Computer Science", 5),
    ])
    def test_degree_match_compares_levels(
        self, degree, lowest_missed, sample_profile, sample_projects, sample_rules
    ):
        if degree:
            sample_profile.education[0].degree = degree
        else:
            sample_profile.education = []
        for level, requirement in [
            (1, "Associate degree required"),
            (1, "Associate's or Bachelor's degree"),
            (2, "Bachelor's degree required"),
            (2, "BS/MS in Computer Science"),
            (2, "BS, MS or PhD in Computer Science"),
            (2, "Degree in Computer Science, Master's preferred"),
            (3, "Master's degree required"),
            (3, "MS or PhD in Computer Science"),
            (3, "Advanced degree in Computer Science"),
            (4, "Ph.D. degree required"),
            (4, "PhD in Computer Science"),
        ]:
            matched = _matches_degree(requirement, sample_profile, sample_projects, sample_rules)
            assert matched is (level < lowest_missed), requirement

    @pytest.mark.parametrize("requirement", [
        "Certified Scrum Master",
        "Experience with MS Office",
        "Must live in MA or NY",
        "Mentor associates and senior engineers",
    ])
    def test_other_lines_do_not_ask_for_a_degree(self, requirement, sample_profile, sample_projects, sample_rules):
        job = JobPosting(raw_text="", requirements=[JobRequirement(text=requirement)])
        assert score_fit(job, sample_profile, sample_projects, sample_rules).missing_required == [requirement]

    def test_css_does_not_count_as_c(self, sample_profile, sample_projects, sample_rules):
        job = JobPosting(raw_text="", requirements=[
            JobRequirement(text="Strong C programming skills", keywords=["C"]),
            JobRequirement(text="Experience with REST APIs", keywords=["REST APIs"]),
        ])
        fit = score_fit(job, sample_profile, sample_projects, sample_rules)
        assert fit.missing_required == ["C"]


def _matches_degree(requirement, profile, projects, rules) -> bool:
    job = JobPosting(raw_text="", requirements=[JobRequirement(text=requirement)])
    fit = score_fit(job, profile, projects, rules)
    return any(m.matched and m.source == "profile education" for m in fit.skill_matches)

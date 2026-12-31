from __future__ import annotations

import pytest

from src.claim_auditor import audit_resume, find_numbers
from src.fit_scorer import score_fit
from src.job_parser import parse_job_description
from src.models import (
    AuditVerdict,
    FitScore,
    JobPosting,
    SelectedFact,
    SkillSet,
    TailoredProject,
    TailoredResume,
)
from src.resume_tailor import tailor_resume
from tests.conftest import REACT_JOB_TEXT


class TestClaimAuditor:
    def test_valid_resume_passes_audit(
        self, sample_profile, sample_projects, sample_rules, sample_resume_config
    ):
        job = parse_job_description(REACT_JOB_TEXT, sample_profile, sample_projects, sample_rules)
        fit = score_fit(job, sample_profile, sample_projects, sample_rules)
        tailored = tailor_resume(job, fit, sample_profile, sample_projects, sample_resume_config, sample_rules)
        report = audit_resume(tailored, sample_projects, sample_profile, sample_rules)

        assert report.overall_verdict == AuditVerdict.PASS
        assert report.failed == 0
        assert report.total_claims > 0

    def test_fake_fact_fails_audit(
        self, sample_profile, sample_projects, sample_rules, sample_resume_config
    ):
        """A resume with a fabricated bullet should fail the audit."""
        job = parse_job_description(REACT_JOB_TEXT, sample_profile, sample_projects, sample_rules)
        fit = score_fit(job, sample_profile, sample_projects, sample_rules)
        tailored = tailor_resume(job, fit, sample_profile, sample_projects, sample_resume_config, sample_rules)

        tailored.selected_projects.append(TailoredProject(
            project_id="capstone-archive",
            name="Capstone Project Archive",
            stack=["React.js"],
            selected_facts=[
                SelectedFact(
                    fact_id="fake-fact-99",
                    project_id="capstone-archive",
                    original_text="Deployed production application to AWS with Kubernetes orchestration.",
                    relevance_score=1.0,
                ),
            ],
        ))

        report = audit_resume(tailored, sample_projects, sample_profile, sample_rules)
        assert report.overall_verdict == AuditVerdict.FAIL
        assert report.failed >= 1

    def test_nonexistent_project_fails(
        self, sample_profile, sample_projects, sample_rules, sample_resume_config
    ):
        job = parse_job_description(REACT_JOB_TEXT, sample_profile, sample_projects, sample_rules)
        fit = score_fit(job, sample_profile, sample_projects, sample_rules)
        tailored = tailor_resume(job, fit, sample_profile, sample_projects, sample_resume_config, sample_rules)

        tailored.selected_projects.append(TailoredProject(
            project_id="nonexistent-project",
            name="Fake Project",
            stack=["Magic"],
            selected_facts=[
                SelectedFact(
                    fact_id="fake-01",
                    project_id="nonexistent-project",
                    original_text="Did something impressive.",
                    relevance_score=1.0,
                ),
            ],
        ))

        report = audit_resume(tailored, sample_projects, sample_profile, sample_rules)
        assert report.overall_verdict == AuditVerdict.FAIL

    def test_all_facts_have_source_references(
        self, sample_profile, sample_projects, sample_rules, sample_resume_config
    ):
        """Every selected fact should have a valid fact_id and project_id."""
        job = parse_job_description(REACT_JOB_TEXT, sample_profile, sample_projects, sample_rules)
        fit = score_fit(job, sample_profile, sample_projects, sample_rules)
        tailored = tailor_resume(job, fit, sample_profile, sample_projects, sample_resume_config, sample_rules)

        for proj in tailored.selected_projects:
            for fact in proj.selected_facts:
                assert fact.fact_id, "fact_id should not be empty"
                assert fact.project_id, "project_id should not be empty"
                assert fact.original_text, "original_text should not be empty"

    @pytest.mark.parametrize(
        "bullet, verdict",
        [
            ("Developed a search engine in Python capable of indexing and querying over 56,000 web pages.", AuditVerdict.PASS),
            ("Developed a search engine in Python capable of indexing and querying over 56,000  web pages. ", AuditVerdict.PASS),
            ("Developed a search engine in Python capable of indexing and querying over 56,000 web pages", AuditVerdict.WARN),
            ("Developed a search engine in Go capable of indexing and querying over 56,000 web pages.", AuditVerdict.WARN),
            ("Developed a search engine in Python capable of indexing and querying over 560,000 web pages.", AuditVerdict.FAIL),
            ("Developed a search engine in Python capable of indexing and querying over 156,000 web pages.", AuditVerdict.FAIL),
            ("Developed a search engine in Python capable of indexing and querying over 56 million web pages.", AuditVerdict.FAIL),
        ],
    )
    def test_only_an_unchanged_bullet_passes(
        self, bullet, verdict, sample_profile, sample_projects, sample_rules
    ):
        report = audit_resume(_resume(bullet), sample_projects, sample_profile, sample_rules)
        assert report.overall_verdict == verdict
        if verdict == AuditVerdict.FAIL:
            assert "Numbers differ" in report.entries[0].reason

    @pytest.mark.parametrize("source, resume, verdict", [
        ("by -10% overall", "by +10% overall", AuditVerdict.FAIL),
        ("by -10% overall", "by 10% overall", AuditVerdict.FAIL),
        ("by 10% overall", "by +10% overall", AuditVerdict.WARN),
        ("by -10% overall", "by \u221210% overall", AuditVerdict.WARN),
        ("for 3 - 5 users", "for 3-5 users", AuditVerdict.WARN),
        ("in 2020-2021", "in 2020 -2021", AuditVerdict.WARN),
    ])
    def test_a_changed_sign_fails(self, source, resume, verdict, sample_profile, sample_projects, sample_rules):
        text = "Changed the page load time of the Python search engine {}."
        sample_projects[1].facts[0].text = text.format(source)
        report = audit_resume(_resume(text.format(resume)), sample_projects, sample_profile, sample_rules)
        assert report.overall_verdict == verdict

    @pytest.mark.parametrize("text, value", [
        ("56K", 56_000),
        ("$5 M.", 5_000_000),
        ("5\u00a0million", 5_000_000),
        ("1.5B users", 1_500_000_000),
        ("$2bn", 2_000_000_000),
        ("10+ million users", 10_000_000),
        ("a 2-million-record dataset", 2_000_000),
        ("a 5-month project", 5),
        ("5+ years", 5),
        ("June 2027 B.S. Computer Science", 2027),
        ("June 2027 M.Eng.", 2027),
        ("Summer 2027\nB. Tech or M. Tech", 2027),
    ])
    def test_degree_initials_do_not_scale_a_number(self, text, value):
        assert [v for _, v in find_numbers(text)] == [value]

    def test_profile_never_claim_is_enforced(self, sample_profile, sample_projects, sample_rules):
        fact = sample_projects[1].facts[0]
        fact.text = "Deployed the app with Docker."
        assert audit_resume(
            _resume(fact.text), sample_projects, sample_profile, sample_rules
        ).overall_verdict == AuditVerdict.PASS

        sample_profile.constraints.never_claim = ["Docker"]
        report = audit_resume(_resume(fact.text), sample_projects, sample_profile, sample_rules)
        assert report.overall_verdict == AuditVerdict.FAIL
        assert any("Docker" in v for v in report.hard_constraint_violations)

    def test_never_claim_c_does_not_block_cpp(self, sample_profile, sample_projects, sample_rules):
        sample_profile.constraints.never_claim = ["C"]
        for bullet, blocked in [("Built a parser in C++.", False), ("Built a parser in C.", True)]:
            sample_projects[1].facts[0].text = bullet
            report = audit_resume(_resume(bullet), sample_projects, sample_profile, sample_rules)
            assert bool(report.hard_constraint_violations) is blocked

    @pytest.mark.parametrize(
        "bullet, blocked",
        [
            ("Improved the network experience for remote users.", False),
            ("Standardised the React framework experience.", False),
            ("Mentored two interns on React.", False),
            ("Gained work experience with React.", True),
            ("Completed two internships with React.", True),
        ],
    )
    def test_forbidden_phrases_match_whole_words(
        self, bullet, blocked, sample_profile, sample_projects, sample_rules
    ):
        sample_projects[1].facts[0].text = bullet
        report = audit_resume(_resume(bullet), sample_projects, sample_profile, sample_rules)
        assert bool(report.hard_constraint_violations) is blocked

    def test_skills_and_stack_must_still_be_in_the_source(
        self, sample_profile, sample_projects, sample_rules
    ):
        """An older version must not render a skill that was removed from the YAML since."""
        tailored = _resume(sample_projects[1].facts[0].text)
        tailored.reordered_skills = SkillSet(strong=["Python"], familiar=["Java"])
        tailored.selected_projects[0].stack = ["Python"]
        assert audit_resume(
            tailored, sample_projects, sample_profile, sample_rules
        ).overall_verdict == AuditVerdict.PASS

        sample_profile.skills.familiar.remove("Java")
        sample_projects[1].stack.remove("Python")
        report = audit_resume(tailored, sample_projects, sample_profile, sample_rules)
        assert report.overall_verdict == AuditVerdict.FAIL
        assert any("'Java'" in v for v in report.hard_constraint_violations)
        assert any("'Python'" in v for v in report.hard_constraint_violations)


def _resume(bullet: str) -> TailoredResume:
    return TailoredResume(
        job_posting=JobPosting(raw_text=""),
        fit_score=FitScore(
            overall_score=0.0,
            skill_matches=[],
            skill_match_rate=0.0,
            nice_to_have_match_rate=0.0,
            project_scores=[],
            missing_required=[],
            missing_nice_to_haves=[],
            recommendation="skip",
        ),
        reordered_skills=SkillSet(strong=[], familiar=[]),
        selected_projects=[TailoredProject(
            project_id="search-engine",
            name="Search Engine",
            stack=[],
            selected_facts=[SelectedFact(
                fact_id="search-fact-01",
                project_id="search-engine",
                original_text=bullet,
                relevance_score=1.0,
            )],
        )],
    )

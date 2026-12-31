from __future__ import annotations

import json
import shutil
import uuid
from datetime import date
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from src import claim_auditor, config, cover_letter, pipeline, tracker
from src.models import (
    AuditVerdict,
    CoverLetter,
    Education,
    TrackerEntry,
    TrackerStatus,
    JobPosting,
    JobRequirement,
    SelectedFact,
    TailoredProject,
    TailoredResume,
    SkillSet,
    FitScore,
)


@pytest.fixture
def sample_job() -> JobPosting:
    return JobPosting(
        raw_text="dummy",
        company="ExampleCo",
        title="Software Engineer",
        location="Remote",
        requirements=[
            JobRequirement(text="Experience with React and Python", keywords=["React", "Python"]),
            JobRequirement(text="Experience with SQL databases", keywords=["SQL"]),
        ],
        extracted_keywords=["React", "Python", "SQL", "Django", "Git"],
    )


@pytest.fixture
def sample_tailored(sample_job, sample_projects) -> TailoredResume:
    fit = FitScore(
        overall_score=0.7,
        skill_matches=[],
        skill_match_rate=0.7,
        nice_to_have_match_rate=0.5,
        project_scores=[],
        missing_required=[],
        missing_nice_to_haves=[],
        recommendation="moderate",
    )
    selected = [
        TailoredProject(
            project_id="capstone-archive",
            name="Capstone Project Archive",
            role="Full-Stack Developer",
            date_range="Sep 2024 - Mar 2025",
            stack=["React.js", "Django REST API", "MySQL8"],
            selected_facts=[
                SelectedFact(
                    fact_id="capstone-fact-01",
                    project_id="capstone-archive",
                    original_text="Built a full-stack web application for hosting student projects using React.js frontend and Django REST API backend.",
                    relevance_score=0.9,
                ),
            ],
        ),
    ]
    return TailoredResume(
        job_posting=sample_job,
        fit_score=fit,
        reordered_skills=SkillSet(strong=["Python", "React", "Django"], familiar=["MongoDB"]),
        selected_projects=selected,
    )


def _make_letter(body: list[str], intro: str = "I'm excited to apply.", closing: str = "Thank you for your time.") -> CoverLetter:
    return CoverLetter(
        job_id="test-job-001",
        company="ExampleCo",
        title="Software Engineer",
        intro=intro,
        body_paragraphs=body,
        closing=closing,
    )


class TestAuditCoverLetter:
    def test_passes_with_only_allowlisted_terms(self, sample_profile, sample_projects, sample_rules, sample_job):
        letter = _make_letter([
            "I built a full-stack web application using React and Python.",
            "My experience with Django and SQL aligns well with this role.",
        ])
        report = cover_letter.audit_cover_letter(letter, sample_profile, sample_projects, sample_rules, sample_job)
        assert report.overall_verdict == AuditVerdict.PASS
        assert report.failed == 0

    def test_fails_on_unsourced_technology(self, sample_profile, sample_projects, sample_rules, sample_job):
        letter = _make_letter([
            "I have extensive experience with Kubernetes and Docker in production.",
        ])
        report = cover_letter.audit_cover_letter(letter, sample_profile, sample_projects, sample_rules, sample_job)
        assert report.overall_verdict == AuditVerdict.FAIL
        unsourced_terms = [e.resume_text for e in report.entries]
        assert "kubernetes" in unsourced_terms
        assert "docker" in unsourced_terms

    def test_fails_on_forbidden_phrase(self, sample_profile, sample_projects, sample_rules, sample_job):
        letter = _make_letter([
            "During my internship at a company, I built React applications.",
        ])
        report = cover_letter.audit_cover_letter(letter, sample_profile, sample_projects, sample_rules, sample_job)
        assert report.overall_verdict == AuditVerdict.FAIL
        assert any("internship" in v.lower() for v in report.hard_constraint_violations)

    def test_fails_on_never_claim(self, sample_profile, sample_projects, sample_rules, sample_job):
        letter = _make_letter([
            "My AWS production experience makes me a great fit.",
        ])
        report = cover_letter.audit_cover_letter(letter, sample_profile, sample_projects, sample_rules, sample_job)
        assert report.overall_verdict == AuditVerdict.FAIL
        assert any("aws production" in v.lower() for v in report.hard_constraint_violations)

    def test_synonym_in_allowlist_is_accepted(self, sample_profile, sample_projects, sample_rules, sample_job):
        letter = _make_letter([
            "I built MySQL-backed services using React.js.",
        ])
        report = cover_letter.audit_cover_letter(letter, sample_profile, sample_projects, sample_rules, sample_job)
        assert report.overall_verdict == AuditVerdict.PASS

    def test_fails_on_fabricated_non_tech_claim(self, sample_profile, sample_projects, sample_rules, sample_job):
        letter = _make_letter([
            "I led a six-person engineering team and shipped production systems for enterprise customers.",
        ])
        report = cover_letter.audit_cover_letter(letter, sample_profile, sample_projects, sample_rules, sample_job)
        assert report.overall_verdict == AuditVerdict.FAIL
        assert any("weak overlap" in e.reason for e in report.entries)

    def test_audits_project_claim_without_first_person(self, sample_profile, sample_projects, sample_rules, sample_job):
        letter = _make_letter([
            "That project included Kubernetes production deployments for enterprise customers.",
        ])
        report = cover_letter.audit_cover_letter(letter, sample_profile, sample_projects, sample_rules, sample_job)
        assert report.overall_verdict == AuditVerdict.FAIL
        assert any(e.fact_id.startswith("unsupported-sentence") for e in report.entries)

    def test_allows_generic_cover_letter_framing(self, sample_profile, sample_projects, sample_rules, sample_job):
        letter = _make_letter(
            intro="Dear Hiring Manager, I am excited to apply for the Software Engineer role at ExampleCo.",
            body=[
                "I've built a strong foundation in Python and TypeScript through hands-on projects.",
                "My project work has given me hands-on experience with data structures, algorithms, and careful software design.",
                "In a Python search engine project, I built tokenization, indexing, and query handling to support efficient full-text search over more than 56,000 web pages.",
                "I'm especially interested in writing clean, maintainable code and contributing to reliable systems.",
                "These experiences strengthened my ability to design maintainable systems.",
                "These experiences have helped me develop a practical, detail-oriented approach that I would bring to this team.",
                "I would welcome the opportunity to contribute to ExampleCo.",
            ],
            closing="Thank you for your time and consideration. Sincerely, Test User",
        )
        report = cover_letter.audit_cover_letter(letter, sample_profile, sample_projects, sample_rules, sample_job)
        assert report.overall_verdict == AuditVerdict.PASS

    @pytest.mark.parametrize("sentence", [
        "I built a search engine in Python that indexes 900 million web pages.",
        "I built a search engine in Python that indexes 56 million web pages.",
        "At Google, our group shipped payment systems used by 2 million customers.",
        "I'm excited to bring the experience I gained at Google, where I led a team of 40 engineers.",
        "I built a full-stack web application with 8 years of React and Django.",
        "I built a full-stack web application with React and Django and won USD9001 in grant funding.",
    ])
    def test_fails_on_number_without_a_source(self, sentence, sample_profile, sample_projects, sample_rules, sample_job):
        report = cover_letter.audit_cover_letter(
            _make_letter([sentence]), sample_profile, sample_projects, sample_rules, sample_job)
        assert report.overall_verdict == AuditVerdict.FAIL
        assert any(e.fact_id.startswith("unsourced-number") for e in report.entries)

    @pytest.mark.parametrize("sentence", [
        "I built a search engine in Python that indexes over 56K web pages.",
        "I built a search engine in Python that indexes over 56000 web pages.",
        "I built a full-stack web application with React, Django and HTML5 from September 2024 to March 2025.",
        "I am excited to apply for the Software Engineer 2 role.",
    ])
    def test_allows_numbers_from_profile_projects_or_title(
        self, sentence, sample_profile, sample_projects, sample_rules, sample_job
    ):
        sample_job.title = "Software Engineer 2"
        report = cover_letter.audit_cover_letter(
            _make_letter([sentence]), sample_profile, sample_projects, sample_rules, sample_job)
        assert report.overall_verdict == AuditVerdict.PASS

    @pytest.mark.parametrize("fact, sentence, verdict", [
        ("Processed 2 million records with a Python data pipeline.",
         "I built a Python data pipeline that processed a 2-million-record dataset.", AuditVerdict.PASS),
        ("Processed a 2-million-record dataset with a Python data pipeline.",
         "I built a Python data pipeline that processed 2 million records.", AuditVerdict.PASS),
        ("Built 2 Python services that process customer records.",
         "I built Python services that process a 2-million-record customer dataset.", AuditVerdict.FAIL),
    ])
    def test_hyphenated_scale_words_count(
        self, fact, sentence, verdict, sample_profile, sample_projects, sample_rules, sample_job
    ):
        sample_projects[0].facts[0].text = fact
        report = cover_letter.audit_cover_letter(
            _make_letter([sentence]), sample_profile, sample_projects, sample_rules, sample_job)
        assert report.overall_verdict == verdict

    @pytest.mark.parametrize("degrees", [
        [("M.S. Computer Science", "June 2027"), ("B.S. Computer Science", "June 2023")],
        [("B.S. Computer Science", "June 2023"), ("M.S. Computer Science", "June 2027")],
        [("M. Tech Computer Science", "June 2027"), ("B. Tech Computer Science", "June 2023")],
        [("B. Tech Computer Science", "June 2023"), ("M. Tech Computer Science", "June 2027")],
    ])
    def test_allows_both_graduation_years(self, degrees, sample_profile, sample_projects, sample_rules, sample_job):
        sample_profile.education = [
            Education(school="Test University", degree=degree, graduation=graduation) for degree, graduation in degrees
        ]
        letter = _make_letter([
            "I completed my first degree in Computer Science at Test University in June 2023.",
            "I will complete my second degree in Computer Science at Test University in June 2027.",
        ])
        report = cover_letter.audit_cover_letter(letter, sample_profile, sample_projects, sample_rules, sample_job)
        assert report.overall_verdict == AuditVerdict.PASS

    def test_version_in_a_known_name_is_not_an_amount(self, sample_profile, sample_projects, sample_rules, sample_job):
        sample_rules.keyword_synonyms["Python"].append("Python 3")
        sample_projects[1].facts[0].text = "Developed a search engine in Python that ranks pages with ResNet50 features."
        for sentence, verdict in [
            ("I built the backend in Python 3 with Django.", AuditVerdict.PASS),
            ("I built the backend in Python with 3 Django engineers.", AuditVerdict.FAIL),
            ("I built the backend in Python 3.12 with Django.", AuditVerdict.FAIL),
            ("I helped migrate the database from Firebase to MySQL8 and Django REST API.", AuditVerdict.PASS),
            ("I helped migrate the database from Firebase to MySQL 8 and Django REST API.", AuditVerdict.PASS),
            ("I helped migrate the database from Firebase to MySQL 8.0 and Django REST API.", AuditVerdict.PASS),
            ("I helped migrate the database from Firebase to MySQL 9 and Django REST API.", AuditVerdict.FAIL),
            ("I helped 8 engineers migrate the database from Firebase to MySQL 8 and Django REST API.", AuditVerdict.FAIL),
            ("I developed a search engine in Python that ranks pages with ResNet-50 features.", AuditVerdict.PASS),
            ("I developed a search engine in Python that ranks pages with ResNet-101 features.", AuditVerdict.FAIL),
        ]:
            report = cover_letter.audit_cover_letter(
                _make_letter([sentence]), sample_profile, sample_projects, sample_rules, sample_job)
            assert report.overall_verdict == verdict, sentence

    def test_warns_when_only_the_job_posting_backs_a_claim(self, sample_profile, sample_projects, sample_rules, sample_job):
        sample_job.raw_text = "Summer 2027\nB.S. or M.S. required. 5+ years of Python. AWS and Docker required. 10+ million users."
        sample_job.extracted_keywords += ["AWS", "Docker"]
        for sentence, named in [
            ("I have 5 years of Python and React projects.", "5"),
            ("I am excited to apply for the Summer 2027 program.", "2027"),
            ("I am excited that ExampleCo serves more than 10 million users.", "10 million"),
            ("I built the full-stack web application for student projects and deployed it on AWS with Docker.", "aws, docker"),
        ]:
            report = cover_letter.audit_cover_letter(
                _make_letter([sentence]), sample_profile, sample_projects, sample_rules, sample_job)
            assert report.overall_verdict == AuditVerdict.WARN
            assert any(named in e.reason for e in report.entries if e.verdict == AuditVerdict.WARN)

    def test_fails_on_invented_product_names(self, sample_profile, sample_projects, sample_rules, sample_job):
        letter = _make_letter(["I built a full-stack web application in Elixir with Cassandra, LangChain and Spring Boot."])
        report = cover_letter.audit_cover_letter(letter, sample_profile, sample_projects, sample_rules, sample_job)
        failed = {e.resume_text for e in report.entries if e.verdict == AuditVerdict.FAIL}
        assert {"elixir", "cassandra", "langchain", "spring boot"} <= failed

    @pytest.mark.parametrize("company, sentence, verdict", [
        ("Grafana Labs", "I am excited to apply for the Software Engineer role at Grafana Labs.", AuditVerdict.PASS),
        ("Neo4j, Inc.", "I am excited to apply for the Software Engineer role at Neo4j.", AuditVerdict.PASS),
        ("Docker", "I built a full-stack web application with React and Django and want to join Docker.", AuditVerdict.PASS),
        ("Grafana Labs", "I built the capstone web application with React.js and deployed it on Grafana.", AuditVerdict.WARN),
        ("Grafana Labs", "I am excited to bring my Grafana experience to Grafana Labs.", AuditVerdict.WARN),
        ("Grafana Labs", "I am excited to bring my Docker experience to Grafana Labs.", AuditVerdict.FAIL),
        ("Grafana Labs", "I would love to join Grafana Labs and learn from its engineers.", AuditVerdict.WARN),
        ("ClickHouse", "I have followed ClickHouse for a long time.", AuditVerdict.WARN),
        ("Docker", "My Docker experience is deep.", AuditVerdict.WARN),
        ("Grafana Labs", "My Grafana experience is deep.", AuditVerdict.FAIL),
        ("Docker", "I led a six-person team that shipped Docker to enterprise customers.", AuditVerdict.FAIL),
    ])
    def test_company_name_may_contain_a_product(
        self, company, sentence, verdict, sample_profile, sample_projects, sample_rules, sample_job
    ):
        sample_job.company = company
        report = cover_letter.audit_cover_letter(
            _make_letter([sentence]), sample_profile, sample_projects, sample_rules, sample_job)
        assert report.overall_verdict == verdict

    def test_allows_technology_named_only_in_a_fact(self, sample_profile, sample_projects, sample_rules, sample_job):
        sample_projects[0].facts[0].text = "Managed React state with Redux and deployed with Docker."
        letter = _make_letter(["I managed React state with Redux and deployed with Docker."])
        report = cover_letter.audit_cover_letter(letter, sample_profile, sample_projects, sample_rules, sample_job)
        assert report.overall_verdict == AuditVerdict.PASS

    def test_season_is_not_the_spring_framework(self, sample_profile, sample_projects, sample_rules, sample_job):
        letter = _make_letter(["I graduated in spring 2025 with a B.S. in Computer Science."])
        report = cover_letter.audit_cover_letter(letter, sample_profile, sample_projects, sample_rules, sample_job)
        assert report.overall_verdict == AuditVerdict.PASS

    def test_profile_never_claim_is_enforced(self, sample_profile, sample_projects, sample_rules, sample_job):
        sample_profile.constraints.never_claim = ["Docker"]
        sample_job.extracted_keywords.append("Docker")
        letter = _make_letter(["I built a full-stack web application with React and Docker."])
        report = cover_letter.audit_cover_letter(letter, sample_profile, sample_projects, sample_rules, sample_job)
        assert report.overall_verdict == AuditVerdict.FAIL
        assert any("Docker" in v for v in report.hard_constraint_violations)

    @pytest.mark.parametrize("title, sentence, verdict", [
        ("Software Engineer Intern - Summer 2027", "I am excited to apply for the Software Engineer Intern position at ExampleCo.", "pass"),
        ("Software Engineering Internship", "I am excited to apply for the Software Engineering Internship at ExampleCo.", "pass"),
        ("Software Engineer Intern", "I would welcome the chance to discuss this internship.", "warn"),
        ("Software Engineer Intern", "I am excited to apply for the internship at The ExampleCo Company.", "warn"),
        ("Software Engineer Intern", "During my internship at Google, I built React applications.", "fail"),
        ("Software Engineer Intern", "My previous internship taught me React.", "fail"),
        ("Software Engineer Intern", "During my first-year internship, I built React applications.", "fail"),
        ("Software Engineer Intern", "I worked as an intern on React applications.", "fail"),
        ("Software Engineer Intern", "I was a software engineering intern and built React applications.", "fail"),
        ("Software Engineer Intern", "I completed an internship where I built React applications.", "fail"),
        ("Software Engineer Intern", "I completed two internships and built React applications.", "fail"),
        ("Software Engineer Intern", "I was excited to find the Software Engineer Intern role at ExampleCo.", "warn"),
        ("Software Engineer Intern", "As an intern at Google, I built React applications.", "fail"),
        ("Software Engineer Intern", "I interned at Google, where I built React applications.", "fail"),
        ("Software Engineer", "As an intern, I built React applications.", "fail"),
        ("Software Engineer Intern", "During an internship at a startup, I built React applications.", "fail"),
        ("Software Engineer Intern", "During an internship, I built React applications.", "fail"),
        ("Software Engineer Intern", "Through internships, I built React applications.", "fail"),
        ("Software Engineer Intern", "I had an internship where I built React applications.", "fail"),
        ("Software Engineer Intern", "I held an internship building React applications.", "fail"),
        ("Software Engineer Intern", "As an intern with Google, I built React applications.", "fail"),
        ("Software Engineer Intern", "As a Software Engineer Intern, I built React applications.", "fail"),
        ("Software Engineer Intern", "In a past internship I built React applications.", "fail"),
        ("Software Engineer Intern", "In last year's internship I built React applications.", "warn"),
        ("Software Engineer Intern", "During the internship, I built React applications.", "fail"),
        ("Software Engineer Intern", "In the intern role at Google, I built React applications.", "warn"),
        ("Software Engineer Intern", "An internship at a startup taught me React.", "fail"),
        ("Software Engineer Intern", "I would bring my experience as an intern.", "warn"),
        ("Software Engineer Intern", "I would bring React experience from an internship at a startup.", "warn"),
        ("Software Engineer Intern", "I am excited to bring the skills I've gained as an intern.", "fail"),
        ("Software Engineer Intern", "I am applying for a Software Engineer Intern position at ExampleCo.", "warn"),
        ("Software Engineer Intern", "I would love to contribute to ExampleCo as a Software Engineer Intern.", "warn"),
        ("Software Engineer Intern", "As an intern at ExampleCo, I would bring care and curiosity.", "warn"),
        ("Software Engineer Intern", "ExampleCo's internship program stands out to me.", "warn"),
        ("Software Engineer, Backend Intern", "I am excited to apply for the Software Engineer, Backend Intern role.", "pass"),
        ("Software Engineer Intern", "I was the software engineering intern at a startup.", "fail"),
        ("Software Engineer Intern", "I served as the software engineering intern for a student startup.", "fail"),
        ("Software Engineer Intern", "I was the Software Engineer Intern at ExampleCo last summer.", "fail"),
        ("Software Engineer Intern", "I completed the Software Engineer Intern program at a startup last summer.", "warn"),
        ("Software Engineer Intern", "I previously held the Software Engineer Intern role and built React applications.", "warn"),
        ("Software Engineer Intern", "The internship at a fintech startup taught me React and Django.", "fail"),
        ("Software Engineer Intern", "The internship is where I learned React and Django.", "fail"),
        ("Software Engineer Intern", "During the internship at a startup, I built React applications.", "fail"),
        ("Software Engineer Intern", "I gained practical React and Django experience through the internship.", "warn"),
        ("Software Engineer Intern", "I shipped production React code during the internship.", "warn"),
        ("Software Engineer Intern", "I had the opportunity to build React applications as an intern.", "warn"),
        ("Software Engineer Intern", "I would love to show you the app I made during the internship.", "fail"),
        ("Software Engineer Intern", "I am confident in my React skills after shipping a dashboard during the internship.", "warn"),
        ("Software Engineer Intern", "I am excited to bring lessons from the Google internship to ExampleCo.", "warn"),
        ("Software Engineer Intern", "I would bring the React skills I learned as an intern.", "fail"),
        ("Software Engineer Intern", "I led a React project as an intern and would love to do it again.", "warn"),
        ("Software Engineer Intern", "We shipped React code as an intern.", "warn"),
        ("Software Engineer Intern", "I have developed strong React.js skills that I would bring to ExampleCo as a Software Engineer Intern.", "warn"),
        ("Software Engineer Intern", "I have built projects with React and Django and would love to bring those skills to ExampleCo as an intern.", "warn"),
        ("Software Engineer Intern", "I built a search engine in Python and would be excited to contribute to ExampleCo as an intern.", "warn"),
        ("Software Engineer Intern", "I am excited to bring what I have learned to ExampleCo as an intern.", "warn"),
        ("Software Engineer Intern", "I believe I can make an impact as an intern.", "warn"),
        ("Software Engineer Intern", "Thank you for considering me as an intern.", "warn"),
        ("Software Engineer Intern", "I hope to learn from experienced engineers during the internship.", "warn"),
        ("Software Engineer Intern", "In the Software Engineer Intern role, I would apply my React and Django skills.", "warn"),
        ("Software Engineer Intern", "The internship aligns well with my background in React and Django.", "warn"),
        ("Software Engineer Intern", "What draws me to the internship at ExampleCo is its focus on React.", "warn"),
        ("Software Engineer Intern", "I am excited to apply for the role of Software Engineer Intern at ExampleCo.", "pass"),
        ("Software Engineer Intern", "I am seeking an internship where I can apply React and Django.", "warn"),
        ("Software Engineer Intern", "The Software Engineer Intern role requires React, which I used to build a web app.", "warn"),
        ("Software Engineer Intern", "The internship is what taught me React and Django.", "fail"),
        ("Software Engineer Intern", "I qualified for an internship and joined their React team.", "warn"),
        ("Software Engineer Intern", "I am eager to repeat my success in an internship last year.", "fail"),
        ("Software Engineer Intern", "I am confident in React after a year in an internship.", "warn"),
        ("Software Engineer Intern", "I am looking for a second internship after a great first one at a startup.", "warn"),
        ("Software Engineer Intern", "After completing the program, I am excited to apply for the internship again.", "warn"),
        ("Software Engineer Intern", "I am applying for this internship after a summer internship with the same team.", "warn"),
        ("Software Engineer Intern", "I am excited to see the internship offers the mentorship I received last summer.", "warn"),
        ("Software Engineer Intern", "I am applying for the second internship of my career.", "warn"),
        ("Software Engineer Intern", "I look forward to interning at ExampleCo.", "warn"),
        ("Software Engineer Intern", "I am excited to apply for this role with a summer internship under my belt.", "warn"),
        ("Software Engineer Intern", "I am a strong candidate for the position given my second internship.", "fail"),
        ("Software Engineer Intern", "I am excited to apply for the internship once more.", "warn"),
        ("Software Engineer Intern", "I know React from an internship and am excited to apply for the internship.", "warn"),
        ("Software Engineer Intern", "I am excited to apply for the Summer 2027 internship at ExampleCo.", "pass"),
        ("Software Engineer Intern", "Returning to ExampleCo, I am excited to apply for the internship.", "warn"),
        ("Software Engineer Intern", "Interning at ExampleCo would let me apply what I learned in my capstone project.", "warn"),
        ("Software Engineer Intern", "As an intern, I would apply the React skills I gained in my capstone project.", "warn"),
        ("Software Engineer Intern", "I am excited to apply for the internship because I have built web apps with React.", "warn"),
        ("Software Engineer Intern", "I would love to join your team as an intern, and I have built web apps with React.", "warn"),
        ("Software Engineer Intern", "I am excited about the internship that first taught me React.", "fail"),
        ("Software Engineer Intern", "During my internship, I would ship React features every week.", "warn"),
        ("Software Engineer Intern", "I spent last summer interning in web development.", "fail"),
        ("Software Engineer Intern", "I have been interning on a web team.", "fail"),
        ("Software Engineer Intern", "I spent the summer as one of the interns on the team.", "warn"),
        ("Software Engineer Intern", "I completed a microinternship this summer.", "fail"),
        ("Software Engineer Intern", "I am returning to ExampleCo for a second summer and am excited to apply for the internship.", "warn"),
        ("Software Engineer Intern", "I am once again applying for the internship at ExampleCo.", "warn"),
        ("Software Engineer Intern", "I have not completed an internship yet, but I have built web apps with React.", "warn"),
        ("Software Engineer Intern", "I learned about the Software Engineer Intern role through your careers page.", "warn"),
        ("Software Engineer Intern", "This internship is a chance to apply what I learned in my capstone project.", "warn"),
        ("Software Engineer Intern", "I look forward to contributing to ExampleCo during my internship.", "warn"),
        ("Software Engineer Intern", "I'm looking for my first internship at a company that ships often.", "warn"),
        ("Software Engineer Intern", "I have built two web apps, which prepared me to succeed in this internship.", "warn"),
        ("Software Engineer Intern", "As a student seeking an internship, I have built two web apps with React.", "warn"),
        ("Software Engineer Intern", "After reading about your internship program, I was drawn to ExampleCo.", "warn"),
        ("Software Engineer Intern", "A friend who interned at Google told me that interns get a mentor.", "warn"),
        ("Software Engineer Intern", "I previously interned at Google.", "fail"),
        ("Software Engineer Intern", "I learned from a former intern that your team values clear writing.", "warn"),
        ("Software Engineer Intern", "I built React applications as an intern at Google.", "fail"),
        ("Software Engineer Intern", "In my previous role as an intern at Google, I built React applications.", "fail"),
        ("Software Engineer Intern", "I noticed that the internship focuses on React and Django.", "warn"),
    ])
    def test_intern_role_can_be_named_but_not_claimed(
        self, title, sentence, verdict, sample_profile, sample_projects, sample_rules, sample_job
    ):
        sample_job.title = title
        report = cover_letter.audit_cover_letter(
            _make_letter([sentence]), sample_profile, sample_projects, sample_rules, sample_job)
        assert bool(report.hard_constraint_violations) is (verdict == "fail")
        assert any(e.fact_id == "internship-mention" for e in report.entries) is (verdict == "warn")

    @pytest.mark.parametrize("company,sentence,verdict", [
        ("J.P. Morgan", "I would love to join J.P. Morgan as an intern.", "warn"),
        ("Goldman Sachs", "I am excited to apply for the internship at Goldman.", "pass"),
        ("Google", "During the internship at Google, I built React applications.", "fail"),
        ("Built Technologies", "I am excited to show what I built as an intern.", "fail"),
        ("Acme Inc.", "I am excited to apply for the internship at Acme Inc. again after completing it last summer.", "warn"),
        ("Acme Inc.", "I am excited to apply for the internship at Acme Inc.  again after completing it last summer.", "warn"),
        ("Acme Inc.", "I am excited to apply for the internship at Acme Inc.", "pass"),
        ("Intern Inc.", "I was an intern at Google.", "fail"),
        ("The Intern Group", "I was the Software Engineer Intern on your team last summer.", "fail"),
    ])
    def test_intern_role_with_other_company_names(
        self, company, sentence, verdict, sample_profile, sample_projects, sample_rules, sample_job
    ):
        sample_job.title, sample_job.company = "Software Engineer Intern", company
        report = cover_letter.audit_cover_letter(
            _make_letter([sentence]), sample_profile, sample_projects, sample_rules, sample_job)
        assert bool(report.hard_constraint_violations) is (verdict == "fail")
        assert any(e.fact_id == "internship-mention" for e in report.entries) is (verdict == "warn")

    def test_other_jobs_may_not_mention_an_internship(self, sample_profile, sample_projects, sample_rules, sample_job):
        for sentence in ("I am excited to apply for the internship.", "I am currently interning on a web team."):
            report = cover_letter.audit_cover_letter(
                _make_letter([sentence]), sample_profile, sample_projects, sample_rules, sample_job)
            assert report.overall_verdict == AuditVerdict.FAIL
        report = cover_letter.audit_cover_letter(
            _make_letter(["I built a compiler with string interning in Python."]),
            sample_profile, sample_projects, sample_rules, sample_job)
        assert not report.hard_constraint_violations

    def test_internships_are_fine_without_the_phrases(
        self, monkeypatch, sample_profile, sample_projects, sample_rules, sample_job
    ):
        monkeypatch.setattr(claim_auditor, "FORBIDDEN_PHRASES", ["worked at"])
        sample_job.title = "Software Engineer Intern"
        report = cover_letter.audit_cover_letter(
            _make_letter(["During my internship at Google, I built React applications."]),
            sample_profile, sample_projects, sample_rules, sample_job)
        assert not report.hard_constraint_violations
        assert not any(e.fact_id == "internship-mention" for e in report.entries)

    def test_report_prints_a_sentence_with_brackets(self, sample_profile, sample_projects, sample_rules, sample_job, capsys):
        sample_job.title = "Software Engineer Intern"
        letter = _make_letter(["I would welcome a call about this internship [/resume]."])
        claim_auditor.print_audit_report(
            cover_letter.audit_cover_letter(letter, sample_profile, sample_projects, sample_rules, sample_job))
        assert "[/resume]" in capsys.readouterr().out


class TestGenerateCoverLetter:
    @pytest.mark.asyncio
    async def test_parses_valid_json_response(self, sample_profile, sample_projects, sample_rules, sample_job, sample_tailored):
        response = json.dumps({
            "intro": "I'm excited about the role.",
            "body_paragraphs": ["Para 1 about React.", "Para 2 about Django."],
            "closing": "Thank you for considering my application.",
        })
        with patch("src.cover_letter.openclaw_adapter.ask_openclaw", AsyncMock(return_value=response)):
            letter = await cover_letter.generate_cover_letter(
                sample_job, sample_tailored, sample_profile, sample_projects, sample_rules,
            )
        assert letter.intro == "I'm excited about the role."
        assert len(letter.body_paragraphs) == 2
        assert letter.company == "ExampleCo"
        assert letter.referenced_project_ids == ["capstone-archive"]

    @pytest.mark.asyncio
    async def test_prompt_includes_job_and_candidate_context(self, sample_profile, sample_projects, sample_rules, sample_job, sample_tailored):
        response = json.dumps({
            "intro": "I'm excited about the role.",
            "body_paragraphs": ["Para 1 about React.", "Para 2 about Django."],
            "closing": "Thank you for considering my application.",
        })
        with patch("src.cover_letter.openclaw_adapter.ask_openclaw", AsyncMock(return_value=response)) as mock_ask:
            await cover_letter.generate_cover_letter(
                sample_job,
                sample_tailored,
                sample_profile,
                sample_projects,
                sample_rules,
                source_url="https://example.com/job",
            )

        prompt = mock_ask.call_args.args[0]
        assert "INPUT_JSON" in prompt
        assert "Do not ask follow-up questions" in prompt
        assert "https://example.com/job" in prompt
        assert "ExampleCo" in prompt
        assert "Software Engineer" in prompt
        assert "Test User" in prompt
        assert "Capstone Project Archive" in prompt
        assert "Built a full-stack web application" in prompt

    @pytest.mark.asyncio
    async def test_strips_markdown_code_fences(self, sample_profile, sample_projects, sample_rules, sample_job, sample_tailored):
        response = '```json\n{"intro": "Hi.", "body_paragraphs": ["Body."], "closing": "Bye."}\n```'
        with patch("src.cover_letter.openclaw_adapter.ask_openclaw", AsyncMock(return_value=response)):
            letter = await cover_letter.generate_cover_letter(
                sample_job, sample_tailored, sample_profile, sample_projects, sample_rules,
            )
        assert letter.intro == "Hi."

    @pytest.mark.asyncio
    async def test_extracts_json_from_preamble(self, sample_profile, sample_projects, sample_rules, sample_job, sample_tailored):
        response = 'Sure, here is the cover letter:\n{"intro": "Hi.", "body_paragraphs": ["Body."], "closing": "Bye."}'
        with patch("src.cover_letter.openclaw_adapter.ask_openclaw", AsyncMock(return_value=response)):
            letter = await cover_letter.generate_cover_letter(
                sample_job, sample_tailored, sample_profile, sample_projects, sample_rules,
            )
        assert letter.intro == "Hi."

    @pytest.mark.asyncio
    async def test_repairs_nested_duplicate_body_paragraphs(self, sample_profile, sample_projects, sample_rules, sample_job, sample_tailored):
        response = (
            '{"intro":"Hi.",'
            '"body_paragraphs":["First body paragraph.",'
            '"body_paragraphs":["Second body paragraph."],'
            '"closing":"Bye."}'
        )
        with patch("src.cover_letter.openclaw_adapter.ask_openclaw", AsyncMock(return_value=response)):
            letter = await cover_letter.generate_cover_letter(
                sample_job, sample_tailored, sample_profile, sample_projects, sample_rules,
            )

        assert letter.body_paragraphs == ["First body paragraph.", "Second body paragraph."]
        assert letter.closing == "Bye."

    @pytest.mark.asyncio
    async def test_invalid_json_raises(self, sample_profile, sample_projects, sample_rules, sample_job, sample_tailored):
        with patch("src.cover_letter.openclaw_adapter.ask_openclaw", AsyncMock(return_value="not json")):
            with pytest.raises(cover_letter.CoverLetterGenerationError):
                await cover_letter.generate_cover_letter(
                    sample_job, sample_tailored, sample_profile, sample_projects, sample_rules,
                )

    @pytest.mark.asyncio
    async def test_missing_fields_raises(self, sample_profile, sample_projects, sample_rules, sample_job, sample_tailored):
        response = json.dumps({"intro": "Hi.", "closing": "Bye."})  # missing body_paragraphs
        with patch("src.cover_letter.openclaw_adapter.ask_openclaw", AsyncMock(return_value=response)):
            with pytest.raises(cover_letter.CoverLetterGenerationError):
                await cover_letter.generate_cover_letter(
                    sample_job, sample_tailored, sample_profile, sample_projects, sample_rules,
                )

    @pytest.mark.asyncio
    async def test_openclaw_failure_propagates(self, sample_profile, sample_projects, sample_rules, sample_job, sample_tailored):
        from src.openclaw_adapter import OpenClawError
        with patch("src.cover_letter.openclaw_adapter.ask_openclaw", AsyncMock(side_effect=OpenClawError("daemon down"))):
            with pytest.raises(cover_letter.CoverLetterGenerationError, match="daemon down"):
                await cover_letter.generate_cover_letter(
                    sample_job, sample_tailored, sample_profile, sample_projects, sample_rules,
                )


class TestRenderMarkdown:
    def test_includes_company_and_title(self, sample_profile):
        letter = _make_letter(["Body para."])
        md = cover_letter.render_cover_letter_markdown(letter, sample_profile)
        assert "ExampleCo" in md
        assert "Software Engineer" in md
        assert sample_profile.name in md
        assert "Dear Hiring Team" in md


class TestCoverLetterPipeline:
    @pytest.mark.asyncio
    async def test_saves_draft_when_audit_fails(
        self,
        monkeypatch,
        sample_profile,
        sample_projects,
        sample_rules,
        sample_tailored,
    ):
        job_id = "test-job"
        work_dir = Path(".pytest_pipeline_cover_letter") / uuid.uuid4().hex
        try:
            monkeypatch.setattr(config, "RESUMES_DIR", work_dir / "resumes")
            monkeypatch.setattr(config, "COVER_LETTERS_DIR", work_dir / "cover_letters")
            monkeypatch.setattr(config, "TRACKER_PATH", work_dir / "tracker.csv")

            resume_paths = config.version_paths(job_id, 1)
            resume_paths["dir"].mkdir(parents=True, exist_ok=True)
            resume_paths["md"].write_text("resume markdown", encoding="utf-8")
            resume_paths["meta"].write_text(sample_tailored.model_dump_json(), encoding="utf-8")

            tracker.add_entry(config.TRACKER_PATH, TrackerEntry(
                job_id=job_id,
                date_added=date.today(),
                company="ExampleCo",
                role="Software Engineer",
                status=TrackerStatus.PREPARED,
                latest_resume_version=1,
            ))

            generated = CoverLetter(
                job_id=job_id,
                company="ExampleCo",
                title="Software Engineer",
                intro="I am excited to apply.",
                body_paragraphs=[
                    "I led a six-person engineering team and shipped production systems for enterprise customers.",
                ],
                closing="Thank you.",
            )
            with patch("src.pipeline.cover_letter_mod.generate_cover_letter", AsyncMock(return_value=generated)):
                result = await pipeline.generate_cover_letter_for_job(
                    job_id,
                    sample_profile,
                    sample_projects,
                    sample_rules,
                )

            assert result.audit_verdict == "fail"
            paths = config.cover_letter_version_paths(job_id, result.version)
            assert paths["md"].exists()
            assert paths["meta"].exists()
            assert paths["audit"].exists()
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

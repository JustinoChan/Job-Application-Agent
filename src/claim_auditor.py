"""Claim auditor (the truth gate): verifies every resume bullet against source facts + hard constraints; a FAIL blocks rendering."""
from __future__ import annotations

import difflib
import json
import re
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from rich.console import Console
from rich.markup import escape
from rich.table import Table

from src.models import (
    ApplicationRules,
    AuditEntry,
    AuditReport,
    AuditVerdict,
    Fact,
    JobPosting,
    MasterProfile,
    Project,
    TailoredResume,
)

console = Console()


def audit_resume(
    tailored: TailoredResume,
    projects: list[Project],
    profile: MasterProfile,
    rules: ApplicationRules,
) -> AuditReport:
    fact_lookup: dict[str, dict[str, Fact]] = {}
    for proj in projects:
        fact_lookup[proj.id] = {f.id: f for f in proj.facts}

    entries: list[AuditEntry] = []
    for tproj in tailored.selected_projects:
        for sf in tproj.selected_facts:
            entry = _verify_fact(sf.fact_id, sf.project_id, sf.original_text, fact_lookup)
            entries.append(entry)

    violations = _check_hard_constraints(tailored, profile, rules)
    violations += _check_listed_skills(tailored, projects, profile)

    passed = sum(1 for e in entries if e.verdict == AuditVerdict.PASS)
    warned = sum(1 for e in entries if e.verdict == AuditVerdict.WARN)
    failed = sum(1 for e in entries if e.verdict == AuditVerdict.FAIL)

    if failed > 0 or violations:
        overall = AuditVerdict.FAIL
    elif warned > 0:
        overall = AuditVerdict.WARN
    else:
        overall = AuditVerdict.PASS

    return AuditReport(
        total_claims=len(entries),
        passed=passed,
        warned=warned,
        failed=failed,
        entries=entries,
        hard_constraint_violations=violations,
        overall_verdict=overall,
    )


def _verify_fact(
    fact_id: str,
    project_id: str,
    resume_text: str,
    fact_lookup: dict[str, dict[str, Fact]],
) -> AuditEntry:
    project_facts = fact_lookup.get(project_id)
    if project_facts is None:
        return AuditEntry(
            fact_id=fact_id,
            project_id=project_id,
            resume_text=resume_text,
            source_text="",
            verdict=AuditVerdict.FAIL,
            reason=f"Project '{project_id}' not found in source data",
        )

    source_fact = project_facts.get(fact_id)
    if source_fact is None:
        return AuditEntry(
            fact_id=fact_id,
            project_id=project_id,
            resume_text=resume_text,
            source_text="",
            verdict=AuditVerdict.FAIL,
            reason=f"Fact '{fact_id}' not found in project '{project_id}'",
        )

    similarity = _text_similarity(resume_text, source_fact.text)

    if resume_text.split() == source_fact.text.split():
        return AuditEntry(
            fact_id=fact_id,
            project_id=project_id,
            resume_text=resume_text,
            source_text=source_fact.text,
            verdict=AuditVerdict.PASS,
            reason="Exact match with source",
        )
    elif similarity >= 0.85 and _number_values(resume_text) != _number_values(source_fact.text):
        return AuditEntry(
            fact_id=fact_id,
            project_id=project_id,
            resume_text=resume_text,
            source_text=source_fact.text,
            verdict=AuditVerdict.FAIL,
            reason="Numbers differ from source",
        )
    elif similarity >= 0.85:
        return AuditEntry(
            fact_id=fact_id,
            project_id=project_id,
            resume_text=resume_text,
            source_text=source_fact.text,
            verdict=AuditVerdict.WARN,
            reason=f"Minor variation from source (similarity: {similarity:.0%})",
        )
    else:
        return AuditEntry(
            fact_id=fact_id,
            project_id=project_id,
            resume_text=resume_text,
            source_text=source_fact.text,
            verdict=AuditVerdict.FAIL,
            reason=f"Text differs significantly from source (similarity: {similarity:.0%})",
        )


# The scale word must be on the same line and must not start a degree ("June 2027 B.S.").
_NUMBER = re.compile(
    r"((?:\d{1,3}(?:,\d{3})+(?!\d)|\d+)(?:\.\d+)?)(?:\+?(?:[^\S\n]*|-(?=thousand|million|billion))(k|thousand|m|million|b|bn|billion)\b(?!\.\w))?",
    re.IGNORECASE,
)
_NUMBER_SCALE = {"k": 1_000, "t": 1_000, "m": 1_000_000, "b": 1_000_000_000}


def find_numbers(text: str) -> list[tuple[str, Decimal]]:
    """Every digit number as written and as a value: '56,000' and '56K' are equal, '5' and '5 million' are not."""
    return [
        (m[0], Decimal(m[1].replace(",", "")) * (_NUMBER_SCALE[m[2][0].lower()] if m[2] else 1))
        for m in _NUMBER.finditer(text)
    ]


_MINUS = re.compile(r"(?<!\S)(?<!\d )[-\u2212](\d)")  # "by -10%", but not the range in "2020-2021" or "2020 -2021"


def _number_values(text: str) -> tuple[list[Decimal], list[str]]:
    """All values, and the first digit of each number with a minus sign."""
    return [value for _, value in find_numbers(text)], _MINUS.findall(text)


FORBIDDEN_PHRASES = [
    "internship",
    "microinternship",
    "intern",
    "interned",
    "interning",
    "professional experience",
    "work experience",
    "industry experience",
    "employed at",
    "worked at",
]


def check_text_hard_constraints(
    text: str,
    rules: ApplicationRules,
    profile: MasterProfile,
    job: JobPosting | None = None,
) -> list[str]:
    """Scan arbitrary text for forbidden phrases. Returns violation messages."""
    violations: list[str] = []

    for constraint in dict.fromkeys(rules.never_claim + profile.constraints.never_claim):
        if _has_phrase(constraint, text):
            violations.append(f"Never-claim violation: '{constraint}' found in text")

    if job and is_internship(job):
        judged = judge_internship_mentions(text, job)
        violations += [f"Claims an internship: '{sentence}'" for sentence, verdict in judged if verdict == AuditVerdict.FAIL]
        text = " ".join(_INTERN_WORD.sub(" ", sentence) for sentence, _ in judged)
    text = re.sub(r"\bstring\s+interning\b", " ", text, flags=re.IGNORECASE)  # a programming term
    for phrase in FORBIDDEN_PHRASES:
        if _has_phrase(phrase, text):
            violations.append(f"Forbidden phrase detected: '{phrase}'")

    return violations


def _has_phrase(phrase: str, text: str) -> bool:
    """Whole words only ('work experience' is not in 'network experience'); a plural still counts."""
    plural = "" if phrase == "intern" else "s?"  # "mentored two interns" does not claim an internship
    # "C" is not in "C++" or "C#".
    return bool(re.search(rf"(?<!\w){re.escape(phrase)}{plural}(?!\w|\+\+|#)", text, re.IGNORECASE))


_INTERN_WORD = re.compile(r"\b(?:micro)?intern(?:s|ed|ing|ships?)?\b", re.IGNORECASE)
# The only kind of sentence without a finding: "I am excited to apply for the Summer 2027 internship at your company."
# The words before "apply for" are a fixed list, so "I am returning and excited to apply for ..." is not one.
_APPLICATION = re.compile(
    r"(?:(?:I|I['\u2019]m|am|would|like|love|want|very|so|really|writing|excited|pleased|thrilled|happy|eager|glad|to|in|my|your|the"
    r"|express|strong|submit|please|accept|thank|you|and|for|time|opportunity)\s+)+"
    r"(?:apply(?:ing)?\s+for|interest(?:ed)?\s+in|(?:excited|enthusiastic)\s+about|application\s+for|consider(?:ing)?\s+me\s+for"
    r"|considering\s+my\s+application\s+for|consideration\s+for)\s+(?:the|this|your)\s+(?:(?:role|position)\s+of\s+)?"
    r"(?:(?:\d{4}|your\s+company|summer|fall|winter|spring|software|web|data|engineer(?:ing)?|develop(?:er|ment))\s+){0,4}"
    r"intern(?:ship)?(?:\s+(?:role|position|program|opportunity|opening|posting))?(?:\s+(?:at|with)\s+your\s+company)?[.!]?",
    re.IGNORECASE,
)
_KIND = (  # "backend engineering" in "a backend engineering internship"
    r"(?:(?!(?:for|from|in|to|at|as|and|or|of|on|with|about|before|my|the|an?|this|your|I|we|me|that|which|who|after"
    r"|seeking|aspiring|prospective|future|first|next)\s)[\w'\u2019.-]+\s+){0,3}"
)
_INTERNSHIP = rf"(?:an?|my|the|two|three|several|multiple)\s+{_KIND}(?:micro)?internships?\b(?!\s+(?:posting|listing|description|page|fair|search|applications?|process)\b)"
_INTERN = rf"(?:an?|the|your)\s+{_KIND}intern\b(?!\s+(?:role|position|program|posting|listing|candidate|applicant)\b)"
_ELSEWHERE = r"\s+(?:at|with|for)\s+(?!your\b)(?-i:[A-Z])"  # "at Google", but not at the company of the posting
_I_DID = (
    r"\b(?:I|we)(?:['\u2019]ve|\s+have|\s+also)?\s+(?:(?!need|excited|interested)\w+ed|was|were|built|led|had|held|did|won|wrote|ran|got|spent"
    r"|made|took|taught|began|grew|kept|gave|brought)\b"
)
# Clear claims of an internship. The words must stand close together: "I built" and "internship" in one sentence are
# no proof, as in "I built two web apps, which prepared me for this internship".
_CLAIM = re.compile("|".join((
    r"\b(?:I|we|having)(?:['\u2019]ve)?\s+(?:\w+\s+){0,2}interned\b",  # not "a friend interned"
    r"(?:\b(?:am|was|were|been|while)|['\u2019]m)\s+(?:currently\s+)?interning\b|\bspent\s+(?:\w+\s+){0,3}interning\b",
    rf"\b(?:was|were|been|(?:I|currently)\s+work\s+as|worked\s+as|served\s+as|hired\s+me\s+as)\s+(?:\w+ly\s+)?{_INTERN}",
    rf"(?:\bam|['\u2019]m|\bas)\s+(?:currently\s+an?|an?\s+(?:current|former|returning))\s+{_KIND}intern\b",
    rf"(?:\bam|['\u2019]m|\bmy\s+(?:\w+\s+)?(?:time|experience|work|role|position)\s+as)\s+{_INTERN}{_ELSEWHERE}",
    rf"\b(?:completed|finished|did|done|had|held|landed)\s+{_INTERNSHIP}",
    rf"\bI\s+have\s+(?:two|three|several|multiple)\s+{_KIND}internships\b",
    rf"\b(?:my|an?)\s+(?:previous|prior|past|earlier|former)\s+{_KIND}internships?\b|\bmy\s+(?:second|third)\s+internship\b|\bmy\s+{_KIND}internships\b",
    rf"\bmy\s+{_KIND}internships?{_ELSEWHERE}",
    # "During my internship at Google, I built ...", "As a backend intern, I built ..."
    rf"(?:^|[,;:]\s+)(?:during|in|through|as|at)\s+(?:{_INTERNSHIP}|{_INTERN}|internships\b)(?:\s+(?:at|with|for)\s+[^,;:]{{1,40}}?)?,?\s+{_I_DID}",
    # "I built web apps as an intern at Google", "the skills I gained as an intern"
    rf"{_I_DID}[^,;:]{{0,80}}?\s(?:during|in|as)\s+(?:{_INTERNSHIP}|{_INTERN}){_ELSEWHERE}",
    rf"\b(?:gained|learned|built|made|shipped|developed)\s+(?:(?:during|in|from|through)\s+{_INTERNSHIP}|as\s+{_INTERN})",
    r"\binternships?\s+(?:that\s+)?I\s+(?:completed|finished|did|had|held)\b",
    rf"\b(?:an?|my)\s+{_KIND}internship\s+(?:from\s+)?last\s+(?:year|summer|fall|winter|spring)\b",
    rf"\binternship(?:\s+(?:at|with)\s+[^,;:]{{1,40}}?)?\s+(?:(?:(?:that|which|is\s+what)\s+)?(?:first\s+)?taught\s+me\b|(?:is\s+)?where\s+{_I_DID})",
)), re.IGNORECASE)
# "I have not had an internship yet". Any of these words in the sentence turns a claim into a warning.
_NEGATION = re.compile(r"\b(?:not|never|no|without|lack|instead\s+of)\b|n['\u2019]t\b", re.IGNORECASE)


def short_company_name(company: str) -> str:
    return re.sub(r",?\s+(?:inc|llc|ltd|corp|gmbh)\.?$", "", company.strip(), flags=re.IGNORECASE)


def is_internship(job: JobPosting) -> bool:
    """An intern posting. Not if you have taken the internship phrases out of the list: then any mention is fine."""
    return "internship" in FORBIDDEN_PHRASES and bool(_INTERN_WORD.search(job.title))


def judge_internship_mentions(text: str, job: JobPosting) -> list[tuple[str, AuditVerdict]]:
    """Every sentence of a letter with a verdict on its internship mentions, for an intern posting.

    A letter may name the internship it applies for but not claim an earlier one. Wording alone cannot always tell
    these apart. A plain "I am applying for the internship" passes, a clear claim fails, and everything else is a warning.
    """
    title = re.escape(job.title)
    name = re.sub(r"^the\s+", "", short_company_name(job.company), flags=re.IGNORECASE)
    if _INTERN_WORD.fullmatch(name):
        name = ""
    short = re.match(r"(?!intern)\w{4,}", name, re.IGNORECASE)  # "Goldman" for "Goldman Sachs"
    judged = []
    if name:
        text = text.replace(name, name.replace(".", "\0"))  # "J.P. Morgan" does not end a sentence
    for sentence in re.split(r"(?<=[.!?])\s+(?![a-z\s])", text):
        sentence = sentence.replace("\0", ".")
        plain = re.sub(title, "Intern", sentence, flags=re.IGNORECASE)
        if name:
            plain = re.sub(rf"(?<!\w)(?:the\s+)?{re.escape(name)}(?!\w)(?:,?\s+(?:inc|llc|ltd|corp|gmbh)\b\.?)?", "your company", plain, flags=re.IGNORECASE)
        if short:
            plain = re.sub(rf"\b{short[0]}\b", "your company", plain)
        verdict = AuditVerdict.PASS
        if _INTERN_WORD.search(plain):
            if _CLAIM.search(plain) and not _NEGATION.search(plain):
                verdict = AuditVerdict.FAIL
            elif not _APPLICATION.fullmatch(plain.strip()):
                verdict = AuditVerdict.WARN
        judged.append((sentence, verdict))
    return judged


def _check_hard_constraints(
    tailored: TailoredResume,
    profile: MasterProfile,
    rules: ApplicationRules,
) -> list[str]:
    all_text_parts: list[str] = []
    for tproj in tailored.selected_projects:
        for sf in tproj.selected_facts:
            all_text_parts.append(sf.original_text)
    return check_text_hard_constraints(" ".join(all_text_parts), rules, profile)


def _check_listed_skills(
    tailored: TailoredResume,
    projects: list[Project],
    profile: MasterProfile,
) -> list[str]:
    """Skills and stacks are rendered from the saved version, so they must still be in the source YAML."""
    listed = tailored.reordered_skills
    violations = [
        f"Skill '{s}' is not listed as strong in the profile"
        for s in listed.strong if s not in profile.skills.strong
    ]
    violations += [
        f"Skill '{s}' is not in the profile"
        for s in listed.familiar if s not in profile.skills.strong + profile.skills.familiar
    ]
    stacks = {p.id: p.stack for p in projects}
    violations += [
        f"Technology '{t}' is not in the stack of project '{tproj.project_id}'"
        for tproj in tailored.selected_projects
        for t in tproj.stack if t not in stacks.get(tproj.project_id, [])
    ]
    return violations


def _text_similarity(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, a.strip(), b.strip()).ratio()


def save_audit_report(report: AuditReport, job_id: str, version: int) -> Path:
    from src import config
    paths = config.version_paths(job_id, version)
    paths["dir"].mkdir(parents=True, exist_ok=True)
    paths["audit"].write_text(report.model_dump_json(indent=2), encoding="utf-8")
    return paths["audit"]


def print_audit_report(report: AuditReport) -> None:
    verdict_icons = {
        AuditVerdict.PASS: "[green]PASS[/green]",
        AuditVerdict.WARN: "[yellow]WARN[/yellow]",
        AuditVerdict.FAIL: "[red]FAIL[/red]",
    }

    console.print()
    console.rule("[bold]Claim Audit Report[/bold]")
    console.print()

    table = Table(show_header=True)
    table.add_column("Verdict", width=8)
    table.add_column("Fact ID", width=20)
    table.add_column("Reason", ratio=1)

    for entry in report.entries:
        table.add_row(
            verdict_icons[entry.verdict],
            entry.fact_id,
            escape(entry.reason),
        )

    console.print(table)

    if report.hard_constraint_violations:
        console.print()
        console.print("[bold red]Hard Constraint Violations:[/bold red]")
        for v in report.hard_constraint_violations:
            console.print(f"  [red]X[/red] {escape(v)}")

    console.print()
    console.print(
        f"Total: {report.total_claims}  |  "
        f"[green]Pass: {report.passed}[/green]  |  "
        f"[yellow]Warn: {report.warned}[/yellow]  |  "
        f"[red]Fail: {report.failed}[/red]"
    )
    overall_display = verdict_icons[report.overall_verdict]
    console.print(f"Overall: {overall_display}")
    console.print()

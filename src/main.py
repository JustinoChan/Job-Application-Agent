"""Typer CLI: defines all ``python -m src`` commands (pipeline, render-pdf, cover-letter, tracker, ...)."""
from __future__ import annotations

import asyncio
import json
import sys
from datetime import date
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from src import claim_auditor, config, fit_scorer, job_parser, pipeline as pipeline_mod, tracker
from src.models import AuditVerdict, TailoredResume, TrackerEntry, TrackerStatus

app = typer.Typer(
    name="job-agent",
    help="Job Application Agent - truthful resume tailoring from YAML source data.",
    add_completion=False,
)
console = Console()


def _read_multiline_input() -> str:
    console.print(
        "[bold]Paste the job description below.[/bold]\n"
        "[dim]Press Enter twice (blank line) to finish.[/dim]\n"
    )
    lines: list[str] = []
    blank_count = 0
    while True:
        try:
            line = input()
        except EOFError:
            break
        if line.strip() == "":
            blank_count += 1
            if blank_count >= 2:
                break
            lines.append("")
        else:
            blank_count = 0
            lines.append(line)
    return "\n".join(lines).strip()


def _read_job_text(file: Path | None) -> str:
    if file:
        if not file.exists():
            console.print(f"[red]File not found: {file}[/red]")
            raise typer.Exit(1)
        return file.read_text(encoding="utf-8")

    if not sys.stdin.isatty():
        return sys.stdin.read().strip()

    return _read_multiline_input()


@app.command()
def ingest_job(
    file: Optional[Path] = typer.Option(None, "--file", "-f", help="Path to a text file containing the job description"),
    company: Optional[str] = typer.Option(None, "--company", "-c", help="Override company name"),
    title: Optional[str] = typer.Option(None, "--title", "-t", help="Override job title"),
    url: Optional[str] = typer.Option(None, "--url", "-u", help="Job posting URL for reference"),
) -> None:
    """Ingest a job description from a file or interactive paste."""
    config.ensure_directories()
    raw_text = _read_job_text(file)
    if not raw_text:
        console.print("[red]No job description provided.[/red]")
        raise typer.Exit(1)

    profile = config.load_profile()
    projects = config.load_projects()
    rules = config.load_rules()

    job = job_parser.parse_job_description(
        raw_text, profile, projects, rules,
        company_override=company, title_override=title,
    )

    console.print()
    console.print(Panel(
        f"[bold]{job.title}[/bold] at [bold]{job.company}[/bold]\n"
        f"Location: {job.location or 'Not specified'}\n"
        f"Requirements extracted: {len(job.requirements)}\n"
        f"Nice-to-haves: {len(job.nice_to_haves)}\n"
        f"Keywords found: {', '.join(job.extracted_keywords) or 'None'}",
        title="Parsed Job Posting",
    ))

    job_id = tracker.job_id_for_manual_save(config.TRACKER_PATH, job.company, job.title, url)

    if tracker.job_id_exists(config.TRACKER_PATH, job_id):
        console.print(f"[yellow]Job '{job_id}' already exists in tracker. Skipping duplicate entry.[/yellow]")
    else:
        raw_path = config.JOBS_RAW_DIR / f"{job_id}.txt"
        raw_path.write_text(raw_text, encoding="utf-8")

        entry = TrackerEntry(
            job_id=job_id,
            date_added=date.today(),
            company=job.company,
            role=job.title,
            location=job.location,
            url=url,
            status=TrackerStatus.FOUND,
        )
        tracker.add_entry(config.TRACKER_PATH, entry)

        console.print(f"[green]Saved job as:[/green] {job_id}")
        console.print(f"[green]Raw text:[/green] {raw_path}")

    console.print(f"\nRun [bold]python -m src.main tailor {job_id}[/bold] to generate a tailored resume.")


@app.command()
def tailor(
    job_id: str = typer.Argument(help="Job ID from the tracker (or 'latest')"),
) -> None:
    """Generate a tailored resume for a job, then auto-audit it."""
    config.ensure_directories()
    profile = config.load_profile()
    projects = config.load_projects()
    rules = config.load_rules()
    resume_config = config.load_resume_config()

    if job_id == "latest":
        entry = tracker.get_latest_entry(config.TRACKER_PATH)
        if not entry:
            console.print("[red]No entries in tracker.[/red]")
            raise typer.Exit(1)
        job_id = entry.job_id

    raw_path = config.JOBS_RAW_DIR / f"{job_id}.txt"
    if not raw_path.exists():
        console.print(f"[red]Job file not found: {raw_path}[/red]")
        raise typer.Exit(1)

    raw_text = raw_path.read_text(encoding="utf-8")

    entry = tracker.get_entry(config.TRACKER_PATH, job_id)
    company_override = entry.company if entry else None
    title_override = entry.role if entry else None

    console.print()
    result = pipeline_mod.preview_application(
        raw_text,
        profile,
        projects,
        rules,
        resume_config,
        company=company_override,
        title=title_override,
    )
    _print_fit_score(result.fit, result.job)

    if result.fit.recommendation == "skip":
        console.print("[yellow]Fit score is below threshold. Consider skipping this job.[/yellow]")

    try:
        confirm = pipeline_mod.confirm_application(
            raw_text,
            profile,
            projects,
            rules,
            resume_config,
            company=company_override,
            title=title_override,
            url=entry.url if entry else None,
            job_id=job_id,
        )
    except pipeline_mod.PipelineAuditError as exc:
        claim_auditor.print_audit_report(exc.result.report)
        console.print("[bold red]Audit FAILED. Review the resume before proceeding.[/bold red]")
        raise typer.Exit(1)

    paths = config.version_paths(confirm.job_id, confirm.version)
    console.print(f"[green]Resume saved:[/green] {paths['md']}")
    claim_auditor.print_audit_report(result.report)
    console.print(f"[green]Audit saved:[/green] {paths['audit']}")
    console.print(f"[bold green]Resume v{confirm.version:03d} prepared and audit passed.[/bold green]")


@app.command()
def audit(
    job_id: str = typer.Argument(help="Job ID from the tracker, or path to a .meta.json file"),
    version: Optional[int] = typer.Option(None, "--version", "-v", help="Resume version number (default: latest)"),
) -> None:
    """Run truth audit on a previously generated resume."""
    meta_path: Path

    if Path(job_id).suffix in (".json", ".md"):
        p = Path(job_id)
        meta_path = p.with_suffix(".meta.json") if p.suffix == ".md" else p
    else:
        if version is None:
            version = config.next_resume_version(job_id) - 1
            if version < 1:
                console.print(f"[red]No resume versions found for job '{job_id}'.[/red]")
                raise typer.Exit(1)
        paths = config.version_paths(job_id, version)
        meta_path = paths["meta"]

    if not meta_path.exists():
        console.print(f"[red]Metadata file not found: {meta_path}[/red]")
        console.print("[dim]The audit command requires the .meta.json sidecar file.[/dim]")
        raise typer.Exit(1)

    tailored = TailoredResume.model_validate_json(meta_path.read_text(encoding="utf-8"))

    profile = config.load_profile()
    projects = config.load_projects()
    rules = config.load_rules()

    report = claim_auditor.audit_resume(tailored, projects, profile, rules)
    claim_auditor.print_audit_report(report)


@app.command()
def render_pdf(
    job_id: str = typer.Argument(help="Job ID from the tracker"),
    version: Optional[int] = typer.Option(None, "--version", "-v", help="Resume version (default: latest)"),
    allow_warn: bool = typer.Option(False, "--allow-warn", help="Proceed even if audit has warnings"),
) -> None:
    """Render a tailored resume to HTML and PDF."""
    if version is None:
        version = config.next_resume_version(job_id) - 1
        if version < 1:
            console.print(f"[red]No resume versions found for job '{job_id}'.[/red]")
            raise typer.Exit(1)

    profile = config.load_profile()
    projects = config.load_projects()
    rules = config.load_rules()

    try:
        tailored = pipeline_mod.load_tailored_resume(job_id, version)
    except FileNotFoundError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1)

    report = claim_auditor.audit_resume(tailored, projects, profile, rules)
    claim_auditor.print_audit_report(report)

    if report.overall_verdict == AuditVerdict.FAIL:
        console.print("[bold red]Audit FAILED. PDF generation blocked.[/bold red]")
        console.print("[dim]Fix the resume and re-run the tailor command first.[/dim]")
        raise typer.Exit(1)

    if report.overall_verdict == AuditVerdict.WARN and not allow_warn:
        console.print("[bold yellow]Audit has warnings. Use --allow-warn to proceed.[/bold yellow]")
        raise typer.Exit(1)

    try:
        html_path = pipeline_mod.render_resume_html_for_version(job_id, version, profile, projects, rules)
        console.print(f"[green]HTML saved:[/green] {html_path}")
        pdf_path = asyncio.run(
            pipeline_mod.render_resume_pdf_for_version(job_id, version, profile, projects, rules)
        )
    except pipeline_mod.PipelineAuditError:
        console.print("[bold red]Audit FAILED. PDF generation blocked.[/bold red]")
        raise typer.Exit(1)

    console.print(f"[green]PDF saved:[/green] {pdf_path}")

    console.print(f"\n[bold green]Resume v{version:03d} rendered successfully.[/bold green]")


@app.command(name="cover-letter")
def cover_letter_cmd(
    job_id: str = typer.Argument(help="Job ID from the tracker"),
    resume_version: Optional[int] = typer.Option(None, "--resume-version", help="Resume version to base cover letter on (default: latest)"),
) -> None:
    """Generate a truthful cover letter for a job using OpenClaw."""
    config.ensure_directories()
    profile = config.load_profile()
    projects = config.load_projects()
    rules = config.load_rules()

    try:
        result = asyncio.run(
            pipeline_mod.generate_cover_letter_for_job(
                job_id, profile, projects, rules, resume_version=resume_version,
            )
        )
    except FileNotFoundError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1)
    except pipeline_mod.CoverLetterAuditError as exc:
        claim_auditor.print_audit_report(exc.report)
        console.print("[bold red]Cover letter audit FAILED. Nothing was saved.[/bold red]")
        raise typer.Exit(1)
    except Exception as exc:
        console.print(f"[red]Cover letter generation failed: {exc}[/red]")
        raise typer.Exit(1)

    paths = config.cover_letter_version_paths(result.job_id, result.version)
    console.print(f"[green]Cover letter saved:[/green] {paths['md']}")
    claim_auditor.print_audit_report(result.report)
    if result.report.overall_verdict == AuditVerdict.FAIL:
        console.print("[bold yellow]Cover letter draft saved, but audit FAILED. PDF generation is blocked.[/bold yellow]")
        console.print("[dim]Review the audit and regenerate or edit the source facts before rendering PDF.[/dim]")
    else:
        console.print(f"[bold green]Cover letter v{result.version:03d} prepared.[/bold green]")
        option = " --allow-warn" if result.report.overall_verdict == AuditVerdict.WARN else ""
        console.print(f"Run [bold]python -m src.main render-cover-letter-pdf {result.job_id}{option}[/bold] to generate PDF.")


@app.command(name="render-cover-letter-pdf")
def render_cover_letter_pdf(
    job_id: str = typer.Argument(help="Job ID from the tracker"),
    version: Optional[int] = typer.Option(None, "--version", "-v", help="Cover letter version (default: latest)"),
    allow_warn: bool = typer.Option(False, "--allow-warn", help="Proceed even if audit has warnings"),
) -> None:
    """Render a cover letter to HTML and PDF."""
    if version is None:
        try:
            version = pipeline_mod.resolve_latest_cover_letter_version(job_id)
        except FileNotFoundError as exc:
            console.print(f"[red]{exc}[/red]")
            raise typer.Exit(1)

    profile = config.load_profile()
    projects = config.load_projects()
    rules = config.load_rules()

    try:
        pdf_path = asyncio.run(
            pipeline_mod.render_cover_letter_pdf_for_version(
                job_id, version, profile, projects, rules, allow_warn=allow_warn,
            )
        )
    except FileNotFoundError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1)
    except pipeline_mod.CoverLetterAuditError as exc:
        claim_auditor.print_audit_report(exc.report)
        if exc.report.overall_verdict == AuditVerdict.WARN:
            console.print("[bold yellow]Audit has warnings. Use --allow-warn to proceed.[/bold yellow]")
        else:
            console.print("[bold red]Audit FAILED. PDF generation blocked.[/bold red]")
        raise typer.Exit(1)

    console.print(f"[green]HTML saved:[/green] {pdf_path.with_suffix('.html')}")
    console.print(f"[green]PDF saved:[/green] {pdf_path}")
    console.print(f"\n[bold green]Cover letter v{version:03d} rendered successfully.[/bold green]")


@app.command()
def log(
    job_id: str = typer.Argument(help="Job ID to update"),
    new_status: str = typer.Argument(help="New status (found, prepared, reviewed, submitted, rejected, interview, assessment, offer, ghosted, archived)"),
    notes: Optional[str] = typer.Option(None, "--notes", "-n", help="Add notes"),
    response_date: Optional[str] = typer.Option(None, "--response-date", help="Date you received a response, YYYY-MM-DD"),
    response_type: Optional[str] = typer.Option(None, "--response-type", help="Response type, e.g. recruiter_screen, rejection, offer"),
    interview_stage: Optional[str] = typer.Option(None, "--interview-stage", help="Current interview stage"),
    source_quality: Optional[int] = typer.Option(None, "--source-quality", min=1, max=5, help="Source quality rating from 1-5"),
) -> None:
    """Update tracker status for a job application."""
    try:
        status_enum = TrackerStatus(new_status)
    except ValueError:
        valid = ", ".join(s.value for s in TrackerStatus)
        console.print(f"[red]Invalid status '{new_status}'. Valid: {valid}[/red]")
        raise typer.Exit(1)

    parsed_response_date = None
    if response_date:
        try:
            parsed_response_date = date.fromisoformat(response_date)
        except ValueError:
            console.print("[red]Invalid --response-date. Use YYYY-MM-DD.[/red]")
            raise typer.Exit(1)

    found = tracker.update_status(
        config.TRACKER_PATH,
        job_id,
        status_enum,
        notes=notes,
        response_date=parsed_response_date,
        response_date_set=response_date is not None,
        response_type=response_type,
        response_type_set=response_type is not None,
        interview_stage=interview_stage,
        interview_stage_set=interview_stage is not None,
        source_quality=source_quality,
        source_quality_set=source_quality is not None,
    )
    if found:
        console.print(f"[green]Updated {job_id} -> {new_status}[/green]")
    else:
        console.print(f"[red]Job ID '{job_id}' not found in tracker.[/red]")
        raise typer.Exit(1)


@app.command(name="backup-tracker")
def backup_tracker_cmd(
    backup_dir: Optional[Path] = typer.Option(None, "--dir", help="Directory for the backup CSV (default: jobs/)"),
) -> None:
    """Create a timestamped backup of jobs/tracker.csv."""
    path = tracker.backup_tracker(config.TRACKER_PATH, backup_dir=backup_dir)
    console.print(f"[green]Tracker backup saved:[/green] {path}")


@app.command(name="restore-tracker")
def restore_tracker_cmd(
    backup_path: Path = typer.Argument(help="Path to a tracker backup CSV"),
    no_pre_restore_backup: bool = typer.Option(False, "--no-pre-restore-backup", help="Do not save the current tracker before restoring"),
) -> None:
    """Restore jobs/tracker.csv from a backup CSV."""
    try:
        pre_restore = tracker.restore_tracker(
            config.TRACKER_PATH,
            backup_path,
            create_pre_restore_backup=not no_pre_restore_backup,
        )
    except (FileNotFoundError, ValueError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1)
    if pre_restore:
        console.print(f"[yellow]Current tracker backed up first:[/yellow] {pre_restore}")
    console.print(f"[green]Tracker restored from:[/green] {backup_path}")


@app.command()
def status(
    filter_status: Optional[str] = typer.Option(None, "--filter", "-f", help="Filter by status"),
) -> None:
    """Display the application tracker."""
    status_filter = None
    if filter_status:
        try:
            status_filter = TrackerStatus(filter_status)
        except ValueError:
            valid = ", ".join(s.value for s in TrackerStatus)
            console.print(f"[red]Invalid status '{filter_status}'. Valid: {valid}[/red]")
            raise typer.Exit(1)

    entries = tracker.list_entries(config.TRACKER_PATH, status_filter)
    tracker.print_tracker(entries)


@app.command()
def pipeline(
    file: Optional[Path] = typer.Option(None, "--file", "-f", help="Path to job description file"),
    company: Optional[str] = typer.Option(None, "--company", "-c", help="Override company name"),
    title: Optional[str] = typer.Option(None, "--title", "-t", help="Override job title"),
    url: Optional[str] = typer.Option(None, "--url", "-u", help="Job posting URL"),
) -> None:
    """Run the full pipeline: ingest -> score -> tailor -> audit."""
    config.ensure_directories()
    profile = config.load_profile()
    projects = config.load_projects()
    rules = config.load_rules()
    resume_config = config.load_resume_config()

    raw_text = _read_job_text(file)
    if not raw_text:
        console.print("[red]No job description provided.[/red]")
        raise typer.Exit(1)

    console.print()
    result = pipeline_mod.preview_application(
        raw_text,
        profile,
        projects,
        rules,
        resume_config,
        company=company,
        title=title,
    )
    console.print(Panel(
        f"[bold]{result.job.title}[/bold] at [bold]{result.job.company}[/bold]\n"
        f"Location: {result.job.location or 'Not specified'}\n"
        f"Keywords: {', '.join(result.job.extracted_keywords) or 'None'}",
        title="Parsed Job Posting",
    ))

    _print_fit_score(result.fit, result.job)
    claim_auditor.print_audit_report(result.report)

    try:
        confirm = pipeline_mod.confirm_application(
            raw_text,
            profile,
            projects,
            rules,
            resume_config,
            company=company,
            title=title,
            url=url,
        )
    except pipeline_mod.PipelineAuditError as exc:
        claim_auditor.print_audit_report(exc.result.report)
        console.print("\n[bold red]Audit FAILED. Nothing was saved.[/bold red]")
        raise typer.Exit(1)

    paths = config.version_paths(confirm.job_id, confirm.version)

    console.print()
    console.rule("[bold]Pipeline Complete[/bold]")
    console.print(f"Job ID:      {confirm.job_id}")
    console.print(f"Version:     v{confirm.version:03d}")
    console.print(f"Fit:         {result.fit.recommendation} ({result.fit.overall_score:.0%})")
    console.print(f"Audit:       {confirm.audit_verdict}")
    console.print(f"Resume:      {paths['md']}")
    console.print(f"Audit file:  {paths['audit']}")
    console.print("\n[bold green]Ready for review.[/bold green]")
    console.print(f"Run [bold]python -m src.main render-pdf {confirm.job_id}[/bold] to generate PDF.")


@app.command()
def rescore(
    status_filter: Optional[str] = typer.Option(None, "--status", "-s", help="Only rescore jobs with this status (e.g. submitted)"),
    job_id_filter: Optional[str] = typer.Option(None, "--job", "-j", help="Rescore a single job ID"),
) -> None:
    """Re-parse and re-score all tracked jobs that have raw files."""
    profile = config.load_profile()
    projects = config.load_projects()
    rules = config.load_rules()

    filter_enum = None
    if status_filter:
        try:
            filter_enum = TrackerStatus(status_filter)
        except ValueError:
            valid = ", ".join(s.value for s in TrackerStatus)
            console.print(f"[red]Invalid status '{status_filter}'. Valid: {valid}[/red]")
            raise typer.Exit(1)

    entries = tracker.list_entries(config.TRACKER_PATH, filter_enum)
    if job_id_filter:
        entries = [e for e in entries if e.job_id == job_id_filter]

    updated = 0
    skipped = 0
    for entry in entries:
        raw_path = config.JOBS_RAW_DIR / f"{entry.job_id}.txt"
        if not raw_path.exists():
            skipped += 1
            continue

        raw_text = raw_path.read_text(encoding="utf-8")
        job = job_parser.parse_job_description(
            raw_text, profile, projects, rules,
            company_override=entry.company,
            title_override=entry.role,
        )
        fit = fit_scorer.score_fit(job, profile, projects, rules)

        old_score = entry.fit_score or 0.0
        new_score = fit.overall_score
        if abs(old_score - new_score) > 0.001:
            tracker.update_status(
                config.TRACKER_PATH, entry.job_id, None,
                fit_score=new_score,
            )
            delta = new_score - old_score
            sign = "+" if delta > 0 else ""
            console.print(
                f"  {entry.job_id[:60]:<60} "
                f"{old_score:.0%} -> {new_score:.0%} ({sign}{delta:.0%})"
            )
            updated += 1

    console.print(f"\n[green]Updated {updated} scores[/green], {skipped} skipped (no raw file).")


def _print_fit_score(fit, job) -> None:
    matched = [m for m in fit.skill_matches if m.matched]
    unmatched_req = fit.missing_required
    unmatched_nice = fit.missing_nice_to_haves

    console.print(Panel(
        f"Overall: [bold]{fit.recommendation.upper()}[/bold] ({fit.overall_score:.0%})\n\n"
        f"[green]Strong matches:[/green]\n"
        + "\n".join(f"  + {m.skill}" for m in matched) + "\n\n"
        + (f"[red]Missing required:[/red]\n"
           + "\n".join(f"  - {s}" for s in unmatched_req) + "\n\n" if unmatched_req else "")
        + (f"[yellow]Missing nice-to-haves:[/yellow]\n"
           + "\n".join(f"  ~ {s}" for s in unmatched_nice) if unmatched_nice else ""),
        title=f"Fit Score: {job.company} - {job.title}",
    ))

    if fit.project_scores:
        table = Table(title="Project Relevance", show_header=True)
        table.add_column("Project")
        table.add_column("Score", justify="right")
        table.add_column("Matched Keywords")
        for ps in fit.project_scores:
            table.add_row(
                ps.project_name,
                f"{ps.relevance_score:.0%}",
                ", ".join(ps.matched_keywords[:5]) or "-",
            )
        console.print(table)


if __name__ == "__main__":
    app()

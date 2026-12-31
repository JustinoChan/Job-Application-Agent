# Job Application Agent

A truth-constrained, proactive personal job-hunting agent. It scrapes new job postings on a schedule, scores each one against your real skills and projects, and only when you ask does it generate a tailored resume and cover letter. Every resume bullet is checked against facts you wrote yourself, and a bullet with no source blocks the PDF. Cover letters are written by a language model. A separate heuristic check looks for unsupported technologies, numbers and claims, but it cannot prove that a letter is true, so read every letter before you send it.

## How it works

```
                         ┌──────── proactive, on a schedule (every 4h) ────────┐
 Job boards (Greenhouse, Lever, Ashby, Workday, HN "Who is hiring")
        │  scraper (GCP VM, systemd timer)
        ▼
   POST /api/applications/discover        ← idempotent per posting
        │
        ▼
   Job Parser (deterministic)  ──►  extract company/title, sections,
        │                            requirements, keywords, level
        ▼
   Fit Scorer (deterministic)  ──►  one explainable % + recommendation
        │                            (skip if below threshold)
        ▼
   Tracker (CSV) records it as "found"   ──►  Discord ping if high-fit
        │
        ▼   ============ MANUAL REVIEW at the dashboard ============
        ▼   (on demand — I decide which jobs are worth it)
        ▼
   Resume Tailor (code) ─► select & reorder my approved facts
        │
        ▼
   Claim Auditor (code) ─► verify every bullet vs YAML; FAIL blocks the PDF
        │
        ▼
   Cover Letter (LLM writes) ─► heuristic check (code); FAIL blocks the PDF
        │                            read it before you send it
        ▼
   PDF Renderer (Jinja2 → Playwright/Chromium)
        │
        ▼
   Versioned artifacts: resume + cover letter (md / html / pdf / meta / audit)
```

The key constraint: the resume tailor selects and reorders from approved facts in `data/project_bank.yaml` ([sample](data/sample_project_bank.yaml)). It cannot invent companies, titles, internships, metrics, or technologies. Cover letters are LLM-written. They pass a separate heuristic check that flags known technology names and digit numbers it cannot find in your data or the job posting.

## Architecture

Three components run together:

```
┌────────────────────────────┐     ┌────────────────────────────┐
│  GCP VM (e2-micro)         │     │  Local machine             │
│                            │     │                            │
│  Scraper (systemd timer)   │     │  FastAPI backend :8000     │
│    every 4h                │     │    AUTH_MODE=token         │
│    • Greenhouse boards     │     │    Bearer token auth       │
│    • Lever boards          ├────►│    OpenClaw (cover letters)│
│    • Ashby boards          │     │    Playwright (PDF)        │
│    • Workday boards        │     │                            │
│    • HN Who Is Hiring      │     │  tracker.csv on disk       │
│    POSTs /discover         │     │                            │
└────────────────────────────┘     └────────────────────────────┘
            ▲                                  ▲
            │            Cloudflare Tunnel     │
            │      api.<your-domain>           │
            │                                  │
            └──────────────────┬───────────────┘
                               │
                  ┌────────────┴───────────────┐
                  │  Cloudflare Pages          │
                  │  www.<your-domain>         │
                  │                            │
                  │  React dashboard           │
                  │   • sortable table         │
                  │   • fit / company / search │
                  │   • star, bulk archive     │
                  │   • per-job resume + audit │
                  └────────────────────────────┘
```

- **Backend** owns the YAML truth, the audit, and the artifact files. Stateless except for `jobs/tracker.csv` and the `outputs/` tree.
- **Scraper** is a one-shot Python service on a small VM that fires every 4h via a systemd timer. It pulls postings from public board APIs and POSTs each to the backend's idempotent `/api/applications/discover` endpoint.
- **Dashboard** is a static React/Vite bundle hosted on Cloudflare Pages, calling the same backend through the Tunnel.

## Project structure

```
job-application-agent/
  data/
    master_profile.yaml          # your profile (gitignored)
    project_bank.yaml            # approved project facts (gitignored)
    master_resume.yaml           # tailoring caps
    application_rules.yaml       # hard constraints + synonyms
    sample_master_profile.yaml   # committed template
    sample_project_bank.yaml     # committed template
  jobs/
    raw/                         # saved job description text
    tracker.csv                  # application tracker (gitignored)
  outputs/
    resumes/{job-id}/
      resume_v001.md             # tailored markdown
      resume_v001.meta.json      # structured metadata
      resume_v001.audit.json     # truth audit report
      resume_v001.html / .pdf    # rendered
    cover_letters/{job-id}/
      cover_letter_v001.{md,meta.json,audit.json,html,pdf}
  templates/
    resume_template.html
    cover_letter_template.html
  src/
    main.py                      # Typer CLI
    models.py                    # Pydantic data models
    config.py                    # paths and YAML loaders
    job_parser.py                # job description parser
    fit_scorer.py                # compatibility scoring
    resume_tailor.py             # project/skill selection
    claim_auditor.py             # truth verification gate
    pdf_renderer.py              # Jinja2 + Playwright
    pipeline.py                  # shared CLI/API orchestration
    job_scraper.py               # safe URL fetch + optional AI extraction
    cover_letter.py              # OpenClaw-backed cover letter generation
    openclaw_adapter.py          # runs the openclaw command
    browser_apply.py             # pre-fills Greenhouse/Lever forms, stops before submit
    notifications.py             # Discord ping for high-fit jobs
    tracker.py                   # CSV tracker + schema migrations
    filelock.py                  # portalocker-backed locks
  server/
    app.py                       # FastAPI entrypoint
    auth.py                      # token / Cloudflare Access auth
    routers/
      applications.py            # discover, preview, confirm, star, bulk-archive, search, ...
      dashboard.py               # stats
  scraper/                       # runs on the GCP VM
    main.py                      # entrypoint, dispatches by source kind
    config.py                    # env-based config
    api_client.py                # POSTs to /discover
    sources/
      __init__.py                # SourceFn registry + WatchlistEntry
      greenhouse.py / lever.py / ashby.py / workday.py / hn_who_is_hiring.py
      _html.py / _date.py / _match.py
    deploy/
      scraper.service            # systemd one-shot unit
      scraper.timer              # fires every 4h with jitter
      install.sh                 # clones the repo, sets up venv + systemd
    watchlist.example.yaml       # 70 starter sources
  web/
    src/
      api/{client.ts,types.ts}
      pages/{Dashboard,AddApplication,JobDetail,Login}.tsx
      components/{ApplicationTable,FilterBar,...}.tsx
      styles.css
  skills/
    job-apply-assist/SKILL.md    # OpenClaw / Claude-style chat skill
  tests/                         # unit tests, no server needed
  api_tests/                     # checks against a running backend
  start.bat                      # Windows: starts the tunnel and the backend
```

## Try it with sample data

No accounts, server or API keys needed. You need Git and Python 3.11 or newer.

- **Windows**: use PowerShell. If it refuses to run the activate script, run `Set-ExecutionPolicy -Scope Process RemoteSigned` first and answer `Y`.
- **Linux and macOS**: create the environment with `python3 -m venv .venv`. On a fresh Debian or Ubuntu machine, install the `python3-venv` package first, and use `playwright install --with-deps chromium`, which also installs the system libraries Chromium needs.

This runs the whole resume pipeline on a sample profile and job posting:

```bash
git clone https://github.com/JustinoChan/Job-Application-Agent.git
cd Job-Application-Agent
python -m venv .venv
# Windows: .\.venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -e .
playwright install chromium

cp data/sample_master_profile.yaml data/master_profile.yaml
cp data/sample_project_bank.yaml data/project_bank.yaml
python -m src.main pipeline --file tests/sample_job_react.txt --company ExampleCo --title "Software Engineer"
python -m src.main render-pdf <job-id>    # the pipeline prints the job ID
```

You get a fit score, the matched and missing keywords, the audit table, and a PDF in `outputs/resumes/`.

## Setup

### Backend (local machine)

The notes for Windows, Linux and macOS above apply here too.

```bash
git clone https://github.com/JustinoChan/Job-Application-Agent.git
cd Job-Application-Agent

python -m venv .venv

# Windows
.\.venv\Scripts\activate
# macOS/Linux
source .venv/bin/activate

pip install -e .

# Chromium for PDF rendering (one-time)
playwright install chromium
```

Copy the sample YAML files and edit them with your real data:

```bash
cp data/sample_master_profile.yaml data/master_profile.yaml
cp data/sample_project_bank.yaml data/project_bank.yaml
```

Configure the FastAPI environment:

```bash
cp .env.example .env
# Then set in .env:
#   AUTH_MODE=token
#   API_TOKEN=<a long random string — VM and dashboard will both use this>
#   CORS_ORIGINS=https://www.<your-domain>   # only if you host the dashboard
```

### Web dashboard

You need Node.js 20 or newer. To use the dashboard on your own machine, start the backend ([Running the system](#running-the-system), step 1), then:

```bash
cd web
npm install
npm run dev
```

Open http://localhost:5173 and log in with your `API_TOKEN`. The dev server passes API calls on to port 8000, so you do not have to set an API address, and you do not need the tunnel or the VM.

To host the dashboard, first create the file `web/.env.production` with the public address of your API:

```text
VITE_API_URL=https://api.<your-domain>
```

Then build it and deploy `web/dist/` to Cloudflare Pages:

```bash
npm run build   # output: web/dist/
```

Vite reads this file from `web/`, not from the `.env` in the repo root. Git does not ignore it, and the address ends up in the public bundle, so never put a token there.

The Login page asks for the `API_TOKEN` and stashes it in `localStorage`.

### OpenClaw (optional)

Cover letters and the `Fetch with AI` button need [OpenClaw](https://docs.openclaw.ai), a separate program. Install it, set it up and keep its gateway running. Everything else works without it. If the `openclaw` command is not on your PATH, set its full path as `OPENCLAW_COMMAND` in `.env`.

On Windows, install OpenClaw with npm, as its [PowerShell installer](https://docs.openclaw.ai/install/installer) does by default; the path then ends in `openclaw.cmd`. This tool refuses any other `.cmd` file, for example from pnpm: the prompt contains text from the job posting, and Windows could run parts of that text as commands.

The cover-letter prompt contains your name, education, skills and the selected project facts. OpenClaw passes it on to the model you set up in OpenClaw.

### Cloudflare Tunnel

Create a Tunnel pointing your API hostname at `http://127.0.0.1:8000`. Cloudflare's [guide](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/do-more-with-tunnels/local-management/create-local-tunnel/) covers the login, creating the tunnel and its DNS entry. The config file:

```yaml
# ~/.cloudflared/config.yml
tunnel: <your-tunnel-id>
ingress:
  - hostname: api.<your-domain>
    service: http://127.0.0.1:8000
  - service: http_status:404
```

Do **not** layer Cloudflare Access on top of the API hostname — the VM can't follow Access auth redirects. Bearer-token auth on FastAPI is the gate.

### Scraper on your own machine

The scraper also runs without the VM. From the repo folder, with the backend running and the virtual environment active:

```bash
cp scraper/.env.example scraper/.env
# Then set in scraper/.env:
#   API_BASE_URL=http://127.0.0.1:8000
#   API_TOKEN=<the same token from backend .env>

# Sends one made-up posting to the backend, scrapes nothing
python -m scraper.main --self-test

# Real run: choose your sources first
cp scraper/watchlist.example.yaml scraper/watchlist.yaml
python -m scraper.main
```

The example watchlist has 70 sources and the scraper waits a second between requests, so shorten the list for a first run. It skips postings dated more than 30 days ago (Greenhouse jobs count from the day they were first published); change `MAX_POSTING_AGE_DAYS` in `scraper/.env`, or set it to 0 to keep them all.

### GCP VM (scraper)

Provision an `e2-micro` (free-tier eligible) Debian 12+ instance in `us-west1-a` or similar. Then from your local machine:

```bash
# Copy the installer
gcloud compute scp scraper/deploy/install.sh <instance-name>:install.sh --zone=<zone>

# SSH in
gcloud compute ssh <instance-name> --zone=<zone>
```

On the VM:

```bash
# Clones the public repo, sets up the venv, installs systemd units
sudo bash ~/install.sh

# Configure scraper env (paste the same API_TOKEN as the backend)
sudo nano /opt/job-application-agent/scraper/.env
# Set:
#   API_BASE_URL=https://api.<your-domain>
#   API_TOKEN=<the same token from backend .env>

# Self-test end-to-end (requires backend + tunnel running)
cd /opt/job-application-agent
sudo -u scraper scraper/.venv/bin/python -m scraper.main --self-test

# Enable the recurring timer
sudo systemctl enable --now scraper.timer
```

The self-test posting shows up on the dashboard's `Discoveries` tab as `SelfTestCo` if its fit score reaches `min_fit_score_to_apply` in `data/application_rules.yaml`. You can delete that row on the dashboard. As long as it is there, later self-tests report `exists=1`.

To install from a private copy of the repo, run `sudo env REPO_URL=git@github.com:<you>/<repo>.git bash ~/install.sh` instead. The first run prints an SSH public key: add it under GitHub → your repo → Settings → Deploy keys (read-only), then run the same command again.

## Running the system

The end-to-end scraper → tracker → dashboard pipeline spans three running services plus the hosted dashboard. On a single machine you only need step 1 and `npm run dev`.

### 1. Local machine — FastAPI backend

From the repo folder:

```bash
# Windows
.\.venv\Scripts\python -m uvicorn server.app:app --host 127.0.0.1 --port 8000
# macOS/Linux
.venv/bin/python -m uvicorn server.app:app --host 127.0.0.1 --port 8000
```

On Windows, `start.bat` starts the Cloudflare Tunnel in a second window and then this backend. Set `TUNNEL_NAME` at the top of the file to your own tunnel first.

Sanity checks:

```text
http://127.0.0.1:8000/health
http://127.0.0.1:8000/api/applications/openclaw-status   (requires Bearer)
```

Restart whenever you edit `.env`, `master_profile.yaml`, `project_bank.yaml`, or `application_rules.yaml`.

### 2. Local machine — Cloudflare Tunnel

```powershell
cloudflared tunnel run <your-tunnel-name>
```

Sanity check from anywhere (or the VM):

```bash
curl -fsS https://api.<your-domain>/health
# {"status":"ok"}
```

### 3. GCP VM — scraper

Runs automatically every 4 hours under systemd. To trigger manually:

```bash
sudo systemctl start scraper.service
sudo journalctl -u scraper.service --since '5 minutes ago' --no-pager
systemctl list-timers scraper.timer
```

To deploy code updates pushed to `main`:

```bash
cd /opt/job-application-agent
sudo -u scraper git pull
sudo bash /opt/job-application-agent/scraper/deploy/install.sh
```

The installer is idempotent — it preserves your `.env` and `watchlist.yaml`, only re-syncing systemd units and venv deps.

### 4. Browser — dashboard

Open `https://www.<your-domain>` (Cloudflare Pages), or http://localhost:5173 if you run `npm run dev`. Log in with your `API_TOKEN`. You'll see:

- Two tabs: `Discoveries` for new jobs (`found`, `prepared`, `reviewed`), and `Applied Tracker` for jobs you have applied to. The page opens on `Applied Tracker`, so a new tracker looks empty at first.
- A table of every application on the tab with sortable columns (company, role, status, fit %, posted date, updated)
- A filter bar (min fit % slider, company name filter, full-text search across saved postings)
- Star button per row, multi-select checkboxes with bulk-archive action
- Per-job detail page with resume preview, audit report, cover-letter generation
- `Apply in Browser` on that page, once the job has a resume and a URL: opens the Greenhouse or Lever form in a browser on the backend machine, fills in the fields it knows, attaches the resume PDF and stops before submit. If several upload fields are not marked, it attaches nothing and you add the file yourself. This also works for a Greenhouse job that links to the company's own site, if the scraper found it on a Greenhouse board

## CLI usage (interactive resume tailoring)

The CLI still works for one-shot manual flows.

```bash
# Full pipeline (parse + score + tailor + audit)
python -m src.main pipeline --file job_description.txt --company "ExampleCo" --title "Software Engineer"

# Then render the PDF
python -m src.main render-pdf exampleco-software-engineer-20260514

# Cover letter (needs OpenClaw, see Setup)
python -m src.main cover-letter <job-id>
python -m src.main render-cover-letter-pdf <job-id>

# Tracker
python -m src.main status
python -m src.main log <job-id> submitted --notes "Applied via website"
python -m src.main log <job-id> interview --response-date 2026-06-03 --response-type recruiter_screen --interview-stage recruiter --source-quality 4
python -m src.main backup-tracker
python -m src.main restore-tracker jobs/tracker.backup-20260603-120000.csv
```

Versions are monotonic per `job-id` — each `tailor` run writes `resume_v001.md`, `resume_v002.md`, etc. and never overwrites.

The `job-id` is the company, title and date. A second opening with the same three but another URL gets `-2`, `-3` and so on, and an ID longer than 60 characters is cut and ends in a short hash.

## Truth audit

The claim auditor is a required gate. Every resume bullet must trace back to an approved fact in `data/project_bank.yaml`:

- **PASS**: bullet matches a source fact exactly (spacing aside)
- **WARN**: small wording change (similarity of at least 85%) with the same numbers
- **FAIL**: no matching source, a changed number, a listed skill or technology that is no longer in your YAML, or a violated hard constraint

Hard constraints are phrases that must not appear in a resume bullet or a cover letter:

- your own `never_claim` entries, in [data/application_rules.yaml](data/application_rules.yaml) and in the `constraints` section of your profile. They match as whole words or phrases, so keep them short: `Kubernetes` works, a long sentence never matches.
- a fixed list in [src/claim_auditor.py](src/claim_auditor.py) (`FORBIDDEN_PHRASES`), for example "internship", "work experience" and "worked at". It assumes that you have no such experience, and the profile and resume have no section for past jobs. If you do have some, remove these phrases there and from your `never_claim` entries. A cover letter for a job with "intern" in its title may name that internship: "I am applying for the internship" passes, a clear claim such as "During my internship at Google, I built ..." is a FAIL, and any other mention is a WARN that quotes the sentence. That includes claims in less common words or with a word like "not" in the sentence, so check it. Only words with "intern" are found: "co-op" is not.

`render-pdf` and `render-cover-letter-pdf` re-run the audit before generating a PDF and block on FAIL. WARN blocks both commands unless `--allow-warn` is passed, so read the printed audit before you use that option. The dashboard blocks only on FAIL: a cover letter with warnings still becomes a PDF there, so read its audit on the Cover Letter tab first. It checks a saved resume again only when it creates its preview or PDF for the first time.

Cover letters get a different, heuristic check:

- **FAIL**: a known technology that is in neither your data nor the keywords the parser found in the posting, a digit number that is in neither your data nor the posting, a forbidden phrase, or a claim with almost no overlap with your facts
- **WARN**: a number or a claimed technology that comes only from the job posting, a technology that is also the employer's name, an unclear mention of an internship, or a claim with little overlap

Generic framing sentences ("Thank you for your time") and sentences the code does not recognize as a claim are not checked for overlap. The check knows only a fixed list of technology names, and it does not catch false claims made in words, such as "five years of experience", a degree or an employer. PASS does not mean that a letter is true, so read it before sending.

## Tracker

Applications flow through these statuses:

`found → prepared → reviewed → submitted → {interview, assessment, offer, rejected, ghosted, archived}`

The scraper inserts new postings as `found`. You review on the dashboard, then click `Generate Resume` (or run `python -m src.main tailor <job-id>`) to advance to `prepared` with a versioned audited resume attached. Manual status updates from there. For a job you add by hand, the button on the Add Application page is `Save to Tracker`. If you save the same company, role and URL again, its row is reused, whatever day it was added (without a URL, only on the same day): an archived job goes back to `prepared`, and one that is already `reviewed`, `submitted` or further along keeps its status.

At the end of each scraper run that sent postings, jobs that are still `found` more than 7 days after they were found are archived, unless you starred them. `Show archived` on the dashboard lists them.

The tracker also captures lightweight application feedback: `response_date`, `response_type`, `interview_stage`, and `source_quality` (1-5). These fields let the dashboard report real response rate and source quality instead of only counting status changes. A job with a recorded response counts as submitted, even if you did not change its status.

The tracker.csv schema auto-migrates on each read — adding a new column to `TRACKER_COLUMNS` requires only a one-line entry in `_COLUMN_DEFAULTS` in [src/tracker.py](src/tracker.py), no manual migration script. Before risky tracker work, run `python -m src.main backup-tracker`; restoring with `restore-tracker` automatically saves a `tracker.pre-restore-*.csv` copy first.

## Tests

```bash
pip install -e ".[dev]"
python -m pytest tests/ -v

# If Windows temp permissions get cranky:
python -m pytest tests/ -v --basetemp .pytest_tmp_run
```

`api_tests/` calls a running backend (default `http://127.0.0.1:8000`, or set `API_BASE_URL`). It reads `API_TOKEN` from your environment or `.env`:

```bash
python -m pytest api_tests/ -v
```

## Roadmap

- **v0.1** CLI pipeline with fit scoring, resume tailoring, truth audit, CSV tracker
- **v0.2** PDF generation via Playwright, per-job resume versioning, audit gate
- **v0.3** React dashboard, FastAPI backend, safe URL scraping, preview/confirm
- **v0.4** Proactive scraper on GCP VM, multi-source watchlist (Greenhouse / Lever / Ashby / Workday / HN), Bearer-token auth, sortable / filterable dashboard with star + bulk-archive + full-text search, `posted_at` capture from sources
- **v0.5 (current)** Cover-letter generation with audit-visible drafts, Discord notifications for high-fit roles, tracker backup/restore commands, response-feedback fields for tracking outcomes, and a first version of browser form pre-fill for Greenhouse and Lever (stops before submit)
- **v0.6** Semantic fit scoring with embeddings while preserving the explainable deterministic score
- **v0.7** Browser form filling for more sites

## License

MIT 2026

# Applier Agents: a multi-agent job application assistant

A team of small agents that finds hiring posts and job alerts, scores them against one resume, writes a tailored
one-page resume, cover letter and email for the best matches, checks every draft, sends only what passes (or what you
approve), follows up, and emails you a daily summary.

```
Inbox -> Mailer -> Scout -> Reader -> Scorer -> Writer -> Reviewer -> Mailer -> Company-Site -> Reporter
```

See **[docs/AGENTS.md](docs/AGENTS.md)** for the diagram, what each agent reads and writes, and the safety rules.

## Quick start
```
python -m venv .venv && .venv\Scripts\pip install -r requirements.txt
copy .env.example .env                                 # API keys and the discovery account alias
python main.py --mode gmail-login                      # once
python main.py --mode linkedin-login                   # once, with the discovery account
python main.py --mode agents --no-send --no-email      # trial: sends nothing
python main.py --mode agents                           # real run
powershell -File scripts\register_daily_task.ps1       # run the team every day at 09:30
```
Private files you add yourself (kept out of git): `data/master_resume.json`, `data/portfolio_context.md`,
`data/master_resume_template.tex`, `data/email_template.yaml` (see `data/email_template.example.yaml`),
`data/application_answers.yaml`.

`--mode daily` runs the same steps as one program instead of a team; both give the same results.

---

## Full reference

Design: see `docs/ARCHITECTURE.md`.

## Status
- [x] Phase 1: LinkedIn discovery (discovery account), email extraction, tracker (SQLite + Excel)
- [x] Phase 2: LLM layer (Qwen / Llama / Claude Pro / Gemini), post parser, fit scorer
- [x] Phase 3: Resume + cover letter tailoring, PDF rendering, email drafts (`--mode tailor-preview`)
- [x] Phase 4: Gmail sending of approved drafts (`--mode send-approved`), reply and bounce checks (`--mode check-replies`), follow-ups you approve (`--mode followup`)
- [x] Phase 5: Daily run (`--mode daily`), summary email to you, Windows scheduled task (`scripts\register_daily_task.ps1`)

## Folder layout
| Folder | What is in it |
|---|---|
| `main.py`, `config.yaml`, `.env` | how the agent is started and set up |
| `core/`, `pipeline/`, `sources/` | the agent's code |
| `tests/` | automated checks (`python -m pytest -q`) |
| `data/` | master resume, LaTeX template, approved examples |
| `outputs/` | discovered posts, scored jobs, current drafts, resumes and cover letter PDFs, logs |
| `tracker/` | applications database and Excel trackers |
| `sessions/` | LinkedIn browser profile and Gmail sign-in (private, never share) |
| `portfolio/` | the personal portfolio web page (`index.html`), not used by the agent |
| `archive/` | old copies kept for reference: earlier resume sources, the 15 Dec drafts and PDFs, the first setup bundle |
| `LinkedIn Sign-In.bat` | opens Chrome to sign in to the discovery LinkedIn account |

## First-time setup (Windows, PowerShell)
```powershell
cd "D:\Auto Applier"
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
playwright install chromium
copy .env.example .env                                   # fill in the discovery account + your email
copy data\master_resume.example.json data\master_resume.json   # fill in your details
```

## Run the tests
```powershell
python -m pytest -q
```

## Try Phase 1
```powershell
python main.py --mode discover-only
```
A Chromium window opens with the discovery account's own profile (`sessions\apple_profile`).
If LinkedIn asks for a security check, the run stops and tells you; log in to that account
by hand in the same window once, then run again.
Results: `outputs\discovered\<date>.json` and `tracker\applications.xlsx`.

## Try Phase 2
```powershell
ollama pull qwen3:4b-instruct-2507-q4_K_M        # on the RTX 5050 laptop
python -m core.hardware                          # shows which local model this computer uses
python main.py --mode score-only --input outputs\discovered\<file>.json   # parse + score saved posts
python main.py --mode score-only                 # discover on LinkedIn, then parse + score
python main.py --mode compare --input outputs\discovered\<file>.json      # Qwen vs Llama scores -> outputs\compare\*.csv
```
Jobs scoring above the threshold go to `outputs\scored\<date>.json`; the rest are logged in the
`Skipped_Posts` sheet with the score breakdown and reason.

## Phase 4: replies and follow-ups
```powershell
python main.py --mode check-replies   # read-only: marks Replied / Failed (bounced), writes follow-up drafts that are due, sends nothing
python main.py --mode followup        # same, then sends ONLY the follow-ups marked Approve_Follow_Up = Y
```
Follow-ups use your approved template (data/email_template.yaml) and go as a reply in the same Gmail thread, only if nobody answered: the first `followup.window_days` (7) days after sending, a final short note `followup.second_followup_days` (7) days later, then it stops. Drafts are saved as `outputs\drafts\<name>_FOLLOWUP1.md` / `_FOLLOWUP2.md`.
## Phase 5: the daily run
```powershell
python main.py --mode daily                         # full run
python main.py --mode daily --no-send --no-email    # trial: sends nothing, prints the summary
```
In order: check replies and send follow-ups that are due; send anything you marked Y; find and score new LinkedIn
posts (posts that say apply on the company site go to `tracker\apply_on_company_site.xlsx`); draft the best
`daily.max_new_drafts` (5); send each new draft that passes every check; email you a summary (also saved in
`outputs\summaries\<date>.md`). A failed step is listed in the summary and the run carries on.

`run.mode` in config.yaml: `live` (default) sends automatically and holds back only drafts that fail a check
(resume not 1 page, PDF missing, a number not in your resume, the subject the post asked for not used, location not
one of your cities or remote); `approve` sends only what you mark Y; `dry_run` sends nothing.

Run it every day automatically (Windows Task Scheduler, while you are signed in; a missed run starts as soon as possible):
```powershell
powershell -ExecutionPolicy Bypass -File scripts\register_daily_task.ps1 -At 09:30
powershell -ExecutionPolicy Bypass -File scripts\register_daily_task.ps1 -Remove    # stop it
```
## Job sites (Naukri, Indeed, Foundit, Instahyre, Wellfound, LinkedIn job alerts)
The job sites are never browsed by a bot. Set up job alerts on each site sent to your Gmail; the agent reads those
emails (read-only), scores every job like a LinkedIn post and keeps only `site_jobs.min_match_score` (80%) and up.
For the best `site_jobs.max_prepared_per_run` (5) a run it builds a tailored resume and cover letter and writes
ready answers. They go in `tracker\apply_on_company_site.xlsx`, one sheet per site: open the Apply Link, upload the
resume and cover letter (click their names), paste the answers, submit, and put Y in Applied?. LinkedIn posts that say
"apply on our site" go through the same scoring (LinkedIn sheet). Fill in `application_answers` in config.yaml once.
``powershell
python main.py --mode site-jobs     # this step on its own; it also runs inside --mode daily
``
## Multi-agent version (`--mode agents`)

The same daily run, split into a team of agents that hand work to each other. The scheduled 9:30 task still runs `--mode daily`; both versions do the same work with the same safety rules.

| # | Agent | Job | Hands to |
|---|-------|-----|----------|
| 1 | Inbox | Reads Gmail for replies and bounces; sends due follow-ups in the same thread | Reporter |
| 2 | Mailer | Sends applications marked Approve = Y | Reporter |
| 3 | Scout | Finds new LinkedIn hiring posts on the discovery account | Reader, Company-Site |
| 4 | Reader | AI reads each post: role, company, skills, years, email | Scorer |
| 5 | Scorer | Skills by code, fit and level by AI; ranks the jobs | Writer |
| 6 | Writer | Tailors the one-page resume, writes the cover letter, builds the email from the approved template | Reviewer |
| 7 | Reviewer | Checks every draft (1 page, PDFs, no invented numbers, subject, city); passes or holds it | Mailer |
| 8 | Mailer | Sends what the Reviewer passed (live mode only) | Reporter |
| 9 | Company-Site | Job-alert emails and apply-on-site posts, scored; 80%+ prepared in the workbook | Reporter |
| 10 | Reporter | Writes the summary, saves it, emails it to you only | |

The agents share one blackboard (`agents/base.py`); the coordinator (`agents/coordinator.py`) runs them in order, and if one fails the rest still run and the failure goes in the summary. Only the Mailer and Inbox agents can send.

```
python main.py --mode agents --no-send --no-email   # trial: sends nothing
python main.py --mode agents                        # real run
```

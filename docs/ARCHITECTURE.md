# Automated Job Application Agent — Architecture (Deliverable 1)

Project folder: `C:\AI\automatic applier` (the path has a space, so quote it everywhere).

## 1. What runs, in order

| Stage | Module | Uses | Side effects |
|---|---|---|---|
| 1 Discover | `pipeline/discover.py` → `sources/linkedin_source.py` | Playwright, **Discovery identity only** | none (reads LinkedIn) |
| 2 Extract + dedupe + parse | `pipeline/parse.py` | regex, tracker DB, LLM `parse_post` | none |
| 3 Score (> threshold gate) | `pipeline/score.py` | resume content, LLM `score_fit` | logs skips |
| 4 Tailor + render | `pipeline/tailor.py` → `core/resume_builder.py` | Candidate identity, LLM, Jinja2, Playwright PDF | writes PDFs |
| 5 Send | `pipeline/send.py` → `core/mailer.py` | Gmail API | sends email (live mode only) |
| 6 Record | `pipeline/record.py` → `core/tracker.py` | SQLite + `.xlsx` export | writes tracker |
| 7 Follow-up | `pipeline/followup.py` | Gmail threads, LLM `follow_up` | sends in-thread follow-up |
| 8 Summary | `pipeline/summary.py` | Gmail API | one email to you |

`main.py --mode daily | followup | discover-only | compare`

**Run modes** (`run.mode` in `config.yaml`):
- `dry_run` (default): everything runs, PDFs and drafts are written, nothing is sent to recruiters.
- `approve`: rows are saved as `Pending`; only rows you mark `Approve = Y` in the tracker are sent on the next run.
- `live`: sends automatically within the daily limit.

## 2. Folder tree

```
automatic applier/
├── config.yaml              # all settings (no secrets)
├── .env                     # secrets, never committed (copy from .env.example)
├── .env.example
├── .gitignore
├── requirements.txt
├── README.md
├── main.py                  # CLI entry point
├── docs/ARCHITECTURE.md     # this file
├── data/
│   ├── master_resume.json   # your facts: the ONLY source for resumes/emails
│   └── portfolio_context.md
├── templates/
│   ├── resume_template.html
│   ├── cover_letter_template.html
│   └── summary_email.html
├── tracker/
│   ├── applications.db      # SQLite: the real store
│   ├── applications.xlsx    # rebuilt from the DB at the end of each run (for you to read)
│   └── budget_state.json
├── outputs/{resumes,cover_letters,drafts}/
├── sessions/                # gitignored
│   ├── apple_profile/       # Playwright profile for the Discovery account
│   ├── claude_workdir/      # empty folder Claude Code runs in
│   └── gmail_token/         # credentials.json + token.json
├── core/
│   ├── config.py            # loads config.yaml + .env, startup checks
│   ├── identity.py          # DiscoveryIdentity, CandidateIdentity, leak guard
│   ├── hardware.py          # GPU detection → picks local model
│   ├── models.py            # Pydantic schemas
│   ├── llm_client.py        # routing, validation, fallback, budget
│   ├── llm_providers.py     # OllamaProvider, ClaudeCodeProvider, GeminiProvider
│   ├── tracker.py           # SQLite + xlsx export
│   ├── resume_builder.py    # Jinja2 → HTML → PDF (Playwright)
│   ├── mailer.py            # Gmail send / read threads
│   └── utils.py
├── sources/
│   ├── base.py              # BaseJobSource, RawPost
│   └── linkedin_source.py
├── pipeline/
│   ├── discover.py  parse.py  score.py  tailor.py
│   ├── send.py  record.py  followup.py  summary.py
└── tests/
    ├── test_identity_firewall.py
    ├── test_email_extraction.py
    └── test_llm_routing.py
```

## 3. Identity firewall (Discovery account vs. Candidate)

Two frozen dataclasses in `core/identity.py`:

- `DiscoveryIdentity`: alias, email, password/cookie, profile dir. Built from `.env` (`LINKEDIN_SCRAPER_*`).
- `CandidateIdentity`: `first_name`, `middle_name`, `last_name`, `full_name` (built from the three), email, LinkedIn URL, portfolio URL. Built from `data/master_resume.json` → `contact`. **No name is hardcoded anywhere.** If the name fields are empty, `config.py` asks for them on first run and saves them.

`CandidateIdentity` holds **contact details only**. Resume content (skills, projects, bullets) is a separate `ResumeContent` object, which `score.py` may use.

How it is enforced:

1. **Import rule, checked by a test.** `tests/test_identity_firewall.py` parses every `.py` file with Python's `ast` module and fails if:
   - anything other than `sources/linkedin_source.py` (and `core/config.py`, which builds it) imports `DiscoveryIdentity`;
   - anything outside `core/resume_builder.py`, `core/mailer.py`, `pipeline/tailor.py`, `pipeline/send.py`, `pipeline/followup.py`, `pipeline/summary.py` (and `core/config.py`) imports `CandidateIdentity`.
2. **Leak guard on every outbound string.** `assert_no_discovery_leak(text)` raises `IdentityLeakError` if the alias, email or profile URL of the Discovery account appears (case-insensitive). It is called inside: `llm_client.complete()` (every prompt), `resume_builder.render()` (HTML before PDF), `mailer.send()` (subject, body, attachment names), `tracker.write_row()` and the log formatter.
3. **Startup checks in `core/config.py`.** Refuses to start if the Discovery email equals the candidate email, if the two LinkedIn URLs are equal, if the Discovery profile folder equals any other session folder, or if `ANTHROPIC_API_KEY` is set while `llm.claude_code.allow_api_billing` is false.
4. **Separate browser profile.** Only `sessions/apple_profile/` is ever opened by Playwright for discovery. Your own LinkedIn is never logged in on this machine's automation profile.

Note: the code firewall keeps the Discovery account out of your emails and resumes. It cannot stop LinkedIn from linking the two accounts by device or IP. That risk was accepted when choosing the scraping option.

## 4. LinkedIn discovery guardrails

- Reuse the saved session in `sessions/apple_profile/`; log in with the password only if the session is gone.
- At most `search.max_posts_per_run` posts (default 50) and 4–10 s pauses between actions.
- Use Playwright's own browser defaults (no custom user-agent string, which goes stale and stands out).
- On a login wall, CAPTCHA or security checkpoint: stop discovery for this run, keep going with follow-ups, and put an alert in the summary email. Never try to solve or bypass it. After 2 checkpoints in 7 days, discovery pauses itself until you re-enable it.

## 5. LLM layer

**Rule:** a model only returns JSON. Python validates it with Pydantic and does every side effect.

Providers (any task can use any of them, set in `config.yaml`):

| Name | How it runs | Default use |
|---|---|---|
| `local` | Ollama; model picked by `core/hardware.py` | parse_post, score_fit (first pass), summary |
| `claude_code` | `claude -p` on your Claude Pro plan | tailor_resume, cover_letter, cold_email, follow_up, score_fit escalation |
| `gemini` | Google GenAI SDK, JSON schema mode | backup for everything |

**Local model choice (`llm.local_model: auto`):**
- `nvidia-smi` reports an RTX 5050 → **Qwen** `qwen3:4b-instruct-2507-q4_K_M`.
- Any other computer → **Llama**: `llama3.1:8b` if the GPU has ≥ 10 GB free memory, otherwise `llama3.2:3b` (also used when there is no NVIDIA GPU).
- Set `local_model: qwen` or `llama` to force one. The summary email names the model used.

**Claude Code call** (from `sessions/claude_workdir/`, an empty folder):

```
claude -p --output-format json --json-schema <schema>
  --tools "" --disallowedTools "*" --strict-mcp-config
  --max-turns 1 --no-session-persistence
  --system-prompt "<task system prompt>"
```

`ANTHROPIC_API_KEY` stays empty so calls use your Pro plan. Pro has **no** monthly Agent SDK credit: `claude -p` uses the same usage limits as your chats. When Claude reports a usage limit, the provider raises `ProviderLimitReached` and the router moves to the next provider.

**Routing and fallback:** each task has an ordered list, e.g. `tailor_resume: [claude_code, gemini, local]`. The first provider that returns valid JSON wins. `score_fit` from the local model is accepted when it is clearly low or high; a score inside `ambiguous_band` goes to the next provider.

**Budget** (`tracker/budget_state.json`, survives crashes): `daily_claude_calls: 25`, `max_cloud_calls_per_application: 4`, `daily_gemini_tokens: 200000`. When everything is used up, the job is saved as `needs_review` instead of failing.

**Scoring:** the skills part (50%) is computed in Python from skill overlap with a synonym list; the model only scores project fit (30%) and seniority (20%). Posts asking for clearly more experience than `matching.max_years_required` are skipped before scoring.

## 6. Tracker

SQLite (`tracker/applications.db`) is the real store, so an open Excel window can never break a run. At the end of each run `tracker.export_xlsx()` rebuilds `applications.xlsx` with two sheets, `Applications` and `Skipped_Posts`, using the columns from the spec plus `Approve` and `Local_Model`. In `approve` mode, the run reads your `Approve = Y` marks back from the xlsx before sending.

Duplicate rules: skip a post if its URL is known, if (recruiter email + role) is known, if that recruiter was emailed in the last 30 days, or if the company already got an application this week.

## 7. Gmail

- OAuth Desktop client, scopes `gmail.send` + `gmail.readonly` only.
- **Set the OAuth app to "In production"** (no verification needed for one personal user; you click past an "unverified app" warning once). In "Testing", the token expires every 7 days and unattended runs stop.
- Follow-ups are sent with `threadId` plus `In-Reply-To` and `References` headers, so they land in the same thread.

## 8. Windows setup

All commands in PowerShell.

**Python**
```powershell
cd "C:\AI\automatic applier"
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env      # then fill it in
```

**Playwright** (used for both discovery and PDF rendering; no WeasyPrint)
```powershell
playwright install chromium
```

**Ollama**
1. Install Ollama for Windows from ollama.com.
2. On the RTX 5050 laptop: `ollama pull qwen3:4b-instruct-2507-q4_K_M`
   On other computers: `ollama pull llama3.2:3b` (and `llama3.1:8b` if the GPU has ≥ 10 GB).
3. Check: open `http://localhost:11434` — it should say "Ollama is running".

**Claude Code (Pro plan)**
1. `winget install Anthropic.ClaudeCode`
2. Run `claude` once and sign in with your Pro account.
3. Test:
   ```powershell
   cd "C:\AI\automatic applier\sessions\claude_workdir"
   claude -p "Return only JSON: {\"status\": \"ok\"}" --output-format json --tools "" --disallowedTools "*" --max-turns 1
   ```
4. Leave `ANTHROPIC_API_KEY` empty.

**Gemini (optional backup)**: create a key at Google AI Studio and put it in `GEMINI_API_KEY`. The free tier may use prompts (which include your resume) to improve Google's products, so a paid key is safer.

**Gmail OAuth**
1. Google Cloud Console → new project → enable Gmail API.
2. OAuth consent screen → External → add your Gmail as a test user → then **Publish app** (In production).
3. Credentials → OAuth client ID → Desktop app → download to `sessions\gmail_token\credentials.json`.
4. The first `python main.py --mode followup` opens the browser for consent and writes `token.json`.

**Scheduler (Windows Task Scheduler)**
- `scripts\register_daily_task.ps1 -At 09:30` registers `main.py --mode daily` (start when available after a missed run, wake to run, one instance at a time). `-Remove` deletes it.
- `main.py` holds a lock file so two runs never overlap.

## 9. Checks before Phase 1

| Check | Passes when |
|---|---|
| Local JSON | `ollama.chat(model=…, format=Schema.model_json_schema())` validates with Pydantic |
| Hardware pick | `python -m core.hardware` prints Qwen on the 5050 laptop |
| Claude headless | the test command above returns JSON with a `result` field |
| Claude has no tools | asking it to read `config.yaml` fails / it says it cannot |
| Gemini (optional) | one call with `response_schema` validates |
| Budget file | two calls → counters go up and survive a restart |
| Identity firewall | `pytest tests/test_identity_firewall.py` passes |

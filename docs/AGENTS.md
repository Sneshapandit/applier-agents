# The agent team

Every daily run is a team of single-purpose agents working on one shared **blackboard** (`agents/base.py`).
Each agent reads what the one before it left, does its one job, and hands its result on. The **Coordinator**
(`agents/coordinator.py`) runs them in order; if one fails, the failure goes in the summary and the rest still run.

```mermaid
flowchart LR
    C([Coordinator]) --> I
    I[1 Inbox<br/>replies, bounces,<br/>follow-ups] --> M1[2 Mailer<br/>sends approved Y]
    M1 --> S[3 Scout<br/>LinkedIn posts]
    S -->|posts with an email| R[4 Reader<br/>AI: role, skills, email]
    S -->|apply-on-site posts| CS
    R --> SC[5 Scorer<br/>skills by code,<br/>fit by AI, ranking]
    SC -->|best first| W[6 Writer<br/>resume, cover letter,<br/>templated email]
    W --> RV{7 Reviewer<br/>hard checks}
    RV -->|passed| M2[8 Mailer<br/>sends in live mode]
    RV -->|held| H[(Held back,<br/>in the summary)]
    M2 --> CS[9 Company-Site<br/>Naukri, Indeed, ...<br/>80%+ to the workbook]
    CS --> RP[10 Reporter<br/>summary email to you]
```

| Agent | Reads from the blackboard | Writes to it | Uses AI? | Can send? |
|---|---|---|---|---|
| Inbox | tracker (sent applications) | replies, follow-ups | no | follow-ups only |
| Mailer | tracker rows with Approve = Y | Sent | no | yes |
| Scout | LinkedIn feed (discovery account) | `posts`, `portal_posts` | no | no |
| Reader | `posts` | `parsed` | yes | no |
| Scorer | `parsed`, resume | `ranked`, scored file | yes (fit, level) | no |
| Writer | `ranked` | `drafts` (PDFs, email, cover letter) | yes (resume, letter) | no |
| Reviewer | `drafts` | tracker rows, Approve = Y or held | no | no |
| Company-Site | `portal_posts`, job-alert emails | workbook rows | yes | no |
| Reporter | everything in the report | summary file + email to you | no | only to your own address |

## Safety rules (same as the single-program run)
- Only the Mailer and Inbox agents can email a recruiter, and only rows with Approve = Y.
- In `run.mode: live` the Reviewer sets Y only on drafts that pass every check: one-page resume, both PDFs built,
  no numbers that are not in the resume, the subject the post asked for, and an allowed city.
- `--no-send` turns sending off for the whole team; `run.mode: dry_run` does the same permanently.
- The discovery account's name never appears in anything the team writes (`core/identity.py`).

## Adding an agent
Subclass `agents.base.Agent`, set `name` and `role`, implement `run(bb) -> str`, and add the class to
`PIPELINE` in `agents/team.py`. Use `bb.handoff(sender, receiver, what)` so the hand-off shows in the summary.

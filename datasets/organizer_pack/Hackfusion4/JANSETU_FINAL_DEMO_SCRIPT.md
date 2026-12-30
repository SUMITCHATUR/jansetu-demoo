# JanSetu AI — Final Demo Script (3–5 minutes)

A speakable script for the live prototype demonstration. It uses only the
existing synthetic demo scenarios described in `FINAL_DEMO_GUIDE.md`. It makes
no claim of physical grievance resolution or real SMS/email delivery, and it
does not enable live auto-resolution.

## Before you present

- Backend reachable at `http://127.0.0.1:8000/health`; Citizen Portal at
  `http://localhost:5173/`; Command Center at `http://localhost:5173/admin`.
- A provisioned staff account for the dashboard portion. There are no default
  credentials.
- Pick one language for the demo (English is safest for a mixed audience; the
  portal also supports Hindi and Marathi).
- Have one synthetic Grievance ID ready from a prior demo run for the tracking
  and duplicate segments, so you are not dependent on live registration.

## Navigation map

| Segment | Where |
|---|---|
| Citizen intake | `localhost:5173/` → AI chat panel (primary flow) |
| Manual alternative | "Use Manual Form Instead" button under the chat |
| Tracking | Citizen Portal → track panel, enter Grievance ID |
| Staff dashboard | `localhost:5173/admin` → sign in → role-scoped sections |
| Human Review | Command Center → Human Review queue |
| SLA | Command Center → SLA Monitoring |
| Audit | Command Center → Audit logs |
| Duplicates | Command Center → Duplicate Detection → enter Grievance ID → run check |
| Observability | Command Center → AI Observability → Synthetic Demo Workflow |

## Script

### 0:00–0:30 — The problem (slides 1–2)

> "When a citizen has a civic problem — no water, a broken streetlight, a
> garbage pile — filing a complaint is often harder than the problem itself.
> There's no clear status, no clear owner, and no accountability. JanSetu AI
> is our answer: an AI-assisted intake that is fully governed by human review,
> deterministic policy checks, and a complete audit trail."

**Show:** presentation slide 2 (Problem).

### 0:30–1:00 — The citizen journey (slides 3–4)

> "The citizen never talks to a black box. They describe their problem in
> English, Hindi, or Marathi — by typing or voice. The AI asks clarifying
> questions, drafts a structured summary, and the citizen reviews it. Nothing
> is registered until the citizen explicitly confirms. They then get a
> Grievance ID and a one-time tracking credential."

**Show:** slides 3–4 while explaining; no app interaction yet.

### 1:00–2:00 — Live citizen intake (slide 10, demo part 1)

> "Let me show you. I'll describe a problem in the AI chat — the primary flow
> here; the manual form exists only as an optional alternative."

1. Open `localhost:5173/`, select English.
2. Type: **"Water supply has been off for two days in Ward 4."**
3. If asked, answer one clarification (confirm location/problem detail).
4. Point at the structured summary: problem, location, duration, tentative category.
5. Click **Confirm & Register**.
6. Show the Grievance ID and the one-time tracking credential card. Copy it.

**Say:** "Registration happens only after explicit confirmation — the system
never files on the citizen's behalf silently. The tracking credential is shown
once; the citizen keeps it."

### 2:00–2:30 — Tracking (slide 4, demo part 2)

1. Scroll to the track panel; paste the Grievance ID (or use the pre-seeded one).
2. Show status and timeline.

**Say:** "The citizen can follow every status transition. If the grievance is
resolved and the citizen disagrees, they can request reopening — the original
deadline is preserved."

### 2:30–3:30 — Staff side (slides 6–9, demo part 3)

1. Open `localhost:5173/admin`, sign in as the provisioned staff account.
2. **Human Review queue:** select the grievance; show the policy outcome.
   With organizer master data pending, the expected state is human review —
   no invented department or SLA.
3. **SLA Monitoring:** open it; explain that deadlines exist only for
   approved policy decisions, and notifications are `DEV_MOCK_ADAPTER` events —
   simulated, not real SMS/email.
4. **Audit logs:** show entries recording the workflow decisions and actions.
5. **Duplicate Detection:** enter a Grievance ID, run a check, show the
   candidate scores and the confirm/dismiss action. Emphasize: a match is a
   suggestion, never an automatic merge.
6. **AI Observability:** show status; optionally run **Synthetic Demo
   Workflow**, labelled as a synthetic trace — not a real grievance trace.

### 3:30–4:00 — Close (slide 10)

> "Every AI output here is advisory. Every registration is citizen-confirmed.
> Every staff action is audited. And where official data isn't available, the
> system says so honestly instead of inventing it. JanSetu AI — your voice,
> our responsibility."

## What to demonstrate vs. explain

**Demonstrate live:** multilingual AI intake, clarification, summary review,
explicit confirmation, Grievance ID + tracking credential, tracking status,
staff review queue, SLA states, audit trail, duplicate check.

**Explain only (do not perform):** real SMS/email delivery (mock adapter),
physical resolution, live auto-resolution (disabled pending policy-owner
approval), official Category Master data (pending organizer delivery).

## Fallbacks

- If Gemini intake fails: switch to the manual form and explain that the AI
  path is unchanged by the manual alternative; continue with tracking and
  dashboard segments.
- If the demo database is not write-cleared: keep everything read-only —
  show tracking, dashboards, SLA, audit, and duplicate review with existing
  synthetic records.
- If Langfuse is unavailable: the workflow continues by design; show the
  `OBSERVABILITY_UNAVAILABLE` status as evidence of graceful degradation.

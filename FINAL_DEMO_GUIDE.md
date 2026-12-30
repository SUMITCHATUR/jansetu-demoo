# JanSetu AI — Phase 19 Final Demo Guide

## Safety and demo prerequisites

- Use only a disposable demo database for interactive submissions. A later read-only readiness check did not verify a loopback database host or the current schema; do not treat the historical database audit as current write-demo clearance.
- Do not reset, truncate, or recreate an existing database. Before any interactive write demo, require a read-only preflight confirming the exact demo database identity and loopback host.
- Do not screen-share complaint details, citizen identifiers, or backend environment files.
- Official Grievance Category Master, Mock Grievance History, and Department Directory data are pending. Never substitute test fixtures and label them as organizer data.
- Notifications use development/mock adapters. The system records workflow actions; it does not physically resolve a complaint or deliver real SMS/email.
- A remote synthetic Langfuse trace was verified previously. This does not prove a real grievance/RAG trace or current service readiness; do not share public trace links.
- Live auto-resolution remains blocked pending explicit policy-owner approval. Do not bypass the approval gate.

## Start the application

Do not use the former `--reload` launcher as a write-demo startup command. Backend startup mode and lifespan affect configuration loading, migrations, and schedulers. The previously controlled lifespan-off process was suitable for read-only health/schema checks only; it did not establish that all live workflow dependencies were initialized safely.

The documented demo startup selects the isolated demo environment with `JANSETU_DEMO_MODE=true` (see `documentation/DEMO_DATABASE_SETUP.md`). Startup itself runs the migration runner, so complete the read-only preflight below before launching. Provision staff accounts only through `backend/bootstrap_admin.py` (first admin) or `backend/staff_provisioning.py` with demo mode set; there are no default credentials.

```powershell
# Terminal 1 — backend (demo mode; runs migrations at startup)
Set-Location backend
$env:JANSETU_DEMO_MODE = "true"
..\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000
```

Before starting a backend for interactive writes, verify its effective configuration with a read-only preflight against `jansetu_demo` (database identity, loopback host, applied migration ledger). Do not run migration or seed commands as part of demo startup.

**Verify any backend already listening on `127.0.0.1:8000` before demoing.** A process started with `--lifespan off`, or without `JANSETU_DEMO_MODE=true`, loads `backend/.env` and binds the development database (`dragon_breath`) and `backend/chroma_data` — it is read-only-check infrastructure, not a write-demo backend. Check the process command line; if it is not the demo-mode Uvicorn started below, stop it first:

```powershell
Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
  Where-Object { $_.CommandLine -match 'uvicorn' } |
  Select-Object ProcessId, CommandLine
```

A verified demo-ready state (confirmed by read-only inspection): `jansetu_demo` on `localhost:5432` with migration ledger 001–017 applied, all required columns present (`tracking_credential_hash`, `district_id`), active staff accounts `admin_demo` (ADMIN), `officer_demo` (DEPARTMENT_OFFICER, department D001), and `collector_demo` (COLLECTOR, district `DEMO-DISTRICT-NANDED`); demo Chroma collection `historical_grievances_synthetic` with 800 embeddings; 11 existing grievances (8 Under Review, 3 Assigned) supporting the review/duplicate/SLA segments without new writes.

Start the frontend separately when the backend preflight is clear:

```powershell
Set-Location frontend
npm run dev
```

Open:

- Citizen Portal: `http://localhost:5173/`
- Officer Dashboard: `http://localhost:5173/admin`
- API health: `http://127.0.0.1:8000/health`

Staff dashboard access uses the login flow and role-authorized bearer session. Do not use `ADMIN_API_KEY` or the legacy shared-key header as a login mechanism. Use only a provisioned staff account; there are no default credentials. The provisioned demo accounts are `admin_demo`, `officer_demo`, and `collector_demo` — passwords were set at provisioning time and are not stored in the repository.

## 3–5 minute walkthrough

A speakable script with exact navigation steps is in `JANSETU_FINAL_DEMO_SCRIPT.md`. The walkthrough below is the operator checklist it follows.

### 0:00–0:35 — Establish readiness

1. Open the Officer Dashboard and show the Category Master indicator.
2. Show that missing official data is reported as unavailable; do not import test fixtures as official policy.
3. Keep the walkthrough read-only unless the database identity, loopback host, and required schema have passed the current preflight.

**Expected:** With the current pending organizer datasets, policy status is `MASTER_DATA_UNAVAILABLE`; no department or SLA is invented.

### 0:35–1:30 — Citizen intake and confirmation

1. Open the Citizen Portal and choose English, Hindi, or Marathi.
2. In the AI intake panel — the primary submission flow — describe a routine issue and state its ward/area. Example: “Water supply has been off for two days in Ward 4.” A manual form is available only as an optional alternative via **Use Manual Form Instead**; it skips AI clarification and is not part of the primary demo path.
3. If the assistant asks for clarification, provide the missing location or problem detail.
4. Review the proposed summary and tentative category. Click **Confirm & Register** only after confirming the content.
5. Record the displayed Grievance ID.

**Expected:** Intake alone does not register a grievance. Confirmation creates a unique Grievance ID. Without official Category Master data it remains `Under Review`, rather than being auto-assigned.

### 1:30–2:00 — Track the complaint

1. Enter the new Grievance ID in the Citizen Portal tracking panel.
2. Show the current status and timeline.
3. Do not represent `Assigned`, `In Progress`, or an AI action as proof that physical work was completed.

**Expected:** The citizen’s grievance remains independently trackable. Status changes are recorded in history and audit logs.

### 2:00–2:50 — Officer review and routing

1. Open the Human Review Queue in the Officer Dashboard.
2. Select the complaint and review the policy outcome.
3. For an organizer-provided Category Master, demonstrate a routine case only when category, department, jurisdiction, and positive SLA data are validated.
4. If the Department Directory is also verified, show assignment to a matching active officer; otherwise show pending officer assignment/review.

**Expected:** Sensitive or unverifiable cases remain in human review. They are not automatically rejected or closed. Assignment is data-driven only when the official masters validate it.

### 2:50–3:35 — Duplicate review

1. Use two known, consenting synthetic complaints only in the separate disposable demo database.
2. Open **09 Duplicate Detection**, sign in as an authorized administrator or officer, enter the first Grievance ID, and run a check.
3. Review text, location, time, and combined heuristic scores. If a candidate is present, confirm or dismiss it with a documented reason.
4. Show both original IDs in the relationship/group view.

**Expected:** A possible match is a suggestion, not a confirmed duplicate. Officer confirmation creates a separate incident relationship; it never merges, deletes, rejects, or closes either complaint. Do not create synthetic complaints in the preserved development database.

### 3:35–4:15 — SLA and audit trail

1. Open **05 SLA Monitoring** using an authorized staff session.
2. Evaluate only grievances with a persisted, approved policy deadline.
3. Show an `ON_TRACK`, `AT_RISK`, `BREACHED`, or `RESOLVED` result when verified data supports it.
4. Point out that notifications are `DEV_MOCK_ADAPTER` events. If demonstrating reopening, reopen only a resolved test grievance in the disposable database and compare its deadline before and after.

**Expected:** Reopening preserves the original deadline. Alerts/escalations are auditable and idempotent. No real notification or physical resolution is claimed.

### 4:15–5:00 — AI observability

1. Open **08 AI Observability** using an administrator session.
2. Show the current status without inferring readiness from a previous trace.
3. Run **Synthetic Demo Workflow** only when a synthetic remote trace is appropriate for the demo; it uses a synthetic model fixture and disposable in-memory database.

**Expected:** A synthetic trace demonstrates observability export only. It is not evidence of a real Gemini, Case Memory retrieval, registration, or correlated grievance workflow trace. Do not create or share public trace links.

## Critical scenario expectations

| Scenario | Expected result |
|---|---|
| Routine complaint, official data available | Category, jurisdiction, department, and SLA validate before routing; officer assignment requires an active directory match. |
| Routine complaint, current missing master data | Registration succeeds; status goes to human review with no invented department or deadline. |
| Sensitive complaint | Human review required; no automatic rejection or closure; common identifiers, internal review evidence, and SLA details are withheld or masked on public responses. |
| Possible duplicate | Candidate stored separately; original Grievance IDs remain intact; human officer confirms or dismisses. |
| SLA and reopening | Deadline is calculated from verified policy data; evaluation creates auditable alerts/escalations; reopening retains the same `due_at`. |
| Langfuse absent/unavailable | Grievance workflow continues; status is `LANGFUSE_NOT_CONFIGURED` or `OBSERVABILITY_UNAVAILABLE`; no successful export is claimed. |

These scenarios are exercised by the backend tests with synthetic data in temporary SQLite databases; the tests do not populate the development PostgreSQL database.

## Available features and dependencies

**Available now**

- Multilingual AI intake, clarification, explicit citizen confirmation, registration, and tracking.
- Deterministic policy checks, human-review routing, action ledger, status history, and audit logs.
- Live-grievance duplicate comparison using the existing multilingual embedding model.
- SLA calculations, alert/escalation persistence, and reopening deadline preservation.
- Optional privacy-filtered Langfuse observations and an isolated synthetic observability workflow.
- Pattern-based masking of common phone, email, Aadhaar-like, and PAN identifiers in public grievance and Case Memory responses.

**Requires organizer data or external credentials**

- Validated routine routing and official SLA behavior require the official Category Master.
- Officer assignment and directory-based SLA notifications require the Department Directory.
- Demo Chroma Case Memory retrieval has been verified, but the corpus has not been established as the official organizer history dataset. Do not describe it as official data.
- A direct Gemini request succeeded previously; that does not establish current provider availability or a complete live intake workflow.
- A remote synthetic Langfuse trace was verified previously. Current connectivity is environment-dependent, and the synthetic trace does not prove real-workflow tracing.

## Verification commands

From the project root:

```powershell
.\.venv\Scripts\python.exe -m pytest backend\tests -q
Set-Location frontend
npm run lint
npm run build
```

Tests that use the FastAPI application override its database with temporary SQLite and disable the production PostgreSQL migration/scheduler lifespan.

## Remaining demo limitations

- Staff endpoints use bearer authentication and role checks. This prototype is not production-ready; use only provisioned demo accounts and keep it off the public internet.
- Pattern-based PII masking does not reliably identify names or all personal details. Restrict access to the demo environment and use synthetic, non-identifying data.
- The SLA scheduler is process-local; multi-replica production use needs a durable scheduler/lock.
- AI, RAG, duplicate, and action outputs support human operators. They do not prove or perform physical complaint resolution.
- Live auto-resolution must remain disabled until explicit policy-owner approval is provided.

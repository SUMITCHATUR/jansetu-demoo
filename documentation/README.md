# JanSetu AI — Citizen Grievance Redressal Platform

**Tagline:** *"Your Voice. Our Responsibility."*

JanSetu AI is a multilingual civic grievance redressal platform built for HackFusion 4, connecting citizens with government departments through a React Citizen Portal, the JanSetu Command Center (`/admin`), a FastAPI + PostgreSQL backend, and LangGraph-orchestrated Intake, Case Memory (RAG), Policy, and Action agents.

## Architecture Overview

- **`frontend/`**: React + Vite application
  - `/` — Multilingual Citizen Portal (English, Hindi, Marathi) with AI Intake Chat as the primary submission flow, an optional manual form, live tracking timeline, and citizen reopening.
  - `/admin` — Officer/Admin Dashboard with real-time overview metrics, searchable/filterable complaint table, strict status transition management, Human Review Queue, Audit Logs explorer, SLA Monitoring, Action & Notifications monitor, Case Memory (RAG) Explorer, AI Observability, and Duplicate Detection review.
- **`backend/`**: FastAPI + SQLAlchemy + PostgreSQL
  - Core & Citizen/Officer: `POST /grievances`, `GET /grievances`, `GET /grievances/{grievance_id}`, `GET /track/{grievance_id}`, `PATCH /officer/grievances/{grievance_id}/status`, `POST /grievances/{grievance_id}/reopen`, `GET /admin/audit-logs/{grievance_id}`
  - Phase 21 Photo Evidence: `GET /admin/grievances/{grievance_id}/evidence`, `GET /admin/grievances/{grievance_id}/evidence/{evidence_id}` (bearer authentication and role/department checks)
  - Phase 12 AI Intake: `POST /ai/intake`
  - Phase 13 Policy Agent: `GET /policy/master/status`, `POST /policy/evaluate`, `GET /policy/decisions/{grievance_id}`, `POST /admin/policy/master/validate`, `POST /admin/policy/master/import`, `GET /admin/grievances`
  - Phase 14 Action Agent: `GET /admin/grievances/{grievance_id}/actions`, `GET /admin/actions/overview`, `GET /admin/directory`, `POST /admin/directory/import`, `POST /admin/grievances/{grievance_id}/actions/retry`
  - Phase 15 Case Memory (RAG): `GET /case-memory/status`, `GET /case-memory/{grievance_id}`, `POST /case-memory/search`, `POST /admin/case-memory/validate`, `POST /admin/case-memory/import`, `POST /admin/case-memory/reindex`, `GET /admin/case-memory/overview`, `POST /admin/case-memory/search`
  - Phase 16 Duplicate Detection: `POST /officer/grievances/{grievance_id}/duplicates/check`, `GET /admin/duplicate-detection`, `GET /admin/incident-groups`, `GET /admin/incident-groups/{group_id}`, `GET /admin/duplicate-relationships/{grievance_id}`, `POST /officer/duplicate-candidates/{candidate_id}/confirm`, `POST /officer/duplicate-candidates/{candidate_id}/dismiss`
  - Phase 17 SLA Monitoring: `GET /admin/sla/overview`, `GET /admin/sla/alerts`, `GET /admin/sla/escalations`, `GET /admin/sla/grievances/{grievance_id}`, `POST /admin/sla/evaluate`, `POST /admin/sla/alerts/{alert_id}/acknowledge`
  - Phase 18 AI Observability: `GET /admin/observability/status`, `GET /admin/observability/traces`, `POST /admin/observability/demo`
- **`ai-agents/`**:
  - `intake_agent/` — LangGraph + Google GenAI (`google-genai`) multilingual Intake Agent.
  - `case_memory_agent/` — ChromaDB + `SentenceTransformer` (`paraphrase-multilingual-MiniLM-L12-v2`) + Gemini 3.5 Flash-Lite advisory Case Memory RAG agent.
  - `duplicate_detection_agent/` — Live-grievance multilingual semantic matching using the existing Case Memory Sentence Transformer; independent of the pending historical archive.
  - `policy_agent/` — Deterministic Category Master Policy Agent + LangGraph confirmed grievance workflow (`Citizen Confirmation -> Case Memory Agent -> Policy Agent -> Duplicate Detection -> Action Agent / Human Review`).
  - `action_agent/` — Controlled backend tool executor with idempotent PostgreSQL ledger and dev notification adapter.

## AI Intake Assessment

The existing `POST /ai/intake` Gemini extraction returns the complaint summary and a controlled sentiment label (`POSITIVE`, `NEUTRAL`, `NEGATIVE`, or `UNKNOWN`). It may also return a tentative-category confidence estimate from 0 to 1. This is an **uncalibrated AI estimate, not a calibrated probability**; it is not used for policy decisions, department routing, SLA, duplicate detection, or auto-resolution. Confidence is omitted when the category is missing, ambiguous, or unsupported by the active Category Master.

The server binds the assessment to the current intake draft revision and transfers it to `grievances.ai_intake_assessment` only when that exact draft is confirmed and the server-issued confirmation is consumed. Migration `017_ai_intake_assessment` additively adds nullable JSON fields to `grievances` and `intake_draft_confirmations`; legacy grievances remain null. Assessment data is returned only by authorized Admin and Department Officer grievance detail responses. Department Officer summaries are PII-masked; the Collector response remains minimized and does not expose assessment data.

## AI Model Selection & Governance

| Role | Model Identifier | Notes |
|---|---|---|
| **Originally Proposed Model (HackFusion 4 PPT)** | `gemini-3.8-flash` | Configurable anytime via `GEMINI_MODEL=gemini-3.8-flash` in `backend/.env`. During controlled benchmarking, `gemini-3.8-flash` exhibited upstream `504 DEADLINE_EXCEEDED` stalls (~18–25s). |
| **Currently Tested Operational Model (Prototype)** | `gemini-3.5-flash-lite` | Selected after controlled benchmarking (`0%` error rate across English, Hindi, and Marathi; ~`1.1–1.3s` TTFT and `1.5–2.9s` total latency in streaming JSON MIME mode + strict Pydantic validation). Also powers optional Case Memory RAG contextual summaries (~`1.74s` latency). |
| **Multilingual RAG Embedding Model (Phase 15)** | `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` | Configurable via `EMBEDDING_MODEL_NAME` in `backend/.env`. Supports English, Hindi, Marathi, and cross-script retrieval over ChromaDB cosine space (`~10s` cached warm-up, `~21–31ms` query latency, `RAG_SIMILARITY_THRESHOLD=0.35`). |

> **Security & Governance:** Keep regular/production `AUTH_TOKEN_SECRET`, `GEMINI_API_KEY`, Langfuse keys, and PostgreSQL credentials in the private `backend/.env`; use separate non-production values in ignored `backend/.env.demo` only for an explicitly selected isolated demo process. Never commit either file or place keys in frontend configuration. Langfuse tracing is optional and excludes raw complaint text, prompts, model output, citizen identity details, private officer contacts, and free-form exception content. Case Memory RAG is strictly advisory—sensitive historical records are excluded from unprivileged queries, PII is masked, and official Category Master policy routing remains under the Policy Agent. Duplicate scores are configurable heuristics, not probabilities. They compare live grievance text, exact normalized structured locations, submission-time proximity, and only mutually policy-validated categories. Different known locations are not paired by text alone. Potential matches are sent to Human Review; an administrator or a department officer authorized for both grievances and any affected group members can confirm or dismiss a relationship. A confirmed incident group links, but never merges, closes, rejects, or deletes individual grievances.

### Phase 16 Duplicate Detection

The existing confirmed-grievance graph runs Case Memory, then Policy Agent, then duplicate detection, and only then Action Agent. A policy decision requiring review remains in the existing Human Review path; sensitive cases skip duplicate scoring. A probable live match is recorded separately as a `DuplicateCandidate` and routed to `Under Review`, without changing the validated category/department or invoking assignment actions. Embedding/scoring failures are recorded as `DUPLICATE_CHECK_UNAVAILABLE` and do not prevent normal policy-approved handling.

Scoring starts with weights `0.55` semantic similarity, `0.25` location, `0.15` time proximity, and `0.05` validated category; weights are renormalized when location or validated categories are missing. Location comparison uses conservative Unicode/case/punctuation normalization and requires equality when both locations are supplied. The combined heuristic threshold defaults to `0.68`; the time window defaults to 14 days. Tune `DUPLICATE_TIME_WINDOW_DAYS`, `DUPLICATE_CANDIDATE_THRESHOLD`, `DUPLICATE_MAX_CANDIDATES`, and the four `DUPLICATE_*_WEIGHT` variables in `backend/.env`. Similarity score values are not calibrated probabilities.

Duplicate detection and incident-group administration require an administrator bearer token. Administrators can confirm or dismiss any candidate; department officers can confirm or dismiss only when both grievances—and any existing group members affected by the operation—pass the existing assigned-department, policy, sensitivity, and jurisdiction checks. Officers can read only authorized duplicate relationships. Confirmation and dismissal preserve each grievance's independent ID, tracking credential, status, and history. Official historical organizer datasets are not required: comparisons query current PostgreSQL grievance records directly. No synthetic fixtures are shipped as historical complaints.

### Phase 17 SLA Monitoring

The SLA monitor uses only deadlines persisted by an `APPROVED` Policy Agent decision with a positive validated `sla_days` value and `due_at`. It does not invent deadlines for unverified policies. Status is deterministic: `ON_TRACK`, `AT_RISK`, `BREACHED`, `RESOLVED`, or `SLA_UNAVAILABLE`; the default warning window is 24 hours. `SLA_DAY_CONVENTION` defaults to `calendar_days` and can be set to `business_days` (weekends excluded; no holiday calendar is implied). `AT_RISK_WINDOW_HOURS` and `SLA_CHECK_INTERVAL_MINUTES` configure warning lead time and the polling interval.

The monitor runs after a newly confirmed grievance completes the existing Case Memory -> Policy -> Action/Human Review workflow; it does not bypass policy or human review. A cancellable in-process scheduler checks persisted grievances periodically, while `POST /admin/sla/evaluate` supports a protected manual check. It waits one configured interval before its first background run. Because this scheduler is process-local, production deployments must run exactly one scheduler instance or disable `SLA_SCHEDULER_ENABLED` on API workers and use a durable distributed scheduler/lock before enabling scheduled evaluation across replicas.

Alerts and escalation decisions are persisted idempotently with status events and audit records. Directory notifications are recorded through the existing `DEV_MOCK_ADAPTER`; no email, SMS, or other real delivery is claimed. If no active directory contact matches both the department and jurisdiction, the item is queued for authorized admin review rather than inventing a recipient. Admin routes require administrator bearer authentication; collectors receive aggregate monitoring data, and officers can access only their authorized department's SLA details. Alert acknowledgement identity is derived from the authenticated administrator.

SLA deadlines and alert details are available only on protected admin endpoints. Public grievance/track responses omit SLA deadline fields for sensitive or identity-hidden cases. SLA monitoring works against live PostgreSQL grievances even while official historical organizer datasets are pending. Historical comparison is descriptive and appears unavailable until validated resolved history and matching active Category Master entries exist; synthetic test records are not presented as official history.

### Phase 18 AI Observability

Langfuse Python SDK 5.3.0 traces cover the confirmed grievance workflow, Gemini inference, LangGraph nodes, RAG, policy, duplicate checks, SLA, Action Agent tools, notifications, database operations, and scheduler runs. Traces are batched asynchronously; a local `FLUSH_ATTEMPTED` state is not remote verification. A remote synthetic trace was verified previously, but it does not demonstrate a real Gemini/RAG/grievance workflow trace or current service readiness. Use only protected Officer Dashboard links; no public trace sharing links are created. The synthetic demo runs a fixture through the workflow in a disposable in-memory database and labels the model stage as a synthetic fixture. Setup, trace fields, privacy rules, endpoints, and export limitations are documented in [AI_OBSERVABILITY.md](./AI_OBSERVABILITY.md).

### Phase 19 Final Integration & Demo Readiness

The final integration guide is [FINAL_DEMO_GUIDE.md](../FINAL_DEMO_GUIDE.md). It documents a 3–5 minute citizen/officer walkthrough, expected behavior when organizer datasets or Langfuse credentials are unavailable, and safe demo database practices. The hackathon presentation deck is [JANSETU_AI_HACKFUSION4_PRESENTATION_FINAL.pptx](../JANSETU_AI_HACKFUSION4_PRESENTATION_FINAL.pptx) (earlier draft: [JANSETU_AI_HACKFUSION4_PRESENTATION.pptx](../JANSETU_AI_HACKFUSION4_PRESENTATION.pptx)) and the speakable demo script is [JANSETU_FINAL_DEMO_SCRIPT.md](../JANSETU_FINAL_DEMO_SCRIPT.md).

The integration audit on 2026-12-06 confirmed PostgreSQL migration records 001–006, 15 existing grievances, 26 status-history rows, and 29 audit-log rows. No current status disagreed with its latest history event, and no grievance audit references were dangling. Four legacy grievances have no status-history entries; their history was not fabricated or backfilled.

A subsequent read-only readiness check confirmed the isolated demo environment end to end: `jansetu_demo` is reachable on `localhost:5432`, the migration ledger records versions 001–017, required columns (`grievances.tracking_credential_hash`, `district_id` on grievances and auth users) exist, active staff accounts `admin_demo`/`officer_demo`/`collector_demo` are provisioned, the demo Chroma collection `historical_grievances_synthetic` contains 800 embeddings, and 11 grievances (8 Under Review, 3 Assigned) plus 30 Category Master and 20 Department Directory rows are present. This confirms schema/data compatibility only; it is not clearance to run migrations or seed commands, and startup still requires `JANSETU_DEMO_MODE=true`. No test fixture is to be loaded into this database.

Public tracking returns status and timeline information only; complaint narratives, evidence, and internal policy details require authenticated access. Department officers are restricted to verified, non-sensitive grievances in their assigned department. Pattern-based PII masking is defense in depth, not a guarantee against every form of identifying text. The frontend supports staff login and bearer-authenticated requests. It captures the one-time tracking credential after registration, sends it in the tracking/reopening request header, and retains it in session storage; session storage is cleared with the browser session and is not durable recovery.

Synthetic backend tests use temporary SQLite databases. Tests override the production app database dependency and disable its PostgreSQL migration/scheduler lifespan, so test startup cannot migrate or mutate the development database.

### RBAC Phase A: Authentication Foundation

The backend provides `POST /auth/login` and authenticated `GET /auth/me`. Accounts are stored in the additive `auth_users` table created by migration `013_authentication_foundation`. Usernames are Unicode-normalized and unique; passwords use Argon2id hashes. Login issues a 15-minute HS256 bearer token containing only the user ID and standard token metadata. Each authenticated request reloads the active account, role, and department association from PostgreSQL; role and department are never trusted from token claims or login input.

Set a unique, randomly generated `AUTH_TOKEN_SECRET` of at least 32 bytes in the private backend environment before enabling login. Do not commit the value or reuse another application's key. An unset or too-short secret disables token issuance and validation. Login failures use a generic response. Department-officer accounts require an active Department Directory association; admin and collector accounts cannot have one.

Bootstrap the first administrator only from an interactive local terminal after applying the database migration:

```powershell
cd backend
..\.venv\Scripts\python.exe bootstrap_admin.py
```

The command requires exact confirmation of the configured database name, reads passwords without echoing them, refuses if an administrator already exists, and is not exposed as an API endpoint. There are no default credentials. Protect access to the machine and database used for bootstrap.

The authentication foundation is applied to private backend routes by RBAC Phase B. Role permissions and department-object checks are enforced server-side. The legacy `X-Admin-Key` header does not authorize any backend operation.

### RBAC Phase B: Backend API Protection

The backend exposes 54 API operations: 8 intentionally public citizen/health operations and 46 private operations. Private operations require a valid bearer token and an explicit role policy, except `GET /auth/me`, which is limited to the authenticated account. Admins have system-wide administrative access; department officers are restricted by database query and object checks to assigned, policy-approved, jurisdiction-verified, non-sensitive cases; collectors receive district-level aggregates and minimized human-review summaries without evidence or status mutation. Evidence is department-scoped for officers. Audit, directory, policy/dataset, Case Memory, duplicate detection/group administration, and observability administration are administrator-only; duplicate candidate decisions are available to admins and officers authorized for every affected grievance. The legacy shared-key header is not a fallback or authorization mechanism. FastAPI's API documentation routes remain public and expose schemas only.

The frontend provides staff login and attaches bearer tokens to protected dashboard requests. Private operations remain subject to backend role and object-level authorization, and there are no default staff credentials. Citizen tracking and reopening use the per-grievance credential described below.

### RBAC Phase C: Citizen Tracking Ownership Credentials

Successful confirmed registration returns a high-entropy `tracking_credential` once, alongside the grievance ID. The backend stores only its SHA-256 hash in nullable `grievances.tracking_credential_hash`, protected by unique index `uq_grievances_tracking_credential_hash`; existing rows are left NULL and do not receive generated credentials. Apply additive migration `014_citizen_tracking_credentials` through the normal migration runner before using the new schema.

For citizen requests, send the credential in the `X-Citizen-Tracking-Credential` header to `GET /track/{grievance_id}` and `POST /grievances/{grievance_id}/reopen`. Missing, incorrect, or cross-grievance credentials receive a generic not-found response. Authenticated administrators retain system-wide reopen authorization and department officers retain the existing department-scoped authorization; collectors cannot reopen. Legacy rows without a hash retain only the minimal existing status/timeline tracking response and cannot be reopened using a tracking credential. Credentials are never included in later grievance, audit, or admin responses.

The frontend captures the one-time credential in memory after registration, retains it in session storage, and sends it in the `X-Citizen-Tracking-Credential` header for tracking and reopening. The credential is not placed in a URL; session storage is not durable across browser sessions. Do not copy it into logs or analytics.

### Phase 21 Citizen Photo Evidence

The existing confirmed-grievance `POST /grievances` supports both its original JSON request format and multipart submissions with up to three `photos` files. Accepted formats are JPG/JPEG, PNG, and WEBP, with a 5 MB per-file limit. `landmark` and `citizen_category` are stored as citizen-provided hints; the category hint is not authoritative and does not replace Policy Agent validation. The AI intake request does not include photo data, and photo selection never submits a complaint without the citizen's existing confirmation action.

Uploads are decoded and re-encoded with Pillow to validate actual image content and remove embedded metadata. The backend generates opaque filenames and stores sanitized files outside frontend/public assets; only metadata, storage references, and a content hash are recorded in PostgreSQL. Configure `EVIDENCE_STORAGE_DIR` in `backend/.env` to a persistent, private directory that is not served statically. The default is `backend/private_evidence/`, which is excluded from Git. Back up the private file store alongside the database, and restrict filesystem access to the API service account.

Evidence metadata and image requests require authenticated Admin or Department Officer roles. Officer access is checked against the grievance's verified department assignment before returning evidence; collectors have no evidence access. Public tracking responses do not include evidence metadata or public image URLs. Identity-hidden cases omit landmark details from public responses. Additive migration `007_phase21_photo_evidence` adds the landmark/category hint columns and `grievance_evidence` metadata table without rewriting existing grievance records. Backend upload tests use isolated SQLite databases and temporary private storage.

## Running Locally

### 1. Backend (FastAPI + PostgreSQL)
```powershell
cd backend
..\.venv\Scripts\python.exe -m uvicorn main:app --reload
```

### 2. Frontend (React + Vite)
```powershell
cd frontend
npm run dev
```

- Citizen Portal: `http://localhost:5173/`
- Officer/Admin Dashboard: `http://localhost:5173/admin`
- Backend API Docs: `http://127.0.0.1:8000/docs`

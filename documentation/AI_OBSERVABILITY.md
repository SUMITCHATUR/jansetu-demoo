# Phase 18 — AI Observability

JanSetu AI uses the Langfuse Python SDK **5.3.0** for OpenTelemetry-compatible traces. The integration uses the current SDK client and observation APIs; it does not install a second embedding model or use legacy trace/generation methods.

## Configuration

Set these values in the private backend environment file selected for the process (for example, `backend/.env` or an explicitly selected `backend/.env.demo`):

```dotenv
LANGFUSE_SECRET_KEY=your_langfuse_secret_key
LANGFUSE_PUBLIC_KEY=your_langfuse_public_key
LANGFUSE_BASE_URL=https://cloud.langfuse.com
LANGFUSE_TRACING_ENVIRONMENT=development
```

Use the appropriate base URL for Langfuse Cloud or a compatible self-hosted Langfuse v4 server. The SDK requires Python 3.11 or newer. Do not copy Langfuse keys into frontend environment variables or commit real credentials. With any required key missing, the API reports `LANGFUSE_NOT_CONFIGURED` and normal grievance workflows remain available. A configured but unreachable or unauthenticated service reports `OBSERVABILITY_UNAVAILABLE`.

The Officer Dashboard's **08 AI Observability** section and these endpoints require an authenticated administrator bearer token:

- `GET /admin/observability/status`
- `GET /admin/observability/traces`
- `POST /admin/observability/demo`

The legacy `X-Admin-Key` header does not authorize these endpoints. The frontend provides staff login and bearer-token handling for protected dashboard requests. Real Langfuse traces remain private in the configured project; the API does not create public/shareable trace links.

## Trace content and integration

Confirmed grievance execution uses the trace name `JanSetu AI Grievance Workflow`. Intake, citizen confirmation, and grievance registration share an opaque, keyed session correlation value when the intake session is supplied at confirmation. Nested observations identify clarification, confirmation, jurisdiction verification, department routing, sensitive-case RAG skips, human-review decisions, duplicate decisions, and controlled simulated auto-resolution. A generated grievance ID is attached as controlled metadata; citizen identity is never used as a trace identifier.

Manual observations cover citizen intake, Gemini inference, LangGraph execution, Case Memory retrieval and optional summary generation, policy evaluation, duplicate checks, human-review routing, SLA evaluation, action tools, notification events, database operations, and scheduler runs. Safe metrics include model identifier, latency and available token counts, retry/error codes, retrieval counts and references, policy result, duplicate candidate scores/outcomes, SLA state, action status/idempotency/retries, and database/workflow outcome.

Trace helpers accept no arbitrary input or output payloads. Metadata is allow-listed and common email, phone, PAN, and Aadhaar-shaped identifiers are masked. The controlled synthetic auto-resolution spans have a separate, validated allowlist for simulation classification, eligibility and reason codes, opaque evidence/receipt references, action outcome, AI_SYSTEM actor, policy version, and idempotency outcome. Complaint text, prompts, model output, free-form policy/review reasons, notification contents, officer contacts, and exception messages are not sent to Langfuse. Sensitive complaints do not include RAG source references or similarity scores in traces. Local trace-reference rows contain only safe execution metadata, opaque session IDs, and observation summaries.

Trace references use `QUEUED`, `FLUSH_ATTEMPTED`, `FAILED`, or `REMOTE_VERIFIED`. A successful local SDK `flush()` records only `FLUSH_ATTEMPTED`; the application does not implement remote verification to set `REMOTE_VERIFIED`. A remote synthetic trace was verified manually in a prior check, but that does not verify a real grievance or RAG retrieval trace, nor does it establish current service readiness. The synthetic observability demo injects a deterministic retrieval provider that reports RAG unavailable; synthetic workflows without a safe provider explicitly skip retrieval rather than falling back to persistent Chroma. Normal non-synthetic production retrieval remains unchanged. Trace links are generated only for authorized dashboard responses and are not public links.

## Synthetic demonstration

The admin-only demo runs a deterministic intake fixture, existing workflow nodes, injected unavailable retrieval, and mock actions against a disposable in-memory SQLite database. Its model stage is labelled `synthetic-gemini-fixture` with `provider_call=false`; it does not claim to call Gemini or create a real grievance. Synthetic data is discarded after the demo. When Langfuse is not configured, the demo still reports its local workflow outcome but returns no trace ID or link.

## Persistence and limitations

Migration `006_phase18_langfuse_observability` adds the `ai_workflow_traces` table; the migration runner uses additive `create_all` behavior and does not change existing grievance records. Local trace references are stored only when the SDK provides a trace ID. The `export_status` value records queue state, not remote verification.

A remote synthetic Langfuse trace was verified previously. That result does not establish current connectivity or prove a real Gemini, Case Memory retrieval, registration, or correlated grievance trace. Check the protected status endpoint for current readiness; do not infer it from this historical result. Staff access uses bearer authentication and role checks, not a shared admin key.

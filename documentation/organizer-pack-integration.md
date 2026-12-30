# Organizer Pack Integration (P1.7A)

The organizer pack is synthetic demo data. P1.7A makes it available only through an
explicitly enabled, read-only, in-memory adapter for Case Memory. It does not import
records into PostgreSQL, create Chroma collections, change the judging catalog, or
alter the existing demo workflows.

## Approval and validation

The adapter verifies the exact bytes of `datasets/organizer_pack/approval_manifest.json`
against a SHA-256 digest pinned in code before parsing any approval fields or trusting
the CSV hashes. It then verifies the manifest's approved dataset ID, classification,
filenames, expected row counts, and CSV SHA-256 hashes. A modified manifest is rejected
even if its CSV hashes and approval fields are edited together. Updating the pack
requires a separately reviewed manifest and code-digest update.

The adapter rejects missing opt-in, modified files, unexpected schemas, incorrect row
counts, duplicate identifiers, invalid policy values, and unresolved
category/department relationships. Unreferenced directory entries are retained and
reported in `OrganizerPack.unused_department_ids`; for the approved pack this includes
D009, which is not a dangling foreign-key reference.

The adapter checks these relationships:

- Each category's responsible department ID and name resolve to the department directory.
- Each history row's category and department IDs resolve to the corresponding records.
- History category, subcategory, routing, SLA, sensitivity, and identity-protection values
  agree with the linked category master.

Category routing, jurisdiction, contact placeholders, SLA, sensitivity, identity
protection, and auto-resolution flags are retained as source metadata. They are not
applied to the existing judging catalog or used to execute actions. The data directory
is synthetic; placeholder contacts are never called.

## Retrieval and safety

The provider is off by default and rejects `JUDGING_MODE`. It accepts an explicit
embedding provider and keeps embeddings in memory. It does not access a database or
ChromaDB. Sensitive and identity-protected records are excluded before embeddings are
created and are never eligible as retrieval results. The embedder receives only
controlled category, subcategory, status, and priority fields for indexed documents.
For a lookup query, only an exact category or subcategory match is resolved to the
canonical approved label; complaint text, `problem`, free-form location, and unmatched
category text are not sent to the embedder. Returned Case Memory results are marked
advisory-only.

Complaint and resolution text exposed in a result is passed through the existing
pattern-based masker. That masker handles known formats only; it is not a guarantee
that all names, addresses, or other personal information are detected or removed.
Do not treat it as a substitute for source-data review or stronger privacy controls.

Tests use in-memory CSV bytes, mocked embeddings, and a database sentinel that fails if
accessed. They do not use SQLite, PostgreSQL, ChromaDB, or Langfuse.

The application continues to use PostgreSQL as its only application database. Any
future database-backed organizer integration requires separate approval and
PostgreSQL-compatible models and migrations.

## P1.7B Phase 1: judging-only loader

`load_approved_organizer_pack_for_judging()` is a separate, read-only loader API. It
requires `JANSETU_EXECUTION_MODE=JUDGING_MODE`,
`JUDGING_ORGANIZER_PACK_ENABLED=true`, and an explicit `opt_in=True` call. The feature
flag is off when absent. The loader reuses the same manifest digest, CSV integrity,
schema, row-count, identifier, and relationship validation core.

The P1.7A `load_approved_organizer_pack()` and
`OrganizerPackRetrievalProvider` retain their existing JUDGING_MODE rejection. This
Phase 1 API only returns the validated in-memory pack; it does not connect to
PostgreSQL, write policy or department records, modify Chroma, or wire the pack into
application workflows. The manifest authenticates the dataset but does not grant
judging access; the separate mode, flag, and call-site opt-in are required.
Packs returned by this dedicated API carry separate judging-loader provenance. Packs
returned by the P1.7A public loader or byte parser do not carry that provenance.
The private Python token is an internal call-path guard, not a cryptographic
security boundary: arbitrary code already executing in the same Python process
can inspect or bypass module internals. It is not protection against hostile
in-process code.

## P1.7B Phase 2: in-memory policy mapping

`policy_agent.organizer_mapping.build_organizer_policy_mapping()` accepts an
authenticated `OrganizerPack` from the judging-only loader and compares it
against caller-supplied, in-memory baseline category and department records.
It creates an isolated representation and a static compatibility report; it
does not import, merge, or modify the existing nine judging categories or nine
simulated desks. The baseline must be supplied explicitly, so this function
does not read the judging database or infer a baseline from persistent state.
The mapper independently requires `JANSETU_EXECUTION_MODE=JUDGING_MODE`,
`JUDGING_ORGANIZER_PACK_ENABLED=true`, explicit `opt_in=True`, and the judging
loader's distinct provenance marker. It rejects packs from the P1.7A public
loader/parser.

Organizer category IDs, names, department references, SLA days, sensitivity,
identity-hiding, and `auto_resolution_allowed` are carried into
`CategoryMasterRecordInput`. The organizer `default_assignee` is not converted
to an officer assignment; default assignee, priority, and policy note are
retained only as explicitly non-actionable source metadata. Contact email, mock
webhook identifiers, and other department contact details are not exposed in
the mapped policy entry.
No confidence threshold is created. `PolicyDecisionOutput.match_assurance`
remains its existing categorical field and is not calculated by this mapping.

Mapping requires the complete nine-category and nine-desk baseline. It derives
the approved simulated-destination allowlist from the existing judging directory
records only when their metadata explicitly identifies a non-operational,
simulated `DEV_MOCK_ADAPTER` destination. A channel string alone is insufficient:
an organizer department must also match an allowlisted department ID and name.
The baseline IDs, category-to-department mappings, and names are checked against
the current code-defined nine-record judging baseline; arbitrary nine-record
inputs are rejected.
The organizer directory's D001-D020 identifiers do not match the judging
baseline's EVAL-DEPT identifiers, so those destinations require Human Review;
no organizer department is silently mapped to a judging desk. The allowlist
contains no officer IDs and does not invoke an adapter. Baseline conflicts block
affected category mappings and make the compatibility report incompatible;
empty or incomplete baselines are rejected.
The mapper also reports exact-ID counterpart and compatibility statuses
separately for categories and departments. A missing baseline counterpart is
not treated as a successful comparison; compatibility remains
`NOT_EVALUATED`. A same-name/different-ID collision is reported as a conflict,
not as an ID match. The validated nine-category and nine-department baseline
is fingerprinted with SHA-256 over canonical UTF-8 JSON: source fields are
serialized with sorted object keys, compact separators, non-ASCII characters
preserved, and non-finite numbers rejected; records are ordered by exact IDs.

The only canonical jurisdiction values available to this phase are the 16
taluka labels in the manifest-authenticated
`datasets/organizer_pack/department_directory.csv`. The mapper requires the
exact approved set and rejects placeholders, duplicates, malformed values, and
other names. A matching category is labeled
`ORGANIZER_DATASET_MATCHED`; this means only that its values match the
authenticated organizer dataset. These are synthetic organizer-pack values,
not an independent government gazetteer or proof of real-world jurisdiction.
The mapper never emits government-verified jurisdiction status. If this
approved dataset source is absent or differs, jurisdiction is unsupported and
affected categories require Human Review. Missing, ambiguous, or unsupported
jurisdiction never implies wildcard coverage.

Sensitive and identity-hidden categories always require `HUMAN_REVIEW_REQUIRED`,
even when their flags are preserved and other mapping checks pass. The original
flags and auto-resolution permission remain source policy data; the mapper does
not execute assignment, status changes, rejection, or auto-resolution. The
P1.7A loader/provider JUDGING_MODE rejection remains unchanged.

The report lists ID/name or field conflicts with the supplied baseline,
human-review categories, unsupported destination department IDs, and unused
directory entries. Unused entries such as D009 remain in the returned
directory and are reported, not removed. The mapper performs no policy
evaluation, assignment, status change, auto-resolution, API call, database
access, or retrieval operation. It is not wired into judging workflows; Phase 2
does not implement policy source-of-truth selection, department routing, or
Case Memory/RAG integration.

## P1.7B Phase 3A: isolated organizer case memory

`OrganizerJudgingCaseMemoryProvider` is a separate judging-only in-memory
retriever. It loads the organizer pack through the gated judging loader and
requires explicit opt-in, `JANSETU_EXECUTION_MODE=JUDGING_MODE`, and
`JUDGING_ORGANIZER_PACK_ENABLED=true`. It requires an injected embedding
provider and does not use the default Sentence Transformer, Chroma, the general
RAG module, a database, workflow, router, telemetry, or an external summary API.
The P1.7A public loader and provider continue to reject `JUDGING_MODE`.

Sensitive and identity-hidden records are excluded before any embedding
document is built. Documents and query embeddings contain only the validated
categorical fields category, subcategory, status, and priority. Complaint text,
resolution text, citizen feedback, and free-form locations are not passed to
the embedder or returned. Pattern-based masking is not used as the privacy
boundary and is not claimed to remove all PII.

Results retain the original source grievance ID and a dataset-qualified record
key (`organizer:<dataset-id>:<grievance-id>`), with the organizer dataset
reference and categorical metadata. Similarity is a retrieval ranking only,
not policy confidence. Results are advisory and cannot trigger policy
decisions, routing, assignment, status changes, auto-resolution, or closure.
Organizer memory remains separate from judging-session memory and is not wired
into application workflows in Phase 3A.

## P1.7B Phase 3B: organizer historical evidence contract

`case_memory_agent.organizer_evidence.build_organizer_evidence_bundle()` loads
the approved pack and invokes `OrganizerJudgingCaseMemoryProvider` itself; its
public API does not accept caller-created retrieval results or packs. It
preserves the manifest version and loader-verified manifest SHA-256, along with
each authenticated source-file SHA-256. Record joins use exact original
grievance, category, and department IDs; keys, dataset attribution, and
categorical metadata are checked before a retrieved item becomes evidence.
Unknown, duplicate, protected, or inconsistent results are omitted and
represented by typed issue codes.

The provider-result, mapper-origin, and evidence-output registries plus the
private evidence construction token are internal in-process integrity guards.
They reject ordinary constructed or replaced objects and detect changes against
registered snapshots. Direct evidence record or bundle construction without
the builder token is rejected; downstream code can use
`is_trusted_organizer_evidence_bundle()` to confirm builder origin and current
snapshot integrity. These mechanisms are not cryptographic authenticity
mechanisms or security boundaries against arbitrary code executing in the same
Python process. The private loader marker has the same limitation. Byte-level
dataset authenticity comes from the pinned manifest digest and verified
source-file hashes.

Builder-produced evidence records contain only source identifiers and
authenticated categorical metadata: category, subcategory, department, status,
and priority, together with mapping statuses and controlled review reasons.
Complaint and resolution text, feedback, location, contact data, officer
identifiers, and generated narrative summaries are not part of builder output.
Embedding similarity is labelled `clamped_cosine_similarity_ranking_only`; it
is not policy confidence. Every evidence record is advisory, and
`government_verification_status` is always `NOT_PERFORMED`.

Mapping provenance carries the baseline fingerprint and explicit conflict
status. Baseline records must match their declared field schemas; unexpected
top-level fields are rejected before fingerprinting. Fingerprinting uses
canonical UTF-8 JSON, sorted object keys, compact separators, and stable
identifier ordering. Category compatibility, department compatibility, and
simulated destination support remain separate fields.
`NO_BASELINE_COUNTERPART` means an organizer entity has no judging-baseline
counterpart; `NOT_EVALUATED` means mapping was not supplied or could not be
validated. A matching simulated destination does not establish government
approval, verification, or dispatch. Evidence dataclasses validate runtime
values and defensively copy nested mappings/collections. The builder is pure
in-memory code and is not connected to a workflow, router, database,
persistent vector store, or policy action.

## P1.7B Phase 3C.2A: judging workflow evidence node — CLOSED

Phase 3C.2A wires organizer evidence into the judging-mode confirmed-grievance
workflow as a strictly advisory node. `ConfirmedGrievanceWorkflow` gains an
`organizer_evidence_node` between the Policy Agent and duplicate detection. The
node runs only when every gate holds simultaneously:
`JANSETU_EXECUTION_MODE=JUDGING_MODE`, `JUDGING_ORGANIZER_PACK_ENABLED=true`,
workflow `organizer_evidence_enabled=True`, `organizer_evidence_opt_in=True`,
an injected embedder, a trusted evaluator-produced `PolicyDecisionOutput`, and
a decision that is `APPROVED`, non-sensitive, non-identity-hidden, and not
requiring human review. Production (`LOCAL_TEST_MODE`) and the default judging
configuration never invoke the adapter; `run()` does not even retain organizer
state unless judging mode and `enabled=True` are both present.

Evidence output is stored only in workflow state
(`organizer_evidence_status`, `organizer_evidence_report`). It is never read by
policy, district, duplicate, auto-resolution, or action routing, and the
returned `PolicyDecisionOutput` is verified byte-identical before and after
evidence retrieval. Retrieval failures degrade to typed unavailable statuses
and preserve existing human-review routing.

The policy-decision trust registry (`_POLICY_DECISION_RESULTS` in
`policy_agent.engine`) and the organizer evidence/provider registries are
in-process integrity guards: they prove evaluator/builder origin and detect
mutation of registered objects within the same Python process. They are not
cryptographic authenticity mechanisms and are not security boundaries against
arbitrary code executing in the same process; objects re-materialized from
persistence (for example via `GET /policy/decisions/{grievance_id}`) are
untrusted by design and must never be passed to
`_persist_decision_to_grievance` or `build_organizer_evidence_bundle`.

### Final focused validation (2026-12-15)

```
PYTHONPATH='ai-agents;backend' .venv/Scripts/python.exe -m pytest --noconftest \
  -p no:cacheprovider \
  backend/tests/test_judging_district_verification_safety.py \
  backend/tests/test_organizer_workflow_integration.py \
  backend/tests/test_organizer_workflow_adapter.py \
  backend/tests/test_k8b1_district_lifecycle.py::test_approved_nine_department_cases_receive_nanded_district \
  backend/tests/test_k8b1_district_lifecycle.py::test_unverified_or_human_review_cases_do_not_receive_district -q

43 passed, 17 warnings in 1.68s
```

The 17 warnings are pre-existing `langsmith` dependency deprecation warnings
(`asyncio.iscoroutinefunction`), unrelated to this phase. Independent read-only
audits confirmed both the jurisdiction trust-integrity remediation and Phase
3C.2A as READY TO CLOSE; both are now CLOSED.

## P1.7B Phase 3C.2B: organizer evidence persistence and admin read surface

Phase 3C.2B surfaces trusted organizer evidence to authorized judging
reviewers. It is evidence **surfacing only** — no evidence-based policy
scoring, and persisted evidence never feeds back into policy, district,
duplicate, auto-resolution, or action decisions.

### Persistence (Option A — AuditLog reuse)

`_organizer_evidence_node` in `ai-agents/policy_agent/workflow.py` now calls
`_persist_organizer_evidence_audit(state, result)` after the adapter returns.
The helper follows the existing node-owned audit pattern (`db.add` +
`db.flush` via the state-injected `db`/`models_module`/`grievance`; the caller
commits). It writes a single `AuditLog` row with
`action="ORGANIZER_EVIDENCE_RETRIEVED"`, `entity_type="grievance"`,
`entity_id=<grievance_id>`, `performed_by="AI_SYSTEM"`, `status="SUCCESS"`,
and a JSON `details` payload built by `_organizer_evidence_audit_payload`.

The payload is an explicit allowlist — never `model_dump()`, `repr()`, or
arbitrary bundle contents:

- `schema` (`organizer-evidence-audit-v1`), `status` (controlled
  `OrganizerWorkflowStatus` value), `advisory_only=True`,
  `government_verification_status="NOT_PERFORMED"`.
- `issues` — approved categorical issue codes only.
- For trusted bundles only (`is_trusted_organizer_evidence_bundle`):
  `dataset_id`, `manifest_version`, `manifest_sha256`, `score_semantics`,
  per-record `record_key`, `category_id`, `similarity_score`, `review_reasons`
  (approved categorical codes), and `evidence_issues` (`code`,
  `result_index`).

Excluded by construction: complaint text, location, citizen identifiers,
`source_grievance_id`, `source_file_sha256`, `dataset_reference`, raw
exception messages, and any other bundle internals. Organizer-controlled
strings are treated as untrusted display data.

### Persistence gates

Nothing is persisted unless all of the following hold:

- The workflow reached `organizer_evidence_node`, which itself requires
  `JUDGING_MODE` + `organizer_evidence_enabled=True` + a trusted
  `APPROVED`, non-sensitive, non-identity-hidden, non-review
  `PolicyDecisionOutput` (unchanged Phase 3C.2A routing).
- The adapter result status is not `DISABLED` or `GATE_UNSATISFIED`
  (disabled/unsatisfied gates produce no audit rows).
- `is_trusted_policy_decision_output(state["decision"])` still passes —
  tampered or copied decisions cannot persist evidence.
- `result.evidence_bundle` is absent for failure statuses
  (`PACK_UNAVAILABLE`/`RETRIEVAL_UNAVAILABLE`) or passes
  `is_trusted_organizer_evidence_bundle`; tampered bundles are rejected
  entirely. `MATCHES_AVAILABLE`/`NO_MATCHES` additionally require a trusted
  bundle — a bundle-less success claim is never persisted.
- `db`, `models_module.AuditLog`, and `grievance.grievance_id` are present.

Persistence is best-effort and transaction-isolated: the existence query,
insert-or-update, and `flush()` all run inside `db.begin_nested()` (a
SAVEPOINT, the same isolation pattern used by the action executor and
duplicate detector). A failure inside the savepoint rolls back only the
advisory write; the exception is logged and swallowed only after the nested
rollback completes, and the caller's outer transaction is never rolled back
— the caller (`main.py`) retains sole ownership of `db.commit()`. This
prevents an advisory audit failure from poisoning the grievance
transaction. Honest limitation: errors raised by `begin_nested()` entry
itself or by SQLAlchemy's pre-savepoint autoflush of unrelated pending
objects are outside the savepoint's protection; all work inside the block
is covered. Fake-session tests verify ordering (savepoint rollback before
the swallow, no outer rollback); real PostgreSQL behavior follows from
`begin_nested()` semantics, not from the fakes. `NO_MATCHES` and retrieval
failures persist only the controlled status plus allowlisted issue codes —
never exception text.

### Retry / update semantics

One `AuditLog` row per grievance under sequential execution. The writer
keeps the freshest trustworthy snapshot:

- No existing row → insert.
- Existing non-`MATCHES_AVAILABLE` row (failure, `NO_MATCHES`, or
  unparseable payload) + new `MATCHES_AVAILABLE` → update in place with the
  successful snapshot.
- Existing `MATCHES_AVAILABLE` + new `MATCHES_AVAILABLE` → update only when
  the serialized payload differs (e.g., changed manifest/dataset version);
  identical retries skip the write entirely.
- Existing `MATCHES_AVAILABLE` + new `NO_MATCHES`/failure → the previous
  successful snapshot is **retained**; a later transient failure never
  downgrades persisted evidence. The retained row continues to describe the
  last successful retrieval, which may be stale relative to the newest
  attempt — this is intentional and documented.
- Among non-success statuses, the newest controlled status replaces the
  previous one when the payload differs.

`AuditLog` has no unique constraint, so exactly-once cannot be guaranteed by
the schema and the check-then-insert/update sequence is **not**
concurrency-safe: two concurrent workflow runs for the same grievance could
interleave and produce duplicate rows or lost updates. This limitation is
accepted for an advisory audit surface; a future unique constraint or
dedicated table would be required for a hard guarantee.

### Read endpoint

`GET /admin/grievances/{grievance_id}/organizer-evidence` in
`backend/policy_router.py`:

- `Depends(require_admin)` — ADMIN role only; officers, collectors, and
  unauthenticated callers are rejected (403/401) and the path is not in
  `_PUBLIC_ROUTES`.
- Returns 404 outside `JUDGING_MODE` and 404 when no valid evidence entries
  exist — identical safe-empty semantics in production.
- Re-reads only `AuditLog` rows matching the organizer-evidence action and
  re-validates each `details` payload through
  `_sanitize_organizer_evidence_entry`. Validation is strict, not merely
  key-allowlisting: schema marker, known `OrganizerWorkflowStatus`,
  `advisory_only is True`, `government_verification_status ==
  "NOT_PERFORMED"`, `dataset_id == DATASET_ID`, bounded `manifest_version`,
  `manifest_sha256` matching `^[0-9a-f]{64}$`,
  `score_semantics == "clamped_cosine_similarity_ranking_only"`, bounded
  `record_key`/`category_id`, finite non-boolean `similarity_score` in
  [0,1], `review_reasons` ⊆ `_ALLOWED_REVIEW_REASONS`, issue codes ⊆
  `OrganizerWorkflowIssueCode`/`_ALLOWED_ISSUE_CODES`. Any malformed nested
  record or issue rejects the entire entry; valid entries are rebuilt from
  allowlisted fields only, so foreign fields never reach the response.
- The endpoint is terminal: nothing it returns is ever written back into
  workflow state, policy evaluation, district assignment, duplicate
  detection, or action execution. It is not exposed through citizen, officer,
  collector, or general grievance responses.

### Database / migration implications

None. Reuses the existing `AuditLog` table; no new tables, migrations,
schema changes, or grievance-column changes. `backend/chroma_data` is
untouched.

### Validation

Focused suite (`backend/tests/test_organizer_evidence_3c2b.py` plus the
Phase 3C.2A/district regression files) uses fake sessions and isolated
doubles only — no real database, SQLite, Chroma, TestClient lifespan,
telemetry, or network:

```
87 passed, 18 warnings in 3.54s
```

Coverage: allowlisted persistence shape, savepoint ordering and failure
isolation, retry/update semantics (failure/`NO_MATCHES`/`PACK_UNAVAILABLE` →
success upgrades, success → failure preservation, changed-manifest
replacement, identical-retry skip), all disabled gates,
sensitive/review/untrusted decisions, tampered bundles, `NO_MATCHES` and
retrieval-failure statuses, PII/exception exclusion, strict read-side
sanitization (22 rejection cases plus valid minimal/bundle acceptance),
admin read in judging mode, 404 outside judging mode and when empty,
officer/collector/unauthenticated rejection, and unchanged Phase 3C.2A
behavior (43 prior focused tests still pass).

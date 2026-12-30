# Extension 04 - Evidence Field Verification & Anti-Spoofing

Status: implementation complete as code changes only. No tests were executed, no
PostgreSQL database was accessed or modified, no service was started, no `.env`
or configuration file was edited, and nothing was committed or pushed.

## Safety and authority contract

- Outcomes are exactly `PLAUSIBLE`, `SUSPICIOUS`, `UNCERTAIN`, and
  `NEEDS_MORE_EVIDENCE`.
- Missing timestamps, missing capture-location metadata, missing before/after
  photos, and unclear images produce `NEEDS_MORE_EVIDENCE`. Missing metadata is
  never treated as proof of fraud.
- The engine never outputs "genuine" or "fraudulent", never changes grievance
  status, and never auto-resolves a grievance.
- `SUSPICIOUS` and `UNCERTAIN` set the existing human-review flag on the
  grievance and create audit entries. An authorized admin must use the existing
  auditable `POST /admin/grievances/{id}/complete-review` workflow to clear it.
- Existing human-review flags and `review_reason` values are never cleared or
  overwritten by E04; a new E04 reason is appended only when no E04 reason is
  already present.
- Existing task protections in `backend/task_router.py` (E03) are untouched and
  continue to block task mutations while human review is pending.
- Raw capture coordinates and other grievances' identities are never returned
  by E04 endpoints. Only minimized reason codes and comparison states are
  returned to authorized staff.

## Backend implementation

### Created

- `backend/evidence_verification.py`: pure decision logic (no DB/auth/network
  imports). Includes image clarity checks, 64-bit difference hash, Hamming
  similarity thresholds, exact-hash reuse checks, haversine GPS comparison,
  timestamp ordering, outcome classification, human-review flag helper, and
  resolution-blocker helper.
- `backend/evidence_verification_service.py`: authorized grievance evaluation
  service. Loads latest before/after evidence, checks exact-hash reuse against
  other stored evidence rows, persists an immutable
  `EvidenceVerificationAssessment`, raises the existing human-review flag when
  required, and writes audit logs.
- `backend/evidence_verification_router.py`: protected endpoints:
  - `POST /admin/grievances/{grievance_id}/evidence/verify`
  - `GET /admin/grievances/{grievance_id}/evidence/verifications`
  Both require ADMIN or DEPARTMENT_OFFICER and reuse `get_authorized_grievance`.
- `backend/evidence_verification_schemas.py`: request/response schemas with the
  four-outcome literal and advisory disclaimer.

### Modified

- `backend/evidence_storage.py`: extracts a minimal, validated capture-metadata
  subset (`captured_at`, `latitude`, `longitude`) from the original upload
  before Pillow re-encoding strips EXIF. Metadata parsing failures are treated
  as absent metadata, never as tampering. `PreparedEvidence` and
  `StoredEvidence` carry the private metadata mapping.
- `backend/models.py`:
  - Added nullable private JSON `capture_metadata` to `GrievanceEvidence`.
  - Added `EvidenceVerificationAssessment` history table with outcome check
    constraint, reasons/signals JSON, human-review requirement, evaluator, and
    timestamp.
- `backend/migrations.py`: added `grievance_evidence.capture_metadata` to the
  existing additive-column list. The new assessment table is created by the
  existing `Base.metadata.create_all` path. This migration was not executed.
- `backend/main.py`:
  - Includes the E04 router.
  - Stores extracted `capture_metadata` for citizen and officer uploads.
  - Adds `evidence_role` to the private evidence list response.
  - Adds E04 resolution blockers to the existing resolution safeguard while
    preserving the original E01 evidence blocker payload shape when no E04
    assessment exists.
  - Never modifies complaint text or evidence history.

## Decision logic summary

- Reuse/copy: same SHA-256 or perceptual Hamming distance <= 4, or exact hash
  match on another stored evidence row -> `SUSPICIOUS`.
- Crop/modify uncertainty: perceptual Hamming distance 5-14 -> `UNCERTAIN`.
- Location mismatch: both GPS coordinates present and > 300 m apart ->
  `SUSPICIOUS`; missing coordinates on either side -> `NEEDS_MORE_EVIDENCE`.
- Timestamp order: both timestamps present and after is earlier than before ->
  `SUSPICIOUS`; missing timestamp on either side -> `NEEDS_MORE_EVIDENCE`.
- Clarity: missing/unreadable, below 64 px on a side, or near-uniform luminance
  -> `NEEDS_MORE_EVIDENCE`.
- Otherwise, distinct clear photos with ordered timestamps and aligned GPS ->
  `PLAUSIBLE` (advisory only).
- Resolution safeguards:
  - `SUSPICIOUS`/`UNCERTAIN` while `requires_human_review` is true ->
    `EVIDENCE_VERIFICATION_HUMAN_REVIEW_PENDING` (and the existing 403 guard
    triggers first on the status route).
  - `NEEDS_MORE_EVIDENCE` -> `EVIDENCE_VERIFICATION_NEEDS_MORE_EVIDENCE`.
  - `PLAUSIBLE`, no assessment, or a review flag cleared by an authorized admin
    -> no E04 blocker (human authority remains final).

## Audit and human review behavior

Every evaluation persists an `EvidenceVerificationAssessment` and writes
`AuditLog` action `EVIDENCE_VERIFICATION_COMPLETED`. When a suspicious/uncertain
assessment first raises the human-review flag, an additional
`EVIDENCE_VERIFICATION_HUMAN_REVIEW_REQUIRED` audit entry is written. Audit
details contain outcome, reason codes, evidence IDs, and the explicit statement
that no fraud determination has been made; raw GPS values are not logged.

## Frontend integration

### Created

- `frontend/src/components/admin/EvidenceVerificationPanel.jsx`: reusable panel
  showing the latest E04 outcome, reason explanations, minimized signal summary,
  human-review escalation state, advisory disclaimer, history count, and a
  button to run field verification. It never presents an AI result as a final
  genuine/fraud decision.

### Modified

- `frontend/src/api/grievances.js`: added `runEvidenceVerification`,
  `getEvidenceVerifications`, and `uploadOfficerEvidence` (existing multipart
  officer evidence endpoint).
- `frontend/src/components/admin/ComplaintDetailModal.jsx`: renders the E04
  verification panel in the private evidence section, shows evidence roles, and
  refreshes the complaint/audit log after a human-review-triggering assessment.
- `frontend/src/components/admin/OfficerComplaintModal.jsx`: renders the E04
  panel and adds a repair-evidence upload form (default role `after`) reusing
  the existing upload endpoint so the demo can be performed end-to-end in the UI.
- `frontend/src/components/admin/AdminDashboard.css`: styles for the E04 panel,
  outcome badges, signal list, and officer repair-evidence upload form.

## Isolated tests created (not executed)

`backend/tests/test_extension04_evidence_verification.py` contains pure,
DB-free tests covering:

- valid before/after evidence -> `PLAUSIBLE`, advisory wording only
- reused/copied image -> `SUSPICIOUS` + human review required
- reuse detected against another evidence record
- cropped/modified similarity -> `UNCERTAIN`
- location mismatch -> `SUSPICIOUS`
- missing timestamp -> `NEEDS_MORE_EVIDENCE`, not fraud
- unclear image -> `NEEDS_MORE_EVIDENCE`
- missing before/after evidence -> `NEEDS_MORE_EVIDENCE`
- human-review flag raised without changing status or clearing existing reasons
- resolution safeguard blocking pending review and missing evidence, and
  unblocking only after human authority handles it
- image analysis rejecting solid/tiny images and accepting a clear image

No test runner, pytest, frontend test runner, build, lint, or service was
started.

## Demo support

Demo precondition: use photos at least 64x64 px with non-uniform content and, for
the plausible case, JPEG EXIF `DateTimeOriginal` and GPS.

1. Plausible repair:
   - Register a complaint with a before photo carrying capture timestamp/GPS
     (under a `before_after` policy it is tagged `before`).
   - As a department officer, open the complaint, upload a distinct after photo
     with a later timestamp and matching GPS using role `after`.
   - Run field verification. Expected: `PLAUSIBLE (advisory)`, human review not
     escalated. A human still decides whether to resolve.
2. Reused or mismatched photo:
   - Upload the same photo as the after photo (or upload an image already stored
     on another grievance), or upload an after photo with far-away GPS.
   - Run field verification. Expected: `SUSPICIOUS` with
     `REUSED_OR_COPIED_IMAGE` / `REUSED_EVIDENCE_FROM_OTHER_RECORD` or
     `LOCATION_MISMATCH`.
   - The grievance becomes flagged for human review; resolution attempts are
     blocked, and an admin must complete the existing human-review workflow
     before resolution can proceed.
3. Missing metadata / unclear image:
   - Upload a photo without timestamps/GPS or a tiny/solid image. Expected:
     `NEEDS_MORE_EVIDENCE`, not a fraud accusation; resolution remains blocked
     until new evidence is evaluated.

## Known gaps / unverified items

- All implementation and tests are unexecuted/unverified in a running
  environment by explicit instruction. The additive migration has not been
  applied and PostgreSQL was not inspected.
- Legacy evidence rows uploaded before E04 have no captured private metadata and
  will evaluate as `NEEDS_MORE_EVIDENCE` until fresh metadata-bearing photos are
  uploaded and verified.
- Cross-grievance reuse detection is exact content-hash based; perceptual reuse
  detection applies to the selected before/after pair and same-grievance
  comparison. There is no reverse-image search.
- Location comparison requires GPS on both photos; free-text grievance locations
  are not geocoded and no gazetteer lookup is performed.
- EXIF timestamps without timezone offsets are treated consistently as UTC;
  edited EXIF can be spoofed. These signals are advisory case-triage aids, not
  forensic proof.
- `capture_metadata` is private staff-only data; no public/citizen endpoint
  exposes it directly.
- E01/E02/E07 and RBAC modules were not modified. The E03 human-review
  protection in `backend/task_router.py` and the existing E01 human-review
  workflow were preserved.

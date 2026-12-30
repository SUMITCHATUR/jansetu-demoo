# JanSetu AI — Final Demo Readiness (HackFusion 4)

**Database:** `jansetu_demo` only (`JANSETU_DEMO_MODE=true`, `JANSETU_EXECUTION_MODE=LOCAL_TEST_MODE`). `jansetu_judging` is never touched.
**Accounts (usernames only — passwords were provisioned at setup time and are not stored in the repo):**

| Role | Username | Scope |
|---|---|---|
| Admin | `admin_demo` | District-wide: policy review, SLA, duplicates, audit, observability |
| Department Officer | `officer_demo` | Shared Officer Dashboard, `department_id=D001` only |
| Collector | `collector_demo` | District `DEMO-DISTRICT-NANDED` oversight + review queue |
| (inactive) | `officer_d003` | Must remain rejected (401) — do not use |

**Services:** backend `http://localhost:8000`, frontend `http://localhost:5173`.

---

## Mandatory Scenario A — Routine grievance autonomously resolved

**Use grievance `GRV-A1662D83`** (already executed live on 2026-12-23; safest to show, not re-run).

1. Log in as `admin_demo` → Admin Dashboard → Grievances / SLA.
2. Open `GRV-A1662D83`. Expected:
   - Status **Resolved**; `data_origin=SYNTHETIC_DEMO`, `demo_scenario_key=phase-h-routine-potholes-v3`
   - Status history: `Registered → Assigned → In Progress → Resolved`, all by `AI_SYSTEM`
   - Category C001 Roads and Infrastructure → Public Works Department (D001)
3. Show **Audit Log** filtered to `GRV-A1662D83`: `AI_POLICY_DECISION` (APPROVED), `DUPLICATE_DETECTION_COMPLETED` (NO_DUPLICATE_FOUND), `AI_AUTO_RESOLUTION_COMPLETED`, `POLICY_EVALUATED`, `NOTIFICATION_DISPATCHED` (`DEV_MOCK_ADAPTER`), `SLA_STATUS_CHANGED → RESOLVED`.
4. Show **AutoResolutionEvidence** (API/DB): classification `SIMULATED_DEMO`, receipt `SIM-RES-79b7c467278bf7b5e51e`, `physical_work_performed=false`.
5. Show **Langfuse trace**: `https://jp.cloud.langfuse.com/project/cmxm5e5a8004rad0drm0lw1w7/traces/7ba1db4ab869cf9cdda4c61c61a9bef1` — workflow SUCCESS, `policy_decision=APPROVED`, `sla_state=RESOLVED`.

**Say exactly:** "The Action Agent executed a *simulated* routine resolution under Category Master policy — receipt `SIM-RES-…`, `physical_work_performed=false`. No physical repair is claimed."

## Mandatory Scenario B — Sensitive grievance held in Human Review

**Use `GRV-5D3108E8` or `GRV-B8B294F0`** (Street Lighting and Electricity — sensitive, `Under Review`, `requires_human_review=true`).

1. Log in as `admin_demo` → Human Review / Policy queue.
2. Open the grievance. Expected: sensitive flag visible, identity-hiding applied, status `Under Review`, **no auto-resolution evidence**, no Resolved status.
3. Log in as `officer_demo` → grievance is **not visible** (404 / absent) — sensitive + cross-department both enforced.
4. Collector `collector_demo` sees it in the district review queue (oversight only, no resolve authority).

**Say exactly:** "Sensitive complaints are never silently dropped, never auto-resolved, and never auto-closed — they route to human review with identity protection."

## Mandatory Scenario C — Duplicate detection & incident grouping

**Use incident group `INC-47AB131C`** (verified live, HTTP 200 idempotent assignment).

1. Log in as `admin_demo` → **Duplicate Detection** section.
2. Open `INC-47AB131C`. Expected:
   - `confirmed: true`; members `GRV-94F38AEA`, `GRV-A1BD6F1C` — **each keeps its own tracking ID**
   - Persisted primary: **`GRV-A1BD6F1C`** (Water Supply, D002, selected by `admin_demo`)
   - `GRV-94F38AEA` retains an independent lifecycle (`Under Review`)
3. Optional: re-run **Review & Assign Primary** with the same primary + a ≥5-char reason → HTTP 200, primary unchanged (idempotent). Validation blocks empty/short reasons and never sends an unsaved dropdown value.

**Alternative/compliment:** SLA escalation — Admin → SLA Monitoring shows `AT_RISK`/`BREACHED` cases, persisted alerts, admin acknowledgment, and the new per-case **Historical risk** column (descriptive comparison vs. historical resolution times — *not* a predictive probability).

---

## What the presenter must show judges

- The three scenarios above, in order A → B → C.
- The Langfuse trace link for Scenario A (and any intake trace from R1).
- RBAC spot-check: `officer_demo` sees only D001 complaints; `officer_d003` login fails.
- Audit log actor column showing `AI_SYSTEM` vs human actors.

## Honest limitations — do NOT claim

- ❌ Real physical work/repairs were performed — auto-resolution is `SIMULATED_DEMO`.
- ❌ Real email/WhatsApp/webhook delivery — demo uses `DEV_MOCK_ADAPTER`; webhooks are opt-in and disabled.
- ❌ A calibrated predictive ML model — priority assessment is an advisory documented rubric (`advisory_only`); SLA `historical_risk` is a descriptive historical comparison, labelled "not a predictive probability".
- ❌ Hardware microphone verification — voice UI + transcription path exist; physical mic capture was not hardware-tested.
- ❌ LangSmith live trace — export is implemented but the tracing key returns 403 (owner key-scope fix pending); Langfuse is the working observability link.
- ❌ Live "learning" from new grievances — Case Memory RAG reads the fixed 800-vector synthetic historical store; new submissions are not claimed to retrain it.

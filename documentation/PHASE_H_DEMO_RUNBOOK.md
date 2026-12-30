# Phase H: Synthetic Judge Demo Runbook

## Scope and data notice

The three scenarios below are synthetic hackathon demonstrations, not verified
government policy or real service commitments. Category Master labels, department
mappings, and SLA values come from the synthetic demo dataset. Historical Case
Memory results are advisory examples only.

External action webhooks are disabled in demo mode. Non-demo delivery also
requires `ACTION_WEBHOOK_ENABLED=true`; keep that opt-in unset for demos.

The Admin-only tracking credential recovery capability is registered only when
both `JANSETU_EXECUTION_MODE=LOCAL_TEST_MODE` and
`JANSETU_DEMO_MODE=true` are set before the backend imports `main.py`. Set both
explicitly in the backend terminal; the mode is evaluated during application
startup and changing it requires a backend restart. The capability remains
unavailable in judging and production modes.

The preparation runner does not call Gemini. The current `backend/.env.demo`
contains no configured Gemini API key, so live multilingual intake must not be
claimed as part of this scripted run. The configured model fallback is
`gemini-3.5-flash-lite`; use the regular intake UI separately after configuring a
Gemini key in the local demo environment if a live intake demonstration is needed.
Never put credentials in the runbook or terminal output.

## Start the isolated demo

From the repository root in PowerShell:

```powershell
.venv\Scripts\python.exe backend\demo_db_setup.py
$env:JANSETU_EXECUTION_MODE = "LOCAL_TEST_MODE"
$env:JANSETU_DEMO_MODE = "true"
Get-Content backend\.env.demo | ForEach-Object {
  if ($_ -match '^([A-Za-z_][A-Za-z0-9_]*)=(.*)$') {
    [Environment]::SetEnvironmentVariable($Matches[1], $Matches[2], 'Process')
  }
}
$env:JANSETU_EXECUTION_MODE = "LOCAL_TEST_MODE"
$env:JANSETU_DEMO_MODE = "true"
$env:DB_NAME = "jansetu_demo"
$env:CHROMA_PERSIST_DIR = ".\chroma_data_demo"
$env:CHROMA_COLLECTION_NAME = "historical_grievances_synthetic"
$env:SLA_SCHEDULER_ENABLED = "false"
Set-Location backend
..\.venv\Scripts\python.exe -m uvicorn main:app --reload
```

In a second PowerShell terminal, set the same demo environment values and run
one scenario at a time:

```powershell
$env:JANSETU_EXECUTION_MODE = "LOCAL_TEST_MODE"
$env:JANSETU_DEMO_MODE = "true"
Get-Content backend\.env.demo | ForEach-Object {
  if ($_ -match '^([A-Za-z_][A-Za-z0-9_]*)=(.*)$') {
    [Environment]::SetEnvironmentVariable($Matches[1], $Matches[2], 'Process')
  }
}
$env:JANSETU_EXECUTION_MODE = "LOCAL_TEST_MODE"
$env:JANSETU_DEMO_MODE = "true"
$env:DB_NAME = "jansetu_demo"
.\.venv\Scripts\python.exe backend\phase_h_demo.py --scenario routine
.\.venv\Scripts\python.exe backend\phase_h_demo.py --scenario sensitive
.\.venv\Scripts\python.exe backend\phase_h_demo.py --scenario duplicate
```

The runner verifies the resolved PostgreSQL database, Category Master dataset 1,
all 30 category mappings, 20 mock departments, 800 historical records, and 800
vectors in the single synthetic collection before offering a scenario. It does
not reset or write ChromaDB. Each new record requires the operator to type
`CONFIRM`; declining leaves it unregistered. The runner issues and consumes the
same payload-bound server confirmation used by the registration handler.
Each scenario uses a deterministic key for its specific payload version. The
corrected routine location uses `phase-h-routine-potholes-v2`; the original
`phase-h-routine-potholes` key remains allow-listed for its existing record and
is not migrated or rewritten. Re-running the corrected scenario verifies the
matching key and payload, then reports the existing grievance without creating
a duplicate. Conflicting records stop the run and are never overwritten.
The duplicate pair now uses the jurisdiction-valid location
`Nanded, Ward 3, Community Hall` and keys
`phase-h-duplicate-waste-a-v2` / `phase-h-duplicate-waste-b-v2`. The original
duplicate keys remain allow-listed for their already-registered records; those
records are not migrated, rewritten, or reused for the corrected payload.

## Scenario stages and expected observations

### 1. Routine complaint

- Uses the Phase H routine Category Master entry C001 and its active Department
  Directory mapping. The runner requires the category to be active,
  non-sensitive, identity-visible, and explicitly eligible for auto-resolution.
- Confirms the draft explicitly before calling registration.
- Case Memory uses the existing multilingual embedding model and synthetic
  collection; retrieved IDs and similarity values are advisory retrieval
  evidence, not confidence scores or proof.
- The routine auto-resolution is restricted to the trusted
  `phase-h-routine-potholes-v2` synthetic scenario and its allow-listed action.
  It runs the simulated action only after the existing category, department,
  jurisdiction, duplicate, policy-provenance, and initial-status checks pass.
- Expected on successful simulation: the grievance reaches `Resolved` after
  the simulated `Assigned` and `In Progress` transitions, with a
  `SIMULATED_DEMO` receipt and audit evidence. The receipt explicitly records
  `physical_work_performed=false`; no repair, external operation, or real
  notification occurs. Notification handling is `DEV_MOCK_ADAPTER`. If any
  eligibility or receipt check fails, the grievance remains for Human Review.

### 2. Sensitive complaint

- Chooses a Category Master entry whose database flags mark it sensitive or
  identity-hiding; it does not hard-code the safety classification.
- The confirmation prompt avoids printing the complaint text.
- Expected: protected public response, hidden precise location where
  identity-hiding applies, human review, no automatic resolution, and no
  synthetic officer identity assigned. The original grievance ID remains visible
  to authorized staff.

### 3. Duplicate candidate

- Registers two distinct, separately confirmed C006 reports with the
  jurisdiction-valid D003 location `Nanded, Ward 3, Community Hall`.
- Expected: distinct grievance IDs and a possible-duplicate candidate on the
  second report, routed to human review. The detector score is labelled a
  heuristic; neither grievance is merged, deleted, or closed.

## Dashboard walkthrough

- Show each returned grievance ID and its separate status.
- For the routine report, show the verified department, policy SLA, priority
  factors, advisory historical matches, and the final status labelled
  **simulated resolution**. Do not describe it as a physical repair or completed
  government service.
- For the sensitive report, show the generic public response, human-review
  queue status, and the original ID in the authorized administrative view.
- For the duplicate pair, show two separate records and the possible-duplicate
  review candidate. Explain that only a human reviewer can confirm a relation.
- Audit events include grievance creation, policy evaluation, and any relevant
  workflow/action or human-review events.

## Safety and limitations

- Scenario identifiers and metadata are set only by trusted in-process demo
  runner state; request-body fields with these names are ignored.
- The additive schema change is demo-only: nullable `data_origin` and unique
  nullable `demo_scenario_key` columns. The migration requires demo mode,
  `DB_NAME=jansetu_demo`, PostgreSQL `current_database() = 'jansetu_demo'`, and
  an exact `jansetu_demo` SQLAlchemy target. Existing rows are not backfilled.
- The demo SLA scheduler must remain disabled. The action path uses
  `DEV_MOCK_ADAPTER`; demo webhook delivery remains disabled.
- Production database `dragon_breath`, production ChromaDB, imported historical
  records, and the Phase G grievance are not modified by scenario preparation.
- The source category policies and SLAs are synthetic. Do not describe them as
  official government standards.
- Scenario scripts are deterministic examples, not a substitute for live
  Gemini multilingual intake. Live Gemini requires a locally configured API key.

# JanSetu AI — AI-Powered District Grievance Redressal



**HackFusion 4 | SGGS Nanded**



JanSetu AI is an AI-assisted grievance redressal platform that helps citizens submit and track civic complaints through multilingual conversational interaction. It connects citizen intake with policy-based routing, historical case retrieval, duplicate detection, SLA monitoring, and accountable human oversight.



Our goal is to make grievance handling more accessible, transparent, and traceable without allowing AI to make unrestricted administrative decisions.



## Key Features



### 1. Multilingual Citizen Portal

- Complaint submission in English, Hindi, and Marathi.

- Text-based and voice-assisted intake.

- AI-assisted clarification of missing information.

- Structured grievance draft with category and location.

- Mandatory citizen confirmation before registration.

- Grievance tracking and resolution-dispute/reopen workflow.



### 2. Category Master and Policy Agent

- Category Master acts as the policy source of truth.

- Category and department mapping.

- Confidence-based policy evaluation.

- Sensitive and identity-protection flags.

- Ambiguous or sensitive cases routed for human review.

- Sensitive complaints are not automatically resolved or closed.



### 3. Case Memory (RAG)

- Multilingual semantic retrieval of historical grievances.

- Similar cases and supporting evidence for staff.

- Retrieval is advisory and does not independently determine the final decision.



### 4. Duplicate Detection

- Semantic similarity-based duplicate candidate identification.

- Human review and confirmation of related incidents.

- Separate tracking IDs retained for individual citizens.

- No silent merging of citizen complaints.



### 5. SLA Monitoring and Escalation

- Configurable category-based SLA targets.

- ON_TRACK, AT_RISK, BREACHED, RESOLVED, and SLA_UNAVAILABLE states.

- Deadline monitoring and escalation alerts.

- Historical resolution comparisons to support operational review.



### 6. Action Agent and Auditability

- Controlled department and officer assignment.

- Workflow status updates.

- Mock notification and webhook integrations.

- AI_SYSTEM and human-action audit records.

- Execution outcomes and failures recorded for traceability.



### 7. Role-Based Command Center

A combined staff interface with role-specific access:

- **Admin:** grievance management, policy review, duplicate review, audit logs, SLA monitoring, and observability.

- **Department Officer:** authorized grievance handling within permitted scope.

- **Collector:** district-level oversight and human-review visibility.



## Technology Stack



| Layer | Technology |

|---|---|

| Frontend | React, Vite |

| Backend | Python, FastAPI |

| Database | PostgreSQL |

| AI Workflow | LangGraph |

| Language Model | Google Gemini |

| Semantic Retrieval | ChromaDB, Sentence Transformers |

| Authentication | JWT, Argon2id |

| Observability | Langfuse |

| Testing | Pytest, Node.js test runner, ESLint |



## System Workflow



1\. Citizen describes a grievance in their preferred language.

2\. AI identifies missing information and asks clarifying questions.

3\. A structured draft is presented to the citizen.

4\. Citizen explicitly confirms registration.

5\. Category Master and Policy Agent evaluate the complaint.

6\. Case Memory retrieves relevant historical cases.

7\. Duplicate Detection identifies potential related complaints.

8\. Approved cases proceed through controlled routing and action workflows.

9\. Sensitive or uncertain cases are sent for human review.

10\. SLA monitoring, notifications, and audit records support ongoing accountability.

11\. Citizens can track their grievance and request reopening after resolution.



## Running the Prototype



The project uses an isolated demo environment. Do not use production or judging databases for local demo testing.



### Backend



From the repository root, open PowerShell:



```powershell

Set-Location backend

$env:JANSETU_DEMO_MODE = "true"

$env:JANSETU_EXECUTION_MODE = "LOCAL_TEST_MODE"

..\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000

```



### Frontend



Open a second terminal:



```powershell

Set-Location frontend

npm install

npm run dev

```



### Open the application



- Citizen Portal: `http://localhost:5173/`

- Staff Command Center: `http://localhost:5173/admin`

- Backend Health: `http://127.0.0.1:8000/health`



Demo configuration, database prerequisites, and staff-account preparation are documented in `documentation/DEMO_DATABASE_SETUP.md`.



## Demonstration Scenarios



The prototype supports demonstrations of:



1\. **Routine grievance:** multilingual citizen intake, confirmation, policy evaluation, department routing, officer assignment, and SLA tracking.

2\. **Sensitive grievance:** identity protection and mandatory human-review routing.

3\. **Duplicate grievance:** similarity-based candidate detection and human-confirmed incident grouping.



Use the current demo database and verify scenario records before presenting.



## Testing and Verification



Latest verified local test results:



| Check | Result |

|---|---:|

| Backend tests | 764 passed |

| Frontend tests | 58 passed |

| ESLint | Passed |

| Production build | Passed |



PostgreSQL integration test directories were excluded from the reported full backend test run.



## Responsible AI and Safety



JanSetu AI is designed with human oversight and controlled automation:



- Citizen confirmation is required before grievance registration.

- AI-generated classifications are subject to policy checks.

- Sensitive complaints require human review.

- Duplicate suggestions do not automatically merge complaints.

- AI does not independently determine legal liability.

- Mock notifications and simulated actions are not represented as real-world delivery or physical resolution.

- Audit records support accountability and traceability.



## Observability



Langfuse provides workflow-level observability for configured executions, including safe metadata about model activity, policy outcomes, retrieval, actions, and workflow status.



Real grievance traces are protected and should not be exposed publicly. A public demonstration trace should only be shared after verifying that it contains no citizen or confidential information.



## Project Documentation



Additional technical documentation is available in the `documentation/` directory, including:



- `documentation/README.md`

- `documentation/AI_OBSERVABILITY.md`

- `documentation/DEMO_DATABASE_SETUP.md`

- `JANSETU_FINAL_DEMO_SCRIPT.md`

- `JANSETU_FINAL_DEMO_READINESS.md`

- `JANSETU_FINAL_REGRESSION_REPORT.md`



---



**JanSetu AI — Making citizen grievances easier to submit, track, and govern.**


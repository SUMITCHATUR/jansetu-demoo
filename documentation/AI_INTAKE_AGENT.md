# JanSetu AI — Intake Agent Technical Specification

## Overview
The AI Intake Agent (`ai-agents/intake_agent/`) uses **LangGraph** (`StateGraph`) and the official **`google-genai`** SDK to extract structured grievance data from natural-language complaints in **Marathi**, **Hindi** (including Romanized Hindi), and **English**.

## Model Configuration (`backend/.env`)

- **Originally Proposed Model (HackFusion 4 PPT):** `gemini-3.8-flash`
- **Currently Tested Operational Model:** `gemini-3.5-flash-lite`

Current operational environment configuration:
```env
GEMINI_MODEL=gemini-3.5-flash-lite
GEMINI_USE_STREAMING=true
GEMINI_USE_RESPONSE_SCHEMA=false
GEMINI_TIMEOUT_SECONDS=60
GEMINI_MAX_ATTEMPTS=3
```

Switch back to `gemini-3.8-flash` anytime by updating `GEMINI_MODEL=gemini-3.8-flash` in `backend/.env` and restarting the FastAPI server.

## LangGraph Workflow (`POST /ai/intake`)

1. **`prepare_context`**: Resolves `session_id`, loads or accepts `conversation_history`, and adds the active Category Master IDs, categories, and subcategories to the extraction context.
2. **`extract_with_gemini`**: Invokes `GeminiIntakeClient` (`generate_content_stream` when `GEMINI_USE_STREAMING=true`), captures TTFT, total latency, `response_id`, `usage_metadata`, and `Server-Timing`, and validates output strictly against `GeminiIntakeExtraction` (Pydantic).
3. **`validate_business_rules`**:
   - Never invents missing locations (normalizes placeholders such as `"Unknown"` or `"N/A"` to `null`).
   - Requests focused clarification in the citizen's detected language when `problem` or `location` is missing.
   - Preserves original complaint wording across multi-turn conversations.
   - Accepts exact active Category Master IDs or subcategories; if a tentative suggestion is not recognized, complaint evidence may resolve only to active master entries.
   - Requests clarification when a broad active category maps to multiple subcategories. Unmatched categories remain unassigned for Human Policy Review.
   - Never invents category aliases or assigns a department; `department_assigned` remains `null`.
   - Flags sensitive complaints (`is_sensitive=true`) for Human Policy Review without rejecting them.
   - **Never writes to PostgreSQL** or registers a grievance before explicit citizen confirmation via `POST /grievances`.

## Retry & Error Policy
- **Transient Errors (`429`, `503`, `504`, `httpx2.TimeoutException`):** Bounded exponential backoff up to `GEMINI_MAX_ATTEMPTS` within `GEMINI_TIMEOUT_SECONDS`, honoring HTTP `Retry-After` headers when present.
- **Configuration / Auth Errors (`401`, `403`, missing `GEMINI_API_KEY`):** Fail immediately with `503` (zero retries).
- **Partial / Invalid JSON Output:** Rejected immediately with `502` (`AIUpstreamError`); never used for complaint registration.

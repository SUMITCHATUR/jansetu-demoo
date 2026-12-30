# JanSetu AI — Official Datasets Directory

No official organizer Grievance Category Master dataset has been placed in this directory yet.
The official organizer Department Directory has not been provided or imported either.

## Supported Formats
- **CSV** (`.csv`) with UTF-8 encoding
- **JSON** (`.json`) array of category objects or `{ "records": [...] }`

## Expected Canonical Fields (Configurable via `field_mapping` at import time)
- `category_id` (required, unique within dataset, e.g., `CAT001`)
- `category` (required, e.g., `Water Supply`)
- `subcategory` (optional)
- `department_id` (optional, e.g., `DEP001`)
- `department` (required, e.g., `Water Department`)
- `jurisdiction` (optional; list or comma-separated areas/wards, or omitted/empty for district-wide)
- `sla_days` (required integer > 0)
- `sensitive` (optional boolean, defaults to `false`)
- `identity_hiding_required` (optional boolean, defaults to `false`)
- `default_officer` (optional)
- `keywords` (optional; list or comma-separated aliases)

## Importing Official Master Data
Use the protected admin endpoint `POST /admin/policy/master/import` with your `X-Admin-Key` header.
Never use synthetic test fixtures as official organizer master data in production.

## Importing the Department Directory
Use the protected admin endpoint `POST /admin/directory/import` with your `X-Admin-Key` header.
Directory records require official `officer_id`, `officer_name`, and `department` values; use
`department_id` and `jurisdiction` when those are included in the official source. Automatic
department routing remains in human review unless the Category Master mapping is verified against
an active Department Directory entry for the grievance location. Never use synthetic test fixtures
as official organizer directory data in production.

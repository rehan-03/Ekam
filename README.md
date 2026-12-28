# Ekam Build Sprint

`/connect` discovers readable PostgreSQL tables, typed columns, and keys.
`/chat` uses column names, types, and relationships to recognize common
retail, rental, transport, and municipal service schemas. It queries live stock,
prices, locations, orders, bookings, schedules, capacity, fares, and policies. Explicit
booking requests require a confirmed booking permission as well as stock.
Follow-ups are scoped to the database and session. Unsupported or unresolved
requests get a handoff.

For municipal services, the API uses foreign keys to link collection schedules
to areas and fees to both materials and sites. It compares fees only when the
currency and billing unit agree. It can also look up handling instructions,
curbside eligibility, service request status, and scheduled visits. Discovery
uses English naming conventions. Ambiguous relationships or missing fields
can prevent an answer. Service directory lookups are limited to 500 records
per query and hand off if the result would be incomplete.

For named records, the API looks for combinations of typed fields such as a
title and creator, a start time and capacity, or a due date and renewal limit.
It matches names in PostgreSQL before limiting results. It follows foreign
keys for per-location counts and venues, checks lending restrictions, and
computes remaining capacity or renewals from recorded limits and usage.
A pending hold requires a matching policy to establish that it blocks renewal.
Follow-ups retrieve current values using the previous record's key.

The calculation engine discovers units in numeric column names, daily readings
linked by foreign keys, rate plans, and invoice balances. Ask about a record
using an alphanumeric code or a numeric key prefixed with #. Dated queries
accept ISO dates and English day-month-year dates. Totals, averages, minima,
maxima and differences require one non-null reading per day for the selected
metric over an inclusive range of up to 366 days. A calculated charge or
credit requires compatible units and a policy describing multiplication by
a unit rate. Ambiguous or unsupported calculations get a handoff.

## Optional hybrid planner

For hosted planning, set `EKAM_AI_MODEL=gemini-3.1-flash-lite` and provide
`GEMINI_API_KEY` in the API process environment. For local runs, keep the
key in the ignored `.env` file and load it into the process with your usual
secret loader. Flask CLI can load `.env` when `python-dotenv` is installed.
Gemini receives the question, prior question for follow-ups, and limited schema
metadata including policy topic labels. Database credentials, policy text and
query results stay in the API process. Enable hosted planning only for sources
whose data-sharing policy permits those inputs. Keep the API key out of Git,
logs and container images. Gemini uses a bounded response deadline and the
existing engine handles queries when a hosted plan is unavailable.

Run Ollama on the API host with an installed local instruction model. In the
PowerShell session that starts Flask, set the model name before connecting.

```powershell
$env:EKAM_AI_MODEL = 'qwen2.5:3b'
```

Leave this variable unset to use the original engine alone. The local model
must be available at 127.0.0.1 port 11434 in the API's network namespace.
The Docker image does not bundle model weights. A remote deployment will
need its own inference service. EKAM_OLLAMA_GPU_LAYERS optionally overrides
Ollama's automatic GPU selection.

For unfamiliar schemas the model chooses fields from a menu built from
PostgreSQL metadata. The planner matches record labels, limits joins to
foreign keys and compiles a restricted set of typed operations to SQL.
Only the application generates SQL and formats results. The model sees the
question, relevant prior question, field names and short policy topics.
No database credentials or SQL result rows go to the model. Questions
and topics can contain sensitive text. Use a local model and restrict the
database role to customer-facing data. Field filtering cannot enforce
application-specific access permissions.

The original engine handles recognized specialist schemas first and serves
as fallback when a general plan is rejected or the model is unavailable.
Requests for human help bypass model inference. Model calls have a 14-second
socket timeout. Concurrent requests can queue on the inference host.
Ambiguous joins, missing keys, unsupported calculations and larger schemas
can cause handoffs. The planner currently limits discovery for model prompts
to 120 candidate fields, 22 label-bearing relations and five policy tables.

## Run locally

Use Python 3.11+ and PostgreSQL. Create an empty practice database and run
these commands from the project folder in PowerShell. Use a PostgreSQL URL for
your database and replace the sprint pack path with the supplied folder.

```powershell
python -m pip install -r requirements.txt
$practiceUrl = 'postgresql://postgres@127.0.0.1:55432/grihasta_practice'
python load_practice.py --pack 'C:\path\to\sprint-pack' --db-url $practiceUrl
python -m flask --app ekam.app run --host 127.0.0.1 --port 8000
```

If `psql` is outside your PATH, pass its full filename with `--psql` when loading.
Use a separate read-only connection URL when calling the API.

## Try it

```powershell
$base = 'http://127.0.0.1:8000'
$readerUrl = 'postgresql://ekam_reader@127.0.0.1:55432/grihasta_practice'
$body = @{ db_url = $readerUrl } | ConvertTo-Json
$source = Invoke-RestMethod "$base/connect" -Method Post -ContentType 'application/json' -Body $body
foreach ($message in @(
  'Is the OrthoPlus mattress queen size available at Whitefield?',
  'Which other stores have it?'
)) {
  $body = @{ source_id = $source.source_id; session_id = 's04'; message = $message } | ConvertTo-Json
  Invoke-RestMethod "$base/chat" -Method Post -ContentType 'application/json' -Body $body
}
```

To replay the supplied 30 practice turns against the running API, use the
following command. It checks answer facts and handoffs in session order.

```powershell
python tests/practice_eval.py --base-url $base --db-url $readerUrl --examples 'C:\path\to\sprint-pack\practice_examples.json'
```

For the stock integration tests, set `EKAM_TEST_DB_URL` to `$readerUrl` and run
`python -m unittest discover -s tests -v`.
For the calculation integration tests, set `EKAM_CALC_TEST_DB_URL` to a separate
empty test database with permission to create a schema. Those tests create
distribution tables in a transaction and roll it back when they finish.

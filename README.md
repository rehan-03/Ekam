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

# Ekam Build Sprint

`/connect` discovers readable PostgreSQL tables, typed columns, and keys.
`/chat` uses column names, types, and relationships to recognize common
retail and rental schemas. It queries live stock, catalog prices and variants,
locations, order and booking details, warranties, and policies. Explicit
booking requests require a confirmed booking permission as well as stock.
Follow-ups are scoped to the database and session. Unsupported or unresolved
requests get a handoff.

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

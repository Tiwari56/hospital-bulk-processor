# Hospital Bulk Processing API

[![CI](https://github.com/Tiwari56/hospital-bulk-processor/actions/workflows/ci.yml/badge.svg)](https://github.com/Tiwari56/hospital-bulk-processor/actions/workflows/ci.yml)

A FastAPI service that takes a CSV of up to 20 hospitals, creates each one through the given
[Hospital Directory API](https://hospital-directory.onrender.com/docs) under one batch ID, and
activates the batch only once every hospital exists.

- **Live:** https://hospital-bulk-processor-6k6z.onrender.com (interactive docs at
  [`/docs`](https://hospital-bulk-processor-6k6z.onrender.com/docs))
- **Speed:** 20 hospitals in about 6 s against the real API, where one call at a time takes
  about 110 s (each upstream create takes about 5.4 s).

> The service runs on Render's free plan, which sleeps after 15 minutes without traffic. The
> first request after that takes about a minute while it wakes up. The Hospital Directory API
> (also on Render) may need the same.

## Try it

```bash
BASE=https://hospital-bulk-processor-6k6z.onrender.com
curl -O https://raw.githubusercontent.com/Tiwari56/hospital-bulk-processor/main/samples/hospitals_valid.csv

# Check a file without creating anything
curl -F file=@hospitals_valid.csv $BASE/hospitals/bulk/validate

# Upload and wait for the result
curl -F file=@hospitals_valid.csv $BASE/hospitals/bulk

# Or return at once and poll for progress
curl -F file=@hospitals_valid.csv "$BASE/hospitals/bulk?mode=async"   # 202 + status_url
curl $BASE/hospitals/bulk/<batch_id>

# Retry the failed rows of an upload, or remove the whole upload
curl -X POST $BASE/hospitals/bulk/<batch_id>/resume
curl -X DELETE $BASE/hospitals/bulk/<batch_id>
```

`samples/` also has an invalid file (all problems reported at once), a 20-row file and a
21-row file (rejected).

## Endpoints

| Method | Path | What it does |
|---|---|---|
| `POST` | `/hospitals/bulk` | Upload a CSV (`multipart/form-data`, field `file`). `200` with the result, or `202` with `?mode=async`. `422` if the CSV is invalid; nothing is created then. |
| `POST` | `/hospitals/bulk/validate` | Run every check without creating anything. |
| `GET` | `/hospitals/bulk/{batch_id}` | Progress while running, then the final result (same shape as the upload response). |
| `POST` | `/hospitals/bulk/{batch_id}/resume` | Retry the failed rows, then activate. `409` if the upload is completed, rolled back or still running. |
| `DELETE` | `/hospitals/bulk/{batch_id}` | Roll back: delete every hospital of the batch. Safe to repeat. |
| `GET` | `/health` | Liveness check for Render and Docker. |

### Response

The fields of the brief, plus `status`, a per-row `error`, and `warnings`:

```json
{
  "batch_id": "81a0fa90-550e-49e0-9f1f-cf42478849ff",
  "status": "completed",
  "total_hospitals": 20,
  "processed_hospitals": 20,
  "failed_hospitals": 0,
  "processing_time_seconds": 6.25,
  "batch_activated": true,
  "hospitals": [
    {"row": 1, "hospital_id": 101, "name": "General Hospital", "status": "created_and_activated", "error": null}
  ],
  "error": null,
  "warnings": []
}
```

| `status` | Meaning | Next step |
|---|---|---|
| `processing` | Running (async mode or resume) | Poll |
| `completed` | All created and the batch activated | – |
| `partially_failed` | Some rows failed; nothing activated | Resume or roll back |
| `failed` | No row created, or an internal error | Resume or roll back |
| `activation_failed` | All rows created, the activate call failed | Resume (activates only) |
| `rolled_back` | The batch was deleted upstream | Upload again |

A valid CSV always gets `200`, even when rows fail: the request worked, and `status` says how
processing went. Each row is `pending`, `created`, `created_and_activated`, `failed` or
`rolled_back`.

## How it works

```mermaid
sequenceDiagram
    participant C as Client
    participant B as Bulk API
    participant D as Hospital Directory API
    C->>B: POST /hospitals/bulk (CSV)
    B->>B: validate every row (422 on any error)
    B->>B: new batch ID (UUID)
    par up to 20 at once
        B->>D: POST /hospitals/ (row 1, batch ID)
    and
        B->>D: POST /hospitals/ (row n, batch ID)
    end
    opt a create timed out
        B->>D: GET /hospitals/batch/{id}: was it created anyway?
    end
    alt every row exists
        B->>D: PATCH /hospitals/batch/{id}/activate
        B-->>C: 200 completed
    else some rows failed
        B-->>C: 200 partially_failed (nothing activated; resume or roll back)
    end
```

### Design decisions

**Validate everything before calling the upstream API.** The CSV parser
(`app/services/csv_parser.py`) is pure and reports every problem in one pass, with row and
line numbers:
- columns in any order, and the header row is optional;
- name and address required, length limits enforced;
- a UTF-8 BOM (from Excel) is accepted;
- at most 20 rows;
- duplicate rows are a warning, not an error.

A file that fails costs no upstream calls and leaves nothing to clean up.

**Create rows in parallel, within limits.** Upstream creates are slow (~5.4 s) but run fine in
parallel, so all rows of an upload go out at once. Two limits apply:
- 20 calls in flight per upload (`JOB_CONCURRENCY`);
- 50 across all uploads together (`GLOBAL_CONCURRENCY`).

The second limit stops many simultaneous uploads from overwhelming the shared API. One
`httpx.AsyncClient` is shared by the whole app, so connections are reused.

**Activate only when every row exists.** The brief activates "once all hospitals are created
successfully". If any row fails, the batch stays inactive, so the public directory never shows
part of an upload. The `activated_count` the API returns is checked against the rows created,
and a mismatch becomes a warning.

**Retry only what is safe to retry.** The policy is in `app/clients/directory.py`:
- **Retried:** connection failures and 429/502/503/504, up to 3 attempts with exponential
  backoff and jitter (`Retry-After` is honoured, capped at 10 s).
- **Not retried:** other 4xx, because the request itself is wrong.
- **A create that timed out or got a 500 is never retried blindly:** the hospital may already
  exist. The row is marked "maybe created", and the batch is listed to check before the row
  counts as failed.

Hospitals are matched by name, address and phone. Each hospital found is claimed by one row
only, so two identical rows still need two hospitals. Activate, list and delete are idempotent
and retried normally.

**Resume is the same workflow run again.** A job remembers each row's state. Running it again:
1. keeps created rows;
2. first looks up rows that might have been created;
3. retries the rest;
4. activates.

Tested against the real API, with timeouts forced: all 5 creates timed out but completed
upstream. The resume found all 5 in the batch, created no duplicates, and activated.

**Async mode and polling.** `?mode=async` validates, stores the job, starts it as a background
task and returns `202` with `status_url` (also in `Location`). Rows update in place, so
`GET /hospitals/bulk/{batch_id}` shows live progress. On shutdown, running jobs get 20 s to
finish; Render allows 30 s after the stop signal.

**In-memory job store, behind an interface.** The brief allows in-memory storage. Jobs live in
`InMemoryJobStore` (`app/services/jobs.py`):
- it is bounded, dropping the oldest finished job first;
- it is lost on restart, and the 404 message says so.

The service therefore runs one worker. Every handler is async, so one worker serves many
uploads at once; the bottleneck is the upstream API, not CPU. To scale out:
- implement `JobStore` on Redis or a database table;
- run background jobs on a queue (e.g. arq or Celery) instead of in-process tasks.

The endpoints would not change.

**Observability.** Logs are JSON lines:
- one line per request, with method, path, status and duration;
- every request has an ID (the caller's `X-Request-ID`, or a new one), returned in the response
  and attached to every log line, background job logs included;
- upstream retries and job outcomes are logged with the batch ID.

## Run locally

Requires [uv](https://docs.astral.sh/uv/), which installs Python 3.12 for you, or Docker.

```bash
make install     # dependencies
make run         # http://localhost:8000, docs at /docs
make ci          # ruff, mypy --strict, tests with coverage (what CI runs)
make test-live   # end-to-end against the real Hospital Directory API (creates, then deletes)
```

With Docker:

```bash
docker compose up --build   # http://localhost:8000
```

## Tests

121 tests run in about 3 s with 99% coverage.
- **The upstream API is replaced:** by `respx` for the HTTP client tests, and by an in-memory
  fake (`tests/fakes.py`) everywhere else. The fake can reject rows, time out, lose a response
  after creating the hospital, fail activation or deletion, and record the peak number of calls
  in flight.
- **`tests/unit`:**
  - CSV parsing edge cases;
  - the retry policy, case by case;
  - the processor: parallelism, both limits, failures, duplicate-safe recovery, resume,
    rollback;
  - the job store, logging.
- **`tests/api`:** every endpoint and status code through FastAPI's test client.
- **`tests/live`** (`make test-live`): create, activate, poll and roll back against the real
  API, cleaning up after itself.

GitHub Actions runs `make ci`, builds the Docker image and checks `/health` on every push.

## Configuration

Environment variables (see `app/config.py`):

| Variable | Default | Meaning |
|---|---|---|
| `UPSTREAM_BASE_URL` | `https://hospital-directory.onrender.com` | Hospital Directory API |
| `MAX_ROWS` | `20` | Hospitals per CSV |
| `MAX_UPLOAD_BYTES` | `65536` | Upload size limit |
| `JOB_CONCURRENCY` | `20` | Create calls in flight per upload |
| `GLOBAL_CONCURRENCY` | `50` | Upstream calls in flight across all uploads |
| `CONNECT_TIMEOUT_SECONDS` | `5` | Upstream connect timeout |
| `READ_TIMEOUT_SECONDS` | `30` | Upstream read timeout |
| `MAX_ATTEMPTS` | `3` | Tries per upstream call on transient errors |
| `BACKOFF_BASE_SECONDS` | `0.5` | First retry delay (doubles each time) |
| `MAX_STORED_JOBS` | `1000` | Uploads kept in memory |
| `SHUTDOWN_GRACE_SECONDS` | `20` | Time running jobs get to finish on shutdown |
| `LOG_LEVEL` | `INFO` | Log level |

## Project layout

```
app/
  main.py               app factory, lifespan (shared client, job store, runner)
  config.py             settings from environment variables
  logs.py               JSON log formatter, request ID context
  schemas.py            response models
  api/                  routes (bulk, health), dependencies, request-logging middleware
  clients/directory.py  Hospital Directory client: timeouts, retries, global limit
  services/
    csv_parser.py       CSV validation (pure, no I/O)
    processor.py        the workflow: parallel create, recovery, activation, rollback
    jobs.py             job store and background runner
tests/                  unit, api and live tests; in-memory fake of the upstream API
samples/                example CSV files
```

## Limits and next steps

- Jobs are lost on restart, and one worker only, as described above.
- There is no authentication, because the brief does not ask for any. A real deployment would
  add an API key or OAuth, and per-client rate limits.
- Progress is by polling. A WebSocket or server-sent events endpoint could push the same
  `BulkResult` on each change.

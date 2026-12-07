# Hospital Bulk Processing API

A FastAPI service that takes a CSV of up to 20 hospitals, creates each one through the
[Hospital Directory API](https://hospital-directory.onrender.com/docs) under a single batch ID,
and activates the batch only once every row has been created.

> Work in progress. Full design notes, API reference and examples are added as the build progresses.

## Run locally

Requires [uv](https://docs.astral.sh/uv/) (it installs Python 3.12 for you) or Docker.

```bash
make install   # dependencies
make run       # http://localhost:8000, interactive docs at /docs
make ci        # lint, type check, tests
```

With Docker:

```bash
docker compose up --build   # http://localhost:8000
```

## Configuration

All settings are environment variables (see `app/config.py`):

| Variable | Default | Meaning |
|---|---|---|
| `UPSTREAM_BASE_URL` | `https://hospital-directory.onrender.com` | Hospital Directory API |
| `MAX_ROWS` | `20` | Maximum hospitals per CSV |
| `JOB_CONCURRENCY` | `20` | Create calls in flight per upload |
| `GLOBAL_CONCURRENCY` | `50` | Create calls in flight across all uploads |
| `READ_TIMEOUT_SECONDS` | `30` | Upstream read timeout |
| `MAX_ATTEMPTS` | `3` | Tries per upstream call on transient errors |

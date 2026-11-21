# Ledger (Phase 1): double-entry ledger service

FastAPI + PostgreSQL. Moves money between accounts without losing or duplicating it,
even under concurrent and retried requests. Phase 2 adds AML monitoring on top.

## Run
```bash
docker compose up -d                      # Postgres on host port 5433, schema auto-loaded
python -m venv .venv
source .venv/bin/activate                 # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --reload             # http://localhost:8000/docs
pytest -q                                 # needs the DB running
```

Default DB URL: `postgresql://ledger:ledger@localhost:5433/ledger`.
Override with the `DATABASE_URL` environment variable
(PowerShell: `$env:DATABASE_URL="postgresql://user:pass@localhost:5432/ledger"`).

## Troubleshooting
- **"password authentication failed for user ledger"**: you are talking to a different Postgres
  than the Docker one (usually a local install on port 5432). Use the 5433 default, or set
  `DATABASE_URL` to your own server. Check what owns a port: `netstat -ano | findstr :5432`.
- **Schema or password changed after first start**: the init script only runs on an empty
  volume. Reset with `docker compose down -v && docker compose up -d`.
- **`ModuleNotFoundError: app`**: run `pytest` from the project root (`pytest.ini` sets the path).

## API
| Method | Path | Notes |
|---|---|---|
| GET | / | service info |
| POST | /accounts | `{owner_name, currency}` |
| GET | /accounts/{id} | balance in minor units (paise) |
| POST | /accounts/{id}/deposit | header `Idempotency-Key`, `{amount_minor}` |
| POST | /transfers | header `Idempotency-Key`, `{from_account_id, to_account_id, amount_minor}` |
| GET | /health/invariants | entries sum to 0, balances match entries |

201 = new transfer, 200 = replay of an earlier request, 409 = key reused with a different body,
422 = insufficient funds / bad input, 404 = unknown account.

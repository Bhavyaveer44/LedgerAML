# Ledger + AML monitoring

FastAPI + PostgreSQL. Moves money between accounts without losing or duplicating it,
even under concurrent and retried requests. A transactional outbox feeds an AML worker that
scores transfers with explainable rules and raises alerts for human review.

## Run
```bash
docker compose up -d                      # Postgres on host port 5433, schema auto-loaded
python -m venv .venv
source .venv/bin/activate                 # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --reload             # http://localhost:8000/docs
python -m app.worker                      # 2nd terminal: AML worker (or call POST /aml/run-once)
```

## Tests
Need the DB running (`docker compose up -d`). Run from the project root.
```bash
pytest -q                      # everything
pytest tests/test_ledger.py    # double-entry, idempotency, concurrent transfers
pytest tests/test_aml.py       # outbox, AML rules, alerts and review
pytest tests/test_sim.py       # small synthetic run end to end
```

**Existing database?** Apply the newer schema files once, in order (or `docker compose down -v` to reset):
```powershell
Get-Content schema_phase2.sql | docker compose exec -T db psql -U ledger -d ledger
Get-Content schema_phase4.sql | docker compose exec -T db psql -U ledger -d ledger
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
| POST | /accounts | `{owner_name, currency, segment: personal/business}` |
| GET | /accounts/{id} | balance in minor units (paise) |
| POST | /accounts/{id}/deposit | header `Idempotency-Key`, `{amount_minor}` |
| POST | /transfers | header `Idempotency-Key`, `{from_account_id, to_account_id, amount_minor}` |
| GET | /health/invariants | entries sum to 0, balances match entries |
| POST | /aml/run-once | dev helper: process pending outbox events now |
| GET | /alerts | `?status=open&account_id=...`; each alert lists its reasons |
| GET | /alerts/{id} | alert plus the transfer behind it |
| POST | /alerts/{id}/review | `{disposition: cleared/escalated, note}`; 409 if already reviewed |

## Simulation and benchmark
```bash
python -m sim.run --seed 42 [--json report.json]   # v1 vs v2 rules on the SAME synthetic data: recall / precision
python -m sim.bench --threads 16 --seconds 10 --accounts 50   # throughput, latency, deadlocks, drift check
```
`sim.run` pushes ~1,800 synthetic transfers (two weeks of simulated time) through the real ledger,
runs the AML worker, and compares alerts with ground truth. Everything is fake data.
`sim.bench` hammers the ledger with parallel transfers and verifies the invariants afterwards
(try `--accounts 2` to see row-lock contention).

## AML rules (ruleset v2; thresholds are illustrative, see `app/aml.py`)
| Rule | Fires when (personal / business) | Weight |
|---|---|---|
| LARGE_TRANSFER | amount >= Rs 50,000 / Rs 5,00,000 | 30 |
| VELOCITY | 5+ / 50+ transfers (or deposits) in 24h | 25 |
| STRUCTURING | 3+ amounts in the band just under the limit in 24h | 60 |
| SPLIT_PAYMENTS | 4+ / 50+ payments in 24h, each under the limit, adding up to the limit | 35 |
| PASS_THROUGH | received >= Rs 10,000 / Rs 1,00,000 from others, sent 90%+ out within 30 min | 50 |

An alert is raised when the weights add up to 50 or more. Ruleset `v1` (Phase 2 behaviour) is kept so
any version can be replayed on the same data; each alert records which version raised it.

201 = new transfer, 200 = replay of an earlier request, 409 = key reused with a different body,
422 = insufficient funds / bad input, 404 = unknown account.

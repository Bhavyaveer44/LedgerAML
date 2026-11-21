import os

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

DSN = os.getenv("DATABASE_URL", "postgresql://ledger:ledger@localhost:5433/ledger")

# A pool reuses a fixed number of DB connections instead of opening one per request.
# max_size also caps how much work hits Postgres at once.
pool = ConnectionPool(
    DSN,
    min_size=2,
    max_size=20,
    kwargs={"row_factory": dict_row},
    open=False,  # opened/closed by the app lifespan (or test fixture)
)

import pytest

from app.db import pool


@pytest.fixture(scope="session", autouse=True)
def _pool():
    pool.open()
    yield
    pool.close()

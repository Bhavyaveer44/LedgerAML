from contextlib import asynccontextmanager
from typing import Annotated
from uuid import UUID

from fastapi import FastAPI, Header, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from . import ledger
from .db import pool


@asynccontextmanager
async def lifespan(app: FastAPI):
    pool.open()
    yield
    pool.close()


app = FastAPI(title="Ledger", lifespan=lifespan)


@app.exception_handler(ledger.LedgerError)
def ledger_error_handler(_, exc: ledger.LedgerError):
    return JSONResponse(
        status_code=exc.status_code, content={"error": exc.code, "detail": str(exc)}
    )


IdemKey = Annotated[str, Header(min_length=8, max_length=128)]  # "Idempotency-Key" header


class AccountIn(BaseModel):
    owner_name: str = Field(min_length=1, max_length=100)
    currency: str = Field(default="INR", pattern=r"^[A-Z]{3}$")


class TransferIn(BaseModel):
    from_account_id: UUID
    to_account_id: UUID
    amount_minor: int = Field(gt=0)  # paise, never floats


class DepositIn(BaseModel):
    amount_minor: int = Field(gt=0)


@app.get("/", include_in_schema=False)
def root():
    return {"service": "ledger", "docs": "/docs", "invariants": "/health/invariants"}


# Plain `def` (not async): FastAPI runs these in a thread pool, so the blocking
# DB calls never freeze the server's event loop.
@app.post("/accounts", status_code=201)
def create_account(body: AccountIn):
    return ledger.create_account(body.owner_name, body.currency)


@app.get("/accounts/{account_id}")
def get_account(account_id: UUID):
    return ledger.get_account(account_id)


@app.post("/accounts/{account_id}/deposit")
def deposit(account_id: UUID, body: DepositIn, response: Response, idempotency_key: IdemKey):
    result = ledger.deposit(idempotency_key, account_id, body.amount_minor)
    response.status_code = 200 if result["replayed"] else 201
    return result


@app.post("/transfers")
def create_transfer(body: TransferIn, response: Response, idempotency_key: IdemKey):
    result = ledger.transfer(
        idempotency_key, body.from_account_id, body.to_account_id, body.amount_minor
    )
    response.status_code = 200 if result["replayed"] else 201
    return result


@app.get("/health/invariants")
def invariants():
    return ledger.check_invariants()

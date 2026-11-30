from __future__ import annotations

import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.v1 import router as v1_router
from app.config import APP_VERSION
from app.db import get_db

_COORD_QUERY_RE = re.compile(r"([?&](?:lat|lng)=)[^&\s\"']+", re.IGNORECASE)


def redact_coord_query(value: str) -> str:
    return _COORD_QUERY_RE.sub(r"\1[REDACTED]", value)


class RedactingAccessLogFilter(logging.Filter):
    """Scrub any accidental lat/lng query parameters from access logs (SPEC Section 1 privacy rule)."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str) and ("lat=" in record.msg or "lng=" in record.msg):
            record.msg = redact_coord_query(record.msg)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(
                    redact_coord_query(arg) if isinstance(arg, str) else arg for arg in record.args
                )
            elif isinstance(record.args, dict):
                record.args = {
                    k: (redact_coord_query(v) if isinstance(v, str) else v)
                    for k, v in record.args.items()
                }
        return True


def install_access_log_redaction() -> None:
    access_logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, RedactingAccessLogFilter) for f in access_logger.filters):
        access_logger.addFilter(RedactingAccessLogFilter())


install_access_log_redaction()


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    install_access_log_redaction()
    yield


app = FastAPI(
    title="Israeli Supermarket Price Comparison API",
    version=APP_VERSION,
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(v1_router)


@app.get("/health")
def health(db: Session = Depends(get_db)) -> dict[str, str]:
    try:
        db.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail="Database unavailable") from exc
    return {"status": "ok"}

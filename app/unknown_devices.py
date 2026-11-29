"""Read-only feed of devices that registered with a serial missing from inventory.

An inventory-side tool (for example a NetBox custom script) reads this feed and lets an
operator assign a reported serial to an inventory device. The controller never writes
to inventory. Reported values are device-supplied and schema-validated, not trusted.
"""

import hmac

from fastapi import APIRouter, HTTPException, Request
from fastapi.security import HTTPBearer
from sqlalchemy import exists, func, select
from sqlalchemy.orm import Session

from app.persistence.models import Attempt, RegistrationFailure

router = APIRouter()
bearer = HTTPBearer(auto_error=False)
LIMIT = 200


def require_feed_token(request: Request):
    token = request.app.state.config.unknown_devices_token
    if not token:
        raise HTTPException(404, "Unknown-device feed is not configured")
    source = request.client.host if request.client else "unknown"
    request.app.state.repository.rate_limit("unknown-devices:" + source, 30)
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer" or not hmac.compare_digest(
        value.strip().encode(), token.get_secret_value().encode()
    ):
        raise HTTPException(401, "Invalid token")


@router.get("/api/v1/unknown-devices")
def unknown_devices(request: Request):
    require_feed_token(request)
    failure = RegistrationFailure
    # A failure older than any attempt for that serial is stale: the serial was later
    # found in inventory. Reset archives attempt.serial, so match the saved observation.
    superseded = exists().where(
        Attempt.observed["serial_number"].as_string() == failure.serial,
        Attempt.created_at >= failure.created_at,
    )
    summary = (
        select(
            failure.serial,
            func.min(failure.created_at).label("first_seen"),
            func.max(failure.created_at).label("last_seen"),
            func.count().label("count"),
        )
        .where(failure.code == "serial_not_found", ~superseded)
        .group_by(failure.serial)
        .order_by(func.max(failure.created_at).desc(), failure.serial)
        .limit(LIMIT)
    )
    with Session(request.app.state.db) as session:
        rows = session.execute(summary).all()
        latest = {}
        if rows:
            for f in session.scalars(
                select(failure)
                .where(
                    failure.code == "serial_not_found",
                    ~superseded,
                    failure.serial.in_([r.serial for r in rows]),
                )
                .order_by(failure.created_at, failure.id)
            ):
                latest[f.serial] = f
    devices = [
        {
            "serial": r.serial,
            "vendor": latest[r.serial].vendor,
            "platform": latest[r.serial].platform,
            "model": latest[r.serial].model,
            "first_seen": r.first_seen,
            "last_seen": r.last_seen,
            "count": r.count,
        }
        for r in rows
    ]
    return {"devices": devices}

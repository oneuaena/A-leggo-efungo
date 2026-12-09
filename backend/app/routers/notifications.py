"""Loopback-only notification target administration."""

from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.db import session as open_session
from app.models_notifications import NotificationTarget
from app.routers.device_pairing import _require_loopback_owner
from app.services.connectors_runtime import ConnectorRuntimeError
from app.services.notifications import (
    MAX_ATTEMPTS,
    list_deliveries,
    retry_delivery,
    save_target,
    send_test,
)
from sqlmodel import select

router = APIRouter(prefix="/api/notifications", tags=["notifications"])
Provider = Literal["webhook", "bark", "ntfy", "smtp"]


class TargetWrite(BaseModel):
    enabled: bool = False
    url: str = Field(default="", max_length=3000)
    smtp_host: str = Field(default="", max_length=253)
    smtp_port: Literal[465, 587] = 465
    sender: str = Field(default="", max_length=254)
    recipient: str = Field(default="", max_length=254)
    username: str = Field(default="", max_length=300)
    token: str = Field(default="", max_length=2000)


@router.get("")
def get_targets(request: Request) -> dict:
    _require_loopback_owner(request)
    with open_session() as db:
        return {"targets": [{"provider": row.provider, "enabled": row.enabled}
                            for row in db.exec(select(NotificationTarget))],
                "max_attempts": MAX_ATTEMPTS}


@router.put("/{provider}")
def configure(provider: Provider, body: TargetWrite, request: Request) -> dict:
    _require_loopback_owner(request)
    with open_session() as db:
        try:
            return save_target(db, provider, body.model_dump(exclude={"enabled"}), body.enabled)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except ConnectorRuntimeError as exc:
            raise HTTPException(exc.status_code, exc.message) from exc


@router.delete("/{provider}")
def disable(provider: Provider, request: Request) -> dict:
    _require_loopback_owner(request)
    with open_session() as db:
        row = db.get(NotificationTarget, provider)
        if row is not None:
            db.delete(row)
            db.commit()
    return {"provider": provider, "enabled": False}


@router.post("/{provider}/test")
def test_target(provider: Provider, request: Request) -> dict:
    """Send one probe message so the owner can confirm delivery really works."""
    _require_loopback_owner(request)
    try:
        return send_test(provider)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/deliveries")
def deliveries(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
    provider: str | None = None,
    status: str | None = None,
) -> dict:
    """Recent delivery attempts with their retry eligibility."""
    _require_loopback_owner(request)
    return {"deliveries": list_deliveries(limit, provider=provider, status=status)}


@router.post("/deliveries/{delivery_id}/retry")
def retry(delivery_id: str, request: Request) -> dict:
    _require_loopback_owner(request)
    try:
        return retry_delivery(delivery_id)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc

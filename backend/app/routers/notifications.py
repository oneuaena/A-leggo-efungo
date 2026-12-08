"""Loopback-only notification target administration."""

from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field
from sqlmodel import select

from app.db import session as open_session
from app.models_notifications import NotificationTarget
from app.routers.device_pairing import _require_loopback_owner
from app.services.connectors_runtime import ConnectorRuntimeError
from app.services.notifications import save_target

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
                            for row in db.exec(select(NotificationTarget))]}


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

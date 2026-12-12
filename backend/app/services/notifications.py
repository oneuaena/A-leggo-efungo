"""Best-effort delivery outside the case workflow using an encrypted owner target."""

import hashlib
import json
import re
import smtplib
import ssl
from email.message import EmailMessage
from urllib.parse import urlsplit

import httpx
from sqlalchemy import func, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.audit import write_audit
from app.clock import now_iso
from app.db import session as open_session
from app.models import Case
from app.models_notifications import NotificationDelivery, NotificationTarget
from app.services.connectors_runtime import _decrypt_text, _encrypt_text

_PROVIDERS = {"webhook", "bark", "ntfy", "smtp"}
_EMAIL_RE = re.compile(r"[^\s@,<>]+@[^\s@,<>]+")
_TITLE = "A-leggo Efango"
_SUMMARY = "本机工作台有新提醒。打开已配对应用或本机工作台查看。"
_DEADLINE_SUMMARY = "有案卷期间临近或需要核对。打开工作台查看详细信息。"

# Retry ceiling. A delivery that keeps failing stops consuming attempts so a
# broken target cannot be retried forever.
MAX_ATTEMPTS = 5
def _redact_error(exc: Exception) -> str:
    # Provider exception text can echo credentials or a secret URL path.
    if isinstance(exc, httpx.HTTPStatusError):
        return f"通知服务返回 HTTP {exc.response.status_code}"
    if isinstance(exc, smtplib.SMTPResponseException):
        return f"邮件服务返回 SMTP {exc.smtp_code}"
    if isinstance(exc, (OSError, httpx.RequestError)):
        return "连接通知服务失败，请检查地址、TLS 证书和网络"
    return "通知发送失败，请检查通知设置和凭据"


def save_target(session: Session, provider: str, config: dict, enabled: bool) -> dict:
    if provider not in _PROVIDERS:
        raise ValueError("未知通知分发方式")
    if provider == "smtp":
        host = config.get("smtp_host", "")
        if not re.fullmatch(r"[A-Za-z0-9.-]{1,253}", host):
            raise ValueError("SMTP 主机格式无效")
        if config.get("smtp_port") not in {465, 587}:
            raise ValueError("SMTP 使用 465 TLS 或 587 STARTTLS")
        if not all(_EMAIL_RE.fullmatch(config.get(key) or "") for key in ("sender", "recipient")):
            raise ValueError("需要有效的发件人与收件人地址")
    else:
        url = urlsplit(config.get("url") or "")
        if url.scheme != "https" or not url.hostname or url.username is not None or url.password is not None or url.fragment:
            raise ValueError("通知地址需要 HTTPS，凭据由单独字段提供")
    row = session.get(NotificationTarget, provider)
    if row is None:
        row = NotificationTarget(provider=provider, encrypted_config="")
    row.encrypted_config = _encrypt_text(json.dumps(config, ensure_ascii=False))
    row.enabled = enabled
    row.updated_at = now_iso()
    session.add(row)
    write_audit(session, case_id=None, actor="user", action="notification_target_configured",
                payload={"provider": provider, "enabled": enabled}, commit=False)
    session.commit()
    return {"provider": provider, "enabled": enabled}


def _send(provider: str, config: dict, summary: str) -> None:
    token = config.get("token") or ""
    if provider == "smtp":
        mail = EmailMessage()
        mail["From"] = config["sender"]
        mail["To"] = config["recipient"]
        mail["Subject"] = _TITLE + " 提醒"
        mail.set_content(summary)
        port = config["smtp_port"]
        context = ssl.create_default_context()
        server = smtplib.SMTP_SSL(config["smtp_host"], port, timeout=8, context=context) if port == 465 else (
            smtplib.SMTP(config["smtp_host"], port, timeout=8)
        )
        with server:
            if port == 587:
                server.starttls(context=context)
            if config.get("username"):
                server.login(config["username"], token)
            server.send_message(mail)
        return
    headers = {"Authorization": f"Bearer {token}"} if token and provider != "bark" else {}
    with httpx.Client(timeout=8, follow_redirects=False) as client:
        if provider == "ntfy":
            response = client.post(config["url"], headers={**headers, "Title": _TITLE}, content=summary)
        elif provider == "bark":
            payload = {"title": _TITLE, "body": summary}
            if token:
                payload["device_key"] = token
            response = client.post(config["url"], json=payload)
        else:
            response = client.post(config["url"], headers=headers, json={"event": "new_reminder", "message": summary})
        response.raise_for_status()


def _attempt(delivery: NotificationDelivery, config: dict, summary: str) -> None:
    """Send once and record the outcome on the delivery row."""
    delivery.attempts += 1
    delivery.updated_at = now_iso()
    try:
        _send(delivery.provider, config, summary)
        delivery.status = "delivered"
        delivery.last_error = None
    except Exception as exc:  # noqa: BLE001 - any provider failure is a failed delivery
        delivery.status = "failed"
        delivery.last_error = _redact_error(exc)


def _summary_for(deadline: bool) -> str:
    return _DEADLINE_SUMMARY if deadline else _SUMMARY


def dispatch(case_id: str, dedupe_key: str, *, deadline: bool = False) -> None:
    """Claim a notification once. Failures persist only a redacted audit entry."""
    summary = _summary_for(deadline)
    with open_session() as db:
        case = db.get(Case, case_id)
        if case is None or case.status == "deleting":
            return
        targets = db.exec(select(NotificationTarget).where(NotificationTarget.enabled.is_(True))).all()
        for target in targets:
            digest = hashlib.sha256(f"{case_id}\0{target.provider}\0{dedupe_key}".encode()).hexdigest()
            delivery = NotificationDelivery(id=digest, case_id=case_id, provider=target.provider, deadline=deadline)
            db.add(delivery)
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                continue
            try:
                config = json.loads(_decrypt_text(target.encrypted_config))
            except Exception as exc:  # noqa: BLE001
                delivery.status = "failed"
                delivery.last_error = _redact_error(exc)
                delivery.attempts += 1
                delivery.updated_at = now_iso()
            else:
                _attempt(delivery, config, summary)
            db.add(delivery)
            write_audit(db, case_id=case_id, actor="notification", action="notification_delivery",
                        payload={"provider": target.provider, "status": delivery.status}, commit=False)
            db.commit()


def send_test(provider: str) -> dict:
    """Send one probe message to a configured target, outside any case.

    This is the only way to prove a target really delivers before relying on it
    for deadline reminders. It never writes a delivery row, so it cannot
    interfere with deduplicated case notifications.
    """
    with open_session() as db:
        target = db.get(NotificationTarget, provider)
        if target is None:
            raise ValueError("尚未配置这个通知方式")
    try:
        config = json.loads(_decrypt_text(target.encrypted_config))
        _send(provider, config, "这是一条测试通知，用于确认送达链路可用。")
    except Exception as exc:  # noqa: BLE001
        return {"provider": provider, "ok": False, "error": _redact_error(exc)}
    return {"provider": provider, "ok": True, "error": None}


def retry_delivery(delivery_id: str) -> dict:
    """Retry one failed delivery.

    A delivered row is left alone, and a row that already used up its attempts
    is refused, so retrying can never turn into an endless loop.
    """
    with open_session() as db:
        delivery = db.get(NotificationDelivery, delivery_id)
        if delivery is None:
            raise ValueError("找不到这条投递记录")
        if delivery.status != "failed":
            return {"id": delivery_id, "status": delivery.status, "retried": False,
                    "reason": "已经送达，无需重试" if delivery.status == "delivered" else "通知正在发送"}
        if delivery.attempts >= MAX_ATTEMPTS:
            return {"id": delivery_id, "status": delivery.status, "retried": False,
                    "reason": f"已达投递上限（{MAX_ATTEMPTS} 次），请检查配置并使用测试发送"}
        target = db.get(NotificationTarget, delivery.provider)
        case = db.get(Case, delivery.case_id)
        if target is None or not target.enabled or case is None or case.status == "deleting":
            return {"id": delivery_id, "status": delivery.status, "retried": False,
                    "reason": "通知方式未启用或案卷不可用"}
        claimed = db.exec(update(NotificationDelivery).where(
            NotificationDelivery.id == delivery_id,
            NotificationDelivery.status == "failed",
            NotificationDelivery.attempts < MAX_ATTEMPTS,
        ).values(status="sending", updated_at=now_iso()))
        if claimed.rowcount != 1:
            db.rollback()
            return {"id": delivery_id, "status": "sending", "retried": False,
                    "reason": "投递状态已变化，请刷新"}
        db.commit()
        try:
            config = json.loads(_decrypt_text(target.encrypted_config))
        except Exception as exc:  # noqa: BLE001
            delivery.attempts += 1
            delivery.status = "failed"
            delivery.last_error = _redact_error(exc)
            delivery.updated_at = now_iso()
        else:
            _attempt(delivery, config, _summary_for(delivery.deadline))
        db.add(delivery)
        write_audit(db, case_id=delivery.case_id, actor="notification",
                    action="notification_delivery_retry",
                    payload={"provider": delivery.provider, "status": delivery.status,
                             "attempts": delivery.attempts}, commit=False)
        db.commit()
        return {"id": delivery_id, "status": delivery.status, "retried": True,
                "attempts": delivery.attempts, "reason": delivery.last_error}


def list_deliveries(limit: int = 50, *, provider: str | None = None,
                    status: str | None = None) -> list[dict]:
    """Recent delivery attempts, newest first, without any target secrets."""
    with open_session() as db:
        query = select(NotificationDelivery)
        if provider:
            query = query.where(NotificationDelivery.provider == provider)
        if status:
            query = query.where(NotificationDelivery.status == status)
        query = query.order_by(func.coalesce(func.nullif(NotificationDelivery.updated_at, ""), NotificationDelivery.created_at).desc())
        rows = db.exec(query.limit(max(1, min(limit, 200)))).all()
    return [
        {
            "id": row.id,
            "case_id": row.case_id,
            "provider": row.provider,
            "status": row.status,
            "attempts": row.attempts,
            "last_error": row.last_error,
            "deadline": row.deadline,
            "created_at": row.created_at,
            "updated_at": row.updated_at,
            "can_retry": row.status == "failed" and row.attempts < MAX_ATTEMPTS,
        }
        for row in rows
    ]

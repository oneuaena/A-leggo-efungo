"""Best-effort delivery outside the case workflow using an encrypted owner target."""

import hashlib
import json
import re
import smtplib
import ssl
from email.message import EmailMessage
from urllib.parse import urlsplit

import httpx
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


def dispatch(case_id: str, dedupe_key: str, *, deadline: bool = False) -> None:
    """Claim a notification once. Failures persist only a redacted audit entry."""
    summary = _DEADLINE_SUMMARY if deadline else _SUMMARY
    with open_session() as db:
        case = db.get(Case, case_id)
        if case is None or case.status == "deleting":
            return
        targets = db.exec(select(NotificationTarget).where(NotificationTarget.enabled.is_(True))).all()
        for target in targets:
            digest = hashlib.sha256(f"{case_id}\0{target.provider}\0{dedupe_key}".encode()).hexdigest()
            delivery = NotificationDelivery(id=digest, case_id=case_id, provider=target.provider)
            db.add(delivery)
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                continue
            try:
                config = json.loads(_decrypt_text(target.encrypted_config))
                _send(target.provider, config, summary)
                delivery.status = "delivered"
            except Exception:
                delivery.status = "failed"
            db.add(delivery)
            write_audit(db, case_id=case_id, actor="notification", action="notification_delivery",
                        payload={"provider": target.provider, "status": delivery.status}, commit=False)
            db.commit()

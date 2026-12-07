"""Slash skills, safe bot templates, and case-scoped scheduled check-ins."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from uuid import uuid4

from sqlmodel import Session, select

from app.clock import now, now_iso, parse_iso
from app.db import session as open_session
from app.message_bus import notify_user
from app.models import ActionItem, BotRoutine, BotSkill, Case
from app.services.analytics import build_case_analytics
from app.services.roster import spawn_agent

logger = logging.getLogger(__name__)

_BUILTIN_SKILLS = [
    {
        "slug": "case-summary",
        "title": "梳理案情",
        "description": "用通俗语言总结当前案卷里的已知信息和待核实内容。",
        "prompt": "请依据当前案卷，分别总结已知事实、尚未核实的事项和下一步建议。对推测明确标注待核验，不要补造案情或法律结论。",
    },
    {
        "slug": "evidence-gaps",
        "title": "检查证据缺口",
        "description": "查看当前材料覆盖了什么，还缺哪些材料。",
        "prompt": "请根据当前案卷里的材料和分析结果，列出已覆盖的争点、尚未覆盖的事实以及适合补充的证据类型。不要把用户陈述写成已证实事实。",
    },
    {
        "slug": "plain-language",
        "title": "解释法律术语",
        "description": "用简明语言解释一段材料或法律术语。",
        "prompt": "请用普通人容易理解的语言解释用户的问题或材料。区分一般说明与个案判断，具体结论以已核对的案卷和法规来源为准。",
    },
    {
        "slug": "next-steps",
        "title": "整理下一步",
        "description": "按优先顺序给出可执行的补件或核对事项。",
        "prompt": "请根据当前案卷列出可执行的下一步，按优先级排序，并注明每项为什么需要、由谁提供以及它能核实什么。不要声称已替用户提交或联系任何机构。",
    },
    {
        "slug": "draft-questions",
        "title": "准备沟通问题",
        "description": "为和雇主、仲裁机构或律师沟通准备问题清单。",
        "prompt": "请结合用户问题和案卷，起草一份中立、简短、便于核对的沟通问题清单。不要冒充律师或代表用户联系任何人。",
    },
]

_BOT_TEMPLATES = [
    {
        "slug": "intake-guide",
        "name": "接待助手",
        "role": "帮助用户整理初始情况和仍需补充的信息",
        "mandate": "只把用户提供的内容整理为问题清单和案情摘要；未核实内容应明确标记。",
    },
    {
        "slug": "evidence-organizer",
        "name": "证据目录整理员",
        "role": "按文件和争点整理用户已经上传的材料",
        "mandate": "只基于案卷中已有的材料生成目录和待核实事项，不添加材料中不存在的事实。",
    },
    {
        "slug": "opposing-counsel",
        "name": "对方代理模拟人",
        "role": "从用人单位可能提出的角度列出质疑",
        "mandate": "只提出待核对的可能争点，不能把推测写成对方真实主张或事实。",
    },
    {
        "slug": "plain-language-editor",
        "name": "文书润色助手",
        "role": "改善用户草稿的表达和结构",
        "mandate": "只润色用户提供的文字，不新增事实、法条、法律结论或对外承诺。",
    },
]

_ROUTINE_KINDS = {"limitation_watch", "pending_actions_nudge", "dossier_health_check"}


def ensure_builtin_skills(session: Session) -> None:
    """Insert preset skills once; preserve user edits to existing rows."""
    changed = False
    for item in _BUILTIN_SKILLS:
        row = session.exec(select(BotSkill).where(BotSkill.slug == item["slug"])).first()
        if row is None:
            session.add(BotSkill(id=str(uuid4()), **item, enabled=True, created_at=now_iso()))
            changed = True
    if changed:
        session.commit()


def list_bot_skills(session: Session, *, enabled_only: bool = True) -> list[BotSkill]:
    ensure_builtin_skills(session)
    query = select(BotSkill).order_by(BotSkill.title)
    if enabled_only:
        query = query.where(BotSkill.enabled.is_(True))
    return list(session.exec(query).all())


def get_bot_skill(session: Session, slug: str) -> BotSkill | None:
    ensure_builtin_skills(session)
    row = session.exec(select(BotSkill).where(BotSkill.slug == slug)).first()
    return row if row and row.enabled else None


def list_bot_templates() -> list[dict]:
    """Templates are deliberately tool-less; the caller may instantiate one per case."""
    return [{**item, "tool_allowlist": []} for item in _BOT_TEMPLATES]


def instantiate_bot_template(session: Session, case_id: str, slug: str) -> dict:
    template = next((item for item in _BOT_TEMPLATES if item["slug"] == slug), None)
    if template is None:
        return {"ok": False, "reason": "找不到这个 Bot 模板"}
    return spawn_agent(
        session,
        case_id=case_id,
        name=template["name"],
        role=template["role"],
        mandate=template["mandate"],
        tool_allowlist=[],
        tool_denylist=[],
        created_by="user",
    )


def _routine_payload(row: BotRoutine) -> dict:
    return {
        "id": row.id,
        "case_id": row.case_id,
        "kind": row.kind,
        "enabled": bool(row.enabled),
        "interval_minutes": row.interval_minutes,
        "next_run_at": row.next_run_at,
        "last_run_at": row.last_run_at,
        "created_at": row.created_at,
        "updated_at": row.updated_at,
    }


def routine_payload(row: BotRoutine) -> dict:
    return _routine_payload(row)


def list_case_routines(session: Session, case_id: str) -> list[dict]:
    rows = session.exec(
        select(BotRoutine)
        .where(BotRoutine.case_id == case_id)
        .order_by(BotRoutine.created_at)
    ).all()
    return [_routine_payload(row) for row in rows]


def create_or_update_routine(
    session: Session,
    case_id: str,
    kind: str,
    interval_minutes: int,
) -> BotRoutine:
    if kind not in _ROUTINE_KINDS:
        raise ValueError("不支持的巡检类型")
    if not 60 <= interval_minutes <= 525_600:
        raise ValueError("巡检间隔需在 60 分钟到 365 天之间")
    row = session.exec(
        select(BotRoutine).where(BotRoutine.case_id == case_id, BotRoutine.kind == kind)
    ).first()
    timestamp = now()
    if row is None:
        row = BotRoutine(
            id=str(uuid4()),
            case_id=case_id,
            kind=kind,
            enabled=True,
            interval_minutes=interval_minutes,
            next_run_at=(timestamp + timedelta(minutes=interval_minutes)).isoformat(timespec="microseconds"),
            created_at=timestamp.isoformat(timespec="microseconds"),
            updated_at=timestamp.isoformat(timespec="microseconds"),
        )
    else:
        row.enabled = True
        row.interval_minutes = interval_minutes
        row.next_run_at = (timestamp + timedelta(minutes=interval_minutes)).isoformat(timespec="microseconds")
        row.updated_at = timestamp.isoformat(timespec="microseconds")
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def update_routine(
    session: Session,
    row: BotRoutine,
    *,
    enabled: bool | None = None,
    interval_minutes: int | None = None,
) -> BotRoutine:
    if interval_minutes is not None:
        if not 60 <= interval_minutes <= 525_600:
            raise ValueError("巡检间隔需在 60 分钟到 365 天之间")
        row.interval_minutes = interval_minutes
        row.next_run_at = (now() + timedelta(minutes=interval_minutes)).isoformat(timespec="microseconds")
    if enabled is not None:
        row.enabled = enabled
        if enabled and parse_iso(row.next_run_at) and parse_iso(row.next_run_at) <= now():
            row.next_run_at = (now() + timedelta(minutes=row.interval_minutes)).isoformat(timespec="microseconds")
    row.updated_at = now_iso()
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def _routine_message(session: Session, case: Case, routine: BotRoutine, stamp) -> str | None:
    if routine.kind == "limitation_watch":
        data = build_case_analytics(session, case.id)["statute_of_limitations"]
        days = data.get("days_remaining")
        if days is None or days > 60:
            return None
        deadline = data.get("deadline") or "待核验"
        if days < 0:
            timing = f"按卷内日期粗略估算，参考日期 {deadline} 已过期 {abs(days)} 天"
        elif days == 0:
            timing = f"按卷内日期粗略估算，参考日期 {deadline} 为今天"
        else:
            timing = f"按卷内日期粗略估算，参考日期 {deadline} 约剩 {days} 天"
        return (
            f"时效巡检提醒：{timing}。该估算依赖卷内日期与具体请求，起算、中断和适用规则都需要核验；"
            "请尽快由执业律师或仲裁机构确认。"
        )

    if routine.kind == "pending_actions_nudge":
        actions = session.exec(
            select(ActionItem).where(
                ActionItem.case_id == case.id,
                ActionItem.status == "open",
            )
        ).all()
        older = []
        for action in actions:
            created = parse_iso(action.created_at)
            if created and stamp - created >= timedelta(days=1):
                older.append((action, (stamp - created).days))
        if not older:
            return None
        title_lines = "；".join(f"{action.title}（约 {age} 天前）" for action, age in older[:3])
        more = f"，另外还有 {len(older) - 3} 项" if len(older) > 3 else ""
        return (
            f"温和提醒：有 {len(older)} 项待办已超过一天仍未完成：{title_lines}{more}。"
            "有空时可以回到案卷补充；如果暂时无法提供，也可以先说明原因。"
        )

    if routine.kind == "dossier_health_check":
        coverage = build_case_analytics(session, case.id)["coverage"]
        unparsed = coverage["evidence_count"] - coverage["parsed_evidence_count"]
        gaps = []
        if coverage["open_actions_count"]:
            gaps.append(f"{coverage['open_actions_count']} 项待办未完成")
        if coverage["open_challenges_count"]:
            gaps.append(f"{coverage['open_challenges_count']} 项对抗质疑未回应")
        if unparsed:
            gaps.append(f"{unparsed} 份材料尚未提取出可检索文本")
        if coverage["unlinked_evidence_ids"]:
            gaps.append(f"{len(coverage['unlinked_evidence_ids'])} 份材料尚未关联事实")
        if not gaps:
            return None
        return (
            "案卷健康巡检发现：" + "；".join(gaps) +
            "。这只是案卷状态统计，不构成法律判断；可在专业工作台查看详情。"
        )
    return None


def run_due_routines() -> int:
    """Emit due reminders once and move each schedule forward, even after downtime."""
    stamp = now()
    stamp_iso = stamp.isoformat(timespec="microseconds")
    with open_session() as db:
        due = db.exec(
            select(BotRoutine).where(
                BotRoutine.enabled.is_(True),
                BotRoutine.next_run_at <= stamp_iso,
            )
        ).all()
        due_ids = [row.id for row in due]

    processed = 0
    for routine_id in due_ids:
        with open_session() as db:
            routine = db.get(BotRoutine, routine_id)
            if routine is None or not routine.enabled or routine.next_run_at > stamp_iso:
                continue
            case = db.get(Case, routine.case_id)
            if case is None:
                routine.enabled = False
                routine.updated_at = stamp_iso
                db.add(routine)
                db.commit()
                continue
            scheduled_at = routine.next_run_at
            dedupe_key = f"routine:{routine.id}:{scheduled_at}"
            try:
                body = _routine_message(db, case, routine, stamp)
                if body:
                    notify_user(
                        db,
                        case.id,
                        body,
                        sender="efango",
                        sender_name="Efango",
                        dedupe_key=dedupe_key,
                    )
            except Exception:
                db.rollback()
                logger.exception("Bot routine failed: case=%s kind=%s", routine.case_id, routine.kind)
                continue
            routine = db.get(BotRoutine, routine_id)
            if routine is None:
                continue
            routine.last_run_at = stamp_iso
            routine.next_run_at = (stamp + timedelta(minutes=routine.interval_minutes)).isoformat(
                timespec="microseconds"
            )
            routine.updated_at = stamp_iso
            db.add(routine)
            db.commit()
            processed += 1
    return processed


async def routine_worker(poll_seconds: int = 30) -> None:
    while True:
        try:
            await asyncio.to_thread(run_due_routines)
        except Exception:
            logger.exception("Bot routine scan failed")
        await asyncio.sleep(poll_seconds)

"""Task rows. Callers enqueue only the tasks whose dependencies are already done."""

from __future__ import annotations

from uuid import uuid4

from sqlmodel import Session, select

from app.audit import write_audit
from app.clock import now_iso
from app.models import AgentTask


def add_task(
    session: Session,
    *,
    case_id: str,
    agent_id: str,
    task_kind: str,
    depends_on: list[str] | None = None,
    input_ref: str = "",
    status: str | None = None,
    expected_output: str = "",
    context_task_ids: list[str] | None = None,
    commit: bool = True,
) -> AgentTask:
    deps = list(depends_on or [])
    task = AgentTask(
        id=str(uuid4()),
        case_id=case_id,
        agent_id=agent_id,
        status=status or ("waiting_dep" if deps else "queued"),
        depends_on=deps,
        progress=0,
        input_ref=input_ref,
        output_ref="",
        task_kind=task_kind,
        expected_output=expected_output,
        context_task_ids=list(context_task_ids or []),
        attempts=0,
        created_at=now_iso(),
        updated_at=now_iso(),
    )
    session.add(task)
    if commit:
        session.commit()
        session.refresh(task)
    else:
        session.flush()
    return task


def deps_satisfied(session: Session, task: AgentTask) -> bool:
    for dep_id in task.depends_on or []:
        dep = session.get(AgentTask, dep_id)
        if dep is None or dep.status != "done":
            return False
    return True


def latest_task(session: Session, case_id: str, kinds: list[str]) -> AgentTask | None:
    rows = session.exec(
        select(AgentTask).where(AgentTask.case_id == case_id, AgentTask.status == "done")
    ).all()
    matched = [row for row in rows if row.task_kind in kinds]
    if not matched:
        return None
    matched.sort(key=lambda row: row.created_at)
    return matched[-1]


def enqueue_ready(session: Session, case_id: str, enqueue, finished_id: str | None = None) -> None:
    """Promote waiting_dep rows once their dependencies have finished.

    Already queued rows are left alone so a task is not dispatched twice.
    """
    del finished_id
    rows = session.exec(select(AgentTask).where(AgentTask.case_id == case_id)).all()
    for task in rows:
        if task.status != "waiting_dep":
            continue
        if not deps_satisfied(session, task):
            continue
        task.status = "queued"
        task.updated_at = now_iso()
        session.add(task)
        session.commit()
        enqueue(task.id)


def settle_unavailable_task_dependencies(
    session: Session,
    case_id: str,
    unavailable_task_ids: set[str],
    enqueue=None,
    *,
    specialist_close_audit_action: str = "specialist_unavailable_close_unblocked",
) -> None:
    """Release Efango's close task when a specialist cannot finish; suspend other blocked work."""
    if not unavailable_task_ids:
        return
    rows = session.exec(select(AgentTask).where(AgentTask.case_id == case_id)).all()
    unavailable = {row.id: row for row in rows if row.id in unavailable_task_ids}
    specialist_ids = {
        task_id for task_id, row in unavailable.items() if row.task_kind == "specialist_work"
    }
    unblocked_ids: set[str] = set()
    changed = False
    if specialist_ids:
        for row in rows:
            if row.task_kind != "efango_close" or row.status != "waiting_dep":
                continue
            removed = specialist_ids.intersection(row.depends_on or [])
            if not removed:
                continue
            row.depends_on = [dep for dep in (row.depends_on or []) if dep not in removed]
            row.updated_at = now_iso()
            session.add(row)
            unblocked_ids.add(row.id)
            changed = True
            write_audit(
                session,
                case_id=case_id,
                actor="efango",
                action=specialist_close_audit_action,
                payload={"unavailable_task_ids": sorted(removed), "close_task_id": row.id},
                commit=False,
            )
    blocked_ids = set(unavailable_task_ids)
    propagated = True
    while propagated:
        propagated = False
        for row in rows:
            if row.id in blocked_ids or row.id in unblocked_ids or row.status != "waiting_dep":
                continue
            if any(dep in blocked_ids for dep in (row.depends_on or [])):
                blocked_ids.add(row.id)
                row.status = "suspended"
                row.updated_at = now_iso()
                session.add(row)
                changed = True
                propagated = True
    if changed:
        session.commit()
    if unblocked_ids and enqueue is not None:
        enqueue_ready(session, case_id, enqueue)

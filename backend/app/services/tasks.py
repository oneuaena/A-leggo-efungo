"""Task rows. Callers enqueue only the tasks whose dependencies are already done."""

from __future__ import annotations

from uuid import uuid4

from sqlmodel import Session, select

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
    session.commit()
    session.refresh(task)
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

"""Bounded worker pool; DAG dependencies keep dependent case writes ordered."""

from __future__ import annotations

import asyncio
import json
import logging
import traceback

from sqlmodel import select

from app.agents.adversarial import run_adversarial
from app.agents.efango import run_efango
from app.agents.evidence import run_evidence
from app.agents.reply import run_direct_reply
from app.agents.group_reply import run_group_reply
from app.agents.research import run_research
from app.agents.review import run_review
from app.agents.spawned import run_spawned
from app.agents.base import RunContext
from app.audit import write_audit
from app.clock import now_iso, parse_iso, reminder_after_seconds
from app.db import session as open_session
from app.limits import max_war_room_messages, task_timeout_seconds
from app.message_bus import emit, notify_user
from app.models import AgentDefinition, AgentTask, BotGroup, Case, Evidence, Message
from app.services.acceptance import output_acceptable
from app.services.intake import is_supplement_root, schedule_first_wave
from app.services.roster import ensure_builtins, resolve_definition, resubscribe_active
from app.services.tasks import deps_satisfied, enqueue_ready, settle_unavailable_task_dependencies

logger = logging.getLogger("efango.engine")


def _is_interactive_task(task: AgentTask) -> bool:
    """User and bounded group replies may run while the case is waiting or halted."""
    return task.task_kind.endswith("user_reply") or task.task_kind in {"group_reply", "opponent_round"}


def _war_room_count(db, case_id: str) -> int:
    rows = db.exec(select(Message).where(Message.case_id == case_id, Message.channel == "war_room")).all()
    return len(rows)


def _first_wave_root(db, gate_task: AgentTask) -> AgentTask | None:
    pending = list(gate_task.depends_on or [])
    seen: set[str] = set()
    while pending:
        task_id = pending.pop(0)
        if task_id in seen:
            continue
        seen.add(task_id)
        task = db.get(AgentTask, task_id)
        if task is None or task.case_id != gate_task.case_id:
            continue
        if task.task_kind == "fact_sorting":
            return task
        pending.extend(task.depends_on or [])
    return None


def _finish_region_reanalysis(db, case: Case, gate_task: AgentTask) -> str | None:
    """Clear the jurisdiction gate only when the completed wave covered all current evidence."""
    if not case.region_reanalysis_required:
        return None
    root_task = _first_wave_root(db, gate_task)
    evidence = db.exec(select(Evidence).where(Evidence.case_id == case.id)).all()
    late_evidence = root_task is None or any(
        row.created_at and row.created_at > root_task.created_at for row in evidence
    )
    case.updated_at = now_iso()
    if late_evidence:
        # Materials added during a long reanalysis are not silently treated as
        # reviewed. Chain a fresh full wave after this gate and keep user/group
        # replies blocked until the next gate completes.
        case.status = "analyzing"
        case.lifecycle_stage = "新材料并入地点变更后的重新分析"
        case.halted = False
        followup_root = schedule_first_wave(
            db,
            case.id,
            after_task_id=gate_task.id,
            force=True,
        )
        db.add(case)
        write_audit(
            db,
            case_id=case.id,
            actor="efango",
            action="case_region_reanalysis_requeued",
            payload={
                "completed_gate_task_id": gate_task.id,
                "next_fact_sorting_task_id": followup_root,
                "late_evidence_count": sum(
                    1
                    for row in evidence
                    if root_task is None or (row.created_at and row.created_at > root_task.created_at)
                ),
            },
            commit=False,
        )
        return followup_root

    case.region_reanalysis_required = False
    db.add(case)
    write_audit(
        db,
        case_id=case.id,
        actor="efango",
        action="case_region_reanalysis_completed",
        payload={"task_id": gate_task.id, "region_code": case.region_code},
        commit=False,
    )
    return None


def _stop_run(db, case: Case, task: AgentTask, action: str, body: str) -> None:
    case.halted = True
    case.updated_at = now_iso()
    task.status = "failed"
    task.updated_at = now_iso()
    db.add(case)
    db.add(task)
    others = db.exec(select(AgentTask).where(AgentTask.case_id == case.id)).all()
    for other in others:
        if other.id == task.id:
            continue
        if other.status in {"queued", "waiting_dep", "running"}:
            other.status = "suspended"
            other.updated_at = now_iso()
            db.add(other)
    write_audit(
        db,
        case_id=case.id,
        actor="efango",
        action=action,
        payload={"task_id": task.id, "task_kind": task.task_kind},
        commit=False,
    )
    notify_user(db, case.id, body, dedupe_key=f"{action}:{case.id}")


def _handle_dependents_on_failure(db, case_id: str, failed_task: AgentTask, enqueue) -> None:
    settle_unavailable_task_dependencies(
        db,
        case_id,
        {failed_task.id},
        enqueue,
        specialist_close_audit_action="specialist_failed_close_unblocked",
    )


_PIPELINE_TASK_KINDS = {
    "efango_intake",
    "fact_sorting",
    "evidence_analysis",
    "legal_research",
    "adversarial",
    "review",
    "efango_gate",
    "efango_close",
}


def _mark_pipeline_failed(db, case_id: str, failed_task_id: str) -> bool:
    """Expose fatal pipeline failures as resumable case state and stop sibling work."""
    failed_task = db.get(AgentTask, failed_task_id)
    if failed_task is None or failed_task.task_kind not in _PIPELINE_TASK_KINDS:
        return False
    case = db.get(Case, case_id)
    if case is None:
        return False
    case.halted = True
    case.status = "failed"
    case.lifecycle_stage = "处理未完成"
    case.updated_at = now_iso()
    db.add(case)
    rows = db.exec(select(AgentTask).where(AgentTask.case_id == case_id)).all()
    for row in rows:
        if row.id == failed_task_id or row.status not in {"queued", "running", "waiting_dep"}:
            continue
        row.status = "suspended"
        row.updated_at = now_iso()
        db.add(row)
    db.commit()
    return True


def _extend_pending_supplement_barriers(db, case_id: str, *, finished_task_id: str) -> None:
    """Keep a queued supplement wave behind work spawned by the current DAG."""
    rows = db.exec(select(AgentTask).where(AgentTask.case_id == case_id)).all()
    roots = [
        row
        for row in rows
        if is_supplement_root(row) and row.status in {"waiting_dep", "queued"}
    ]
    if not roots:
        return
    active_ids = {
        row.id
        for row in rows
        if row.id != finished_task_id
        and row.status in {"queued", "running", "waiting_dep"}
        and not _is_interactive_task(row)
    }
    changed = False
    for root in roots:
        dependencies = list(root.depends_on or [])
        wave_ids = {root.id}
        expanded = True
        while expanded:
            expanded = False
            for row in rows:
                if row.id in wave_ids:
                    continue
                if any(dep_id in wave_ids for dep_id in (row.depends_on or [])):
                    wave_ids.add(row.id)
                    expanded = True
        merged = list(dict.fromkeys([*dependencies, *sorted(active_ids - wave_ids)]))
        if merged != dependencies:
            root.depends_on = merged
            root.updated_at = now_iso()
            db.add(root)
            changed = True
    if changed:
        db.commit()

RUNNERS = {
    "efango": run_efango,
    "evidence": run_evidence,
    "research": run_research,
    "adversarial": run_adversarial,
    "review": run_review,
}


class EventEngine:
    WORKER_COUNT = 3

    def __init__(self) -> None:
        self.queue: asyncio.Queue = asyncio.Queue()
        self.inflight: set[str] = set()
        self.running_cases: dict[str, str] = {}
        self.running_handles: dict[str, asyncio.Task] = {}
        self._workers: list[asyncio.Task] = []
        self._stop = False

    def enqueue_task(self, task_id: str) -> None:
        if task_id in self.inflight:
            return
        self.inflight.add(task_id)
        self.queue.put_nowait({"type": "run_task", "task_id": task_id})

    def cancel_case(self, case_id: str, *, exclude_task_id: str | None = None) -> None:
        """Interrupt active model/tool work for a user-stopped case."""
        for task_id, active_case_id in tuple(self.running_cases.items()):
            if active_case_id != case_id or task_id == exclude_task_id:
                continue
            handle = self.running_handles.get(task_id)
            if handle is not None and not handle.done():
                handle.cancel()

    async def cancel_case_and_wait(self, case_id: str, timeout_seconds: float = 10.0) -> bool:
        """Cancel every active handle for a case and wait before its rows are deleted."""
        self.cancel_case(case_id)
        with open_session() as db:
            case_task_ids = {
                row.id for row in db.exec(select(AgentTask).where(AgentTask.case_id == case_id)).all()
            }
        handles = [
            handle
            for task_id, handle in tuple(self.running_handles.items())
            if task_id in case_task_ids and not handle.done()
        ]
        for handle in handles:
            handle.cancel()
        if not handles:
            return True
        try:
            await asyncio.wait_for(asyncio.gather(*handles, return_exceptions=True), timeout=timeout_seconds)
        except asyncio.TimeoutError:
            return False
        return all(handle.done() for handle in handles)

    async def start(self) -> None:
        self.recover()
        self._workers = [
            asyncio.create_task(self._loop(run_reminders=(index == 0)), name=f"efango-worker-{index + 1}")
            for index in range(self.WORKER_COUNT)
        ]

    async def stop(self) -> None:
        self._stop = True
        for worker in self._workers:
            worker.cancel()
        for worker in self._workers:
            try:
                await worker
            except asyncio.CancelledError:
                pass
        self._workers.clear()

    def recover(self) -> None:
        with open_session() as db:
            ensure_builtins(db)
            resubscribe_active(db)
            tasks = db.exec(select(AgentTask)).all()
            for task in tasks:
                if task.status in {"done", "failed"}:
                    continue
                case = db.get(Case, task.case_id)
                if case is None:
                    continue
                is_interactive = _is_interactive_task(task)
                is_supplement = is_supplement_root(task)
                if not is_interactive and (
                    case.halted or (case.status == "waiting_user" and not is_supplement)
                ):
                    task.status = "suspended"
                    task.updated_at = now_iso()
                    db.add(task)
                    continue
                definition = resolve_definition(db, task.case_id, task.agent_id)
                if definition is None or definition.status != "active":
                    task.status = "suspended"
                    task.updated_at = now_iso()
                    db.add(task)
                    continue
                if task.status == "running":
                    task.status = "queued"
                    task.updated_at = now_iso()
                    db.add(task)
            db.commit()
            runnable = db.exec(select(AgentTask)).all()
            for task in runnable:
                if task.status not in {"queued", "waiting_dep"}:
                    continue
                case = db.get(Case, task.case_id)
                if case is None:
                    continue
                is_interactive = _is_interactive_task(task)
                is_supplement = is_supplement_root(task)
                if not is_interactive and (
                    case.halted or (case.status == "waiting_user" and not is_supplement)
                ):
                    continue
                if not deps_satisfied(db, task):
                    continue
                task.status = "queued"
                db.add(task)
                db.commit()
                self.enqueue_task(task.id)

    async def _loop(self, *, run_reminders: bool = False) -> None:
        while not self._stop:
            try:
                event = await asyncio.wait_for(self.queue.get(), timeout=1.0)
            except asyncio.TimeoutError:
                if run_reminders:
                    await self._reminders()
                continue
            except asyncio.CancelledError:
                raise
            try:
                if event.get("type") == "run_task":
                    task_id = event["task_id"]
                    handle = asyncio.create_task(self.run_task(task_id), name=f"efango-task-{task_id}")
                    self.running_handles[task_id] = handle
                    try:
                        await handle
                    except asyncio.CancelledError:
                        if asyncio.current_task() and asyncio.current_task().cancelling():
                            raise
            except Exception:
                logger.exception("event failed")
            finally:
                if event.get("type") == "run_task":
                    self.running_handles.pop(event["task_id"], None)
                self.queue.task_done()

    async def _reminders(self) -> None:
        threshold = reminder_after_seconds()
        with open_session() as db:
            cases = db.exec(select(Case).where(Case.status == "waiting_user")).all()
            for case in cases:
                if case.reminder_sent:
                    continue
                updated = parse_iso(case.updated_at)
                if updated is None:
                    continue
                from app.clock import now

                if (now() - updated).total_seconds() < threshold:
                    continue
                case.reminder_sent = True
                case.updated_at = now_iso()
                db.add(case)
                batch = case.wait_batch_id or case.id
                notify_user(
                    db,
                    case.id,
                    "提醒一次：这个案件还在等你补材料。补齐后我会从挂起的地方继续，已经做完的法规检索不会被推倒重来。",
                    dedupe_key=f"waiting-reminder:{case.id}:{batch}",
                )

    async def run_task(self, task_id: str) -> None:
        db = open_session()
        try:
            task = db.get(AgentTask, task_id)
            if task is None or task.status != "queued":
                return
            case = db.get(Case, task.case_id)
            if case is None:
                task.status = "failed"
                db.add(task)
                db.commit()
                return
            self.running_cases[task_id] = case.id
            is_interactive = _is_interactive_task(task)
            is_supplement = is_supplement_root(task)
            if case.status == "deleting" or (
                not is_interactive
                and (case.halted or (case.status == "waiting_user" and not is_supplement))
            ):
                task.status = "suspended"
                task.updated_at = now_iso()
                db.add(task)
                emit(
                    db,
                    case_id=case.id,
                    event_type="task",
                    payload={"task_id": task.id, "phase": "suspended", "agent": task.agent_id},
                )
                return
            if not is_interactive and _war_room_count(db, case.id) >= max_war_room_messages():
                _stop_run(
                    db,
                    case,
                    task,
                    "budget_exhausted",
                    "讨论室消息已经达到本次运行上限，我停下来了。不会在后台继续空转。你可以停止后重新整理材料，或从待办继续。",
                )
                self.cancel_case(case.id, exclude_task_id=task.id)
                return
            if not deps_satisfied(db, task):
                task.status = "waiting_dep"
                task.updated_at = now_iso()
                db.add(task)
                db.commit()
                return
            definition = resolve_definition(db, case.id, task.agent_id)
            if definition is None or definition.status != "active":
                task.status = "suspended"
                task.updated_at = now_iso()
                db.add(task)
                write_audit(
                    db,
                    case_id=case.id,
                    actor="engine",
                    action="task_suspended",
                    payload={"task_id": task.id, "reason": "agent_disabled_or_missing"},
                    commit=False,
                )
                db.commit()
                return
            if task.task_kind == "adversarial":
                case.status = "adversarial_review"
                case.lifecycle_stage = "对抗审查"
                case.updated_at = now_iso()
                db.add(case)
            elif is_supplement:
                case.status = "analyzing"
                case.lifecycle_stage = "研究与证据分析"
                case.halted = False
                case.updated_at = now_iso()
                db.add(case)
            task.status = "running"
            task.progress = max(task.progress, 10)
            task.updated_at = now_iso()
            db.add(task)
            db.commit()
            write_audit(
                db,
                case_id=case.id,
                actor=definition.slug,
                action="task_started",
                payload={"task_id": task.id, "task_kind": task.task_kind, "tools": list(definition.tool_allowlist or [])},
                commit=False,
            )
            emit(
                db,
                case_id=case.id,
                event_type="task",
                payload={
                    "phase": "start",
                    "task_id": task.id,
                    "agent": definition.slug,
                    "task_kind": task.task_kind,
                    "tools": list(definition.tool_allowlist or []),
                },
            )
            ctx = RunContext(db, case, task, definition, self.enqueue_task)

            async def _invoke() -> None:
                if task.task_kind == "opponent_round":
                    from app.agents.adversarial import run_opponent_round

                    await run_opponent_round(ctx)
                elif task.task_kind == "group_reply":
                    await run_group_reply(ctx)
                elif task.task_kind.endswith("user_reply") and definition.origin == "builtin" and definition.slug != "efango":
                    await run_direct_reply(ctx)
                elif definition.origin == "spawned":
                    await run_spawned(ctx)
                else:
                    runner = RUNNERS.get(definition.slug)
                    if runner is None:
                        raise RuntimeError(f"没有运行器：{definition.slug}")
                    await runner(ctx)

            try:
                await asyncio.wait_for(_invoke(), timeout=task_timeout_seconds())
            except asyncio.TimeoutError:
                # A concurrent stop/retire/archive may have suspended the task
                # while its model call was in flight. Only settle a task that is
                # still running; never turn a user stop back into a failure.
                db.rollback()
                task = db.get(AgentTask, task_id)
                if task is not None:
                    db.refresh(task)
                if task is None or task.status != "running":
                    return
                case = db.get(Case, task.case_id)
                if case is None:
                    return
                if task.task_kind == "group_reply":
                    task.status = "failed"
                    task.updated_at = now_iso()
                    db.add(task)
                    write_audit(
                        db,
                        case_id=case.id,
                        actor=definition.slug,
                        action="group_reply_timeout",
                        payload={"task_id": task.id, "task_kind": task.task_kind},
                        commit=False,
                    )
                    emit(
                        db,
                        case_id=case.id,
                        event_type="task",
                        payload={
                            "phase": "end",
                            "task_id": task.id,
                            "agent": definition.slug,
                            "task_kind": task.task_kind,
                            "status": "failed",
                            "reason": "timeout",
                        },
                    )
                    return
                _stop_run(
                    db,
                    case,
                    task,
                    "task_timeout",
                    "这一步超过了单任务时限，我已经停止当前运行并记入审计。讨论室不会继续空转。",
                )
                self.cancel_case(case.id, exclude_task_id=task.id)
                return
            db.refresh(case)
            task = db.get(AgentTask, task_id)
            if task is not None:
                db.refresh(task)
            if task is None or task.status != "running":
                return
            if case.status == "deleting" and task is not None and task.task_kind == "group_reply":
                task.status = "suspended"
                task.updated_at = now_iso()
                db.add(task)
                db.commit()
                return
            if case.halted and task is not None and not _is_interactive_task(task):
                if task is not None and task.status == "running":
                    task.status = "suspended"
                    task.updated_at = now_iso()
                    db.add(task)
                    db.commit()
                return
            if task is not None and task.status == "running":
                ok, reason = output_acceptable(task)
                if ok and task.task_kind.endswith("user_reply"):
                    reply = db.exec(
                        select(Message).where(
                            Message.case_id == case.id,
                            Message.channel == "user",
                            Message.sender == task.agent_id,
                            Message.created_at > task.created_at,
                        )
                    ).first()
                    if reply is None or not (reply.body or "").strip():
                        ok = False
                        reason = "专员没有通过 reply_user 工具在用户信道发布回复"
                if ok and task.task_kind == "group_reply":
                    try:
                        group_input = json.loads(task.input_ref or "{}")
                    except json.JSONDecodeError:
                        group_input = {}
                    group_id = group_input.get("group_id")
                    trigger_id = group_input.get("trigger_message_id")
                    reply = None
                    if isinstance(group_id, str) and isinstance(trigger_id, str):
                        group = db.get(BotGroup, group_id)
                        if group is not None:
                            db.refresh(group)
                        definition = resolve_definition(db, case.id, task.agent_id)
                        if definition is not None:
                            db.refresh(definition)
                        if group is None or group.status != "active" or definition is None or definition.status != "active":
                            task.status = "suspended"
                            task.updated_at = now_iso()
                            db.add(task)
                            db.commit()
                            return
                        reply = db.exec(
                            select(Message).where(
                                Message.case_id == case.id,
                                Message.channel == f"group:{group_id}",
                                Message.sender == task.agent_id,
                                Message.addresses_message_id == trigger_id,
                            )
                        ).first()
                    if reply is None or not (reply.body or "").strip():
                        ok = False
                        reason = "群聊成员没有把回复写入触发消息所属的群组频道"
                if not ok:
                    task.attempts = int(task.attempts or 0) + 1
                    task.updated_at = now_iso()
                    if task.attempts < 2:
                        task.status = "queued"
                        task.progress = 0
                        db.add(task)
                        write_audit(
                            db,
                            case_id=case.id,
                            actor="efango",
                            action="task_rework",
                            payload={"task_id": task.id, "reason": reason, "attempt": task.attempts},
                            commit=False,
                        )
                        db.commit()
                        self.inflight.discard(task.id)
                        self.enqueue_task(task.id)
                        return
                    task.status = "failed"
                    db.add(task)
                    write_audit(
                        db,
                        case_id=case.id,
                        actor="efango",
                        action="task_rejected",
                        payload={"task_id": task.id, "reason": reason},
                        commit=False,
                    )
                    db.commit()
                    _handle_dependents_on_failure(db, case.id, task, self.enqueue_task)
                    if _mark_pipeline_failed(db, case.id, task.id):
                        self.cancel_case(case.id, exclude_task_id=task.id)
                    notify_user(
                        db,
                        case.id,
                        f"「{definition.display_name}」的产出没有通过验收（{reason}）。我没有把它交给下一步。",
                        dedupe_key=f"task-rejected:{task.id}",
                    )
                    return
                _extend_pending_supplement_barriers(db, case.id, finished_task_id=task.id)
                task.status = "done"
                task.progress = 100
                task.updated_at = now_iso()
                db.add(task)
                if task.task_kind == "efango_gate" and case.region_reanalysis_required:
                    _finish_region_reanalysis(db, case, task)
                write_audit(
                    db,
                    case_id=case.id,
                    actor=definition.slug,
                    action="task_finished",
                    payload={"task_id": task.id, "task_kind": task.task_kind},
                    commit=False,
                )
                emit(
                    db,
                    case_id=case.id,
                    event_type="task",
                    payload={
                        "phase": "end",
                        "task_id": task.id,
                        "agent": definition.slug,
                        "task_kind": task.task_kind,
                        "status": "done",
                    },
                )
                enqueue_ready(db, case.id, self.enqueue_task, task.id)
        except Exception as exc:
            logger.exception("task %s failed", task_id)
            db.rollback()
            task = db.get(AgentTask, task_id)
            if task is not None:
                db.refresh(task)
            if task is None or task.status != "running":
                return
            if task.task_kind == "group_reply":
                task.status = "failed"
                task.updated_at = now_iso()
                db.add(task)
                write_audit(
                    db,
                    case_id=task.case_id,
                    actor="engine",
                    action="group_reply_failed",
                    payload={"task_id": task.id, "error": str(exc)[:240]},
                    commit=False,
                )
                emit(
                    db,
                    case_id=task.case_id,
                    event_type="task",
                    payload={
                        "phase": "end",
                        "task_id": task.id,
                        "agent": task.agent_id,
                        "task_kind": task.task_kind,
                        "status": "failed",
                    },
                )
                return
            if task is not None and task.status != "done":
                task.status = "failed"
                task.updated_at = now_iso()
                task.output_ref = (task.output_ref or "")[:1000]
                db.add(task)
                write_audit(
                    db,
                    case_id=task.case_id,
                    actor="engine",
                    action="task_failed",
                    payload={"task_id": task.id, "error": str(exc), "trace": traceback.format_exc()[-2000:]},
                    commit=False,
                )
                db.commit()
                _handle_dependents_on_failure(db, task.case_id, task, self.enqueue_task)
                if _mark_pipeline_failed(db, task.case_id, task.id):
                    self.cancel_case(task.case_id, exclude_task_id=task.id)
                detail = str(exc).replace("\n", " ")[:240]
                notify_user(
                    db,
                    task.case_id,
                    f"「{task.agent_id}」的{task.task_kind or '当前步骤'}没有完成：{detail}。我没有出具维权方案或仲裁申请书。",
                    dedupe_key=f"task-failed:{task.id}",
                )
        finally:
            self.running_cases.pop(task_id, None)
            self.inflight.discard(task_id)
            db.close()

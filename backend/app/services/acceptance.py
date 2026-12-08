"""Efango accepts an expert result before anything downstream is allowed to run."""

from __future__ import annotations

import json

REQUIRED_FIELDS = {
    "fact_sorting": ["written", "counts"],
    "evidence_analysis": ["gaps"],
    "legal_research": ["sources"],
    "adversarial": ["raised", "addressed"],
    "opponent_round": ["issues", "artifacts"],
    "review": ["passed", "reasons", "gaps"],
    "specialist_work": ["statute_ids", "mandate"],
    "efango_intake": ["next_task"],
    "efango_gate": ["passed"],
    "efango_close": ["actions"],
    "group_reply": ["replied", "answer"],
}


def output_acceptable(task) -> tuple[bool, str]:
    kind = task.task_kind or ""
    required = ["replied"] if kind.endswith("user_reply") else REQUIRED_FIELDS.get(kind)
    if not required:
        return True, ""
    try:
        payload = json.loads(task.output_ref or "")
    except json.JSONDecodeError:
        return False, "产出不是合法 JSON"
    if not isinstance(payload, dict):
        return False, "产出不是对象"
    missing = [key for key in required if key not in payload]
    if missing:
        return False, "缺少字段：" + "、".join(missing)
    if kind == "review" and not isinstance(payload.get("passed"), bool):
        return False, "审查结论缺少布尔值 passed"
    return True, ""

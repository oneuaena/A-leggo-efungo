"""The five agents persist the model's structured output, not the local heuristics."""

import json

import pytest
from sqlmodel import select

from app.db import session as open_session
from app.llm_client import LLMTurn, ToolCall
from app.models import AgentTask
from app.services.dossier import compute_gaps, desired_challenges, load_parsed, review_decision
from tests.fake_model import _called, respond
from tests.harness import open_demo, running_app, wait_status

pytestmark = pytest.mark.asyncio


def _kind(messages: list[dict]) -> str:
    for message in messages:
        if message.get("role") != "user":
            continue
        marker = '"task_kind": "'
        content = message.get("content") or ""
        start = content.find(marker)
        if start >= 0:
            rest = content[start + len(marker) :]
            return rest.split('"', 1)[0]
    return ""


async def test_review_model_can_fail_when_the_heuristic_would_pass(tmp_path, monkeypatch):
    async with running_app(tmp_path / "review-model.db") as client:
        case_id = await open_demo(client)
        await wait_status(client, case_id, "waiting_user")
        monkeypatch.setenv("FORCE_REVIEW_FAIL", "1")
        loaded = await client.post(f"/api/cases/{case_id}/demo/supplement")
        assert loaded.status_code == 200
        detail = await wait_status(client, case_id, "waiting_user")
        assert detail["status"] != "approved"
        assert detail["deliverables_ready"] is False
        blocked = await client.get(f"/api/cases/{case_id}/deliverables")
        assert blocked.status_code == 409
        with open_session() as db:
            heuristic = review_decision(db, case_id)
            assert heuristic["passed"] is True
            reviews = db.exec(
                select(AgentTask).where(AgentTask.case_id == case_id, AgentTask.task_kind == "review")
            ).all()
            latest = max(reviews, key=lambda row: row.created_at)
            recorded = json.loads(latest.output_ref)
        assert recorded["passed"] is False
        assert recorded["model_decided"] is True


async def test_gaps_and_challenges_follow_model_output(tmp_path):
    async def scripted(self, messages, **kwargs):
        del self
        kind = _kind(messages)
        called = _called(messages)
        if kind == "evidence_analysis":
            if "post_war_room" not in called:
                return LLMTurn(
                    content=None,
                    tool_calls=[
                        ToolCall(
                            id="gap-1",
                            name="post_war_room",
                            arguments={"body": "模型单独认定了一个启发式清单里没有的缺口。"},
                        )
                    ],
                )
            return LLMTurn(
                content=json.dumps(
                    {
                        "gaps": [
                            {
                                "code": "model_only_gap",
                                "severity": "blocking",
                                "detail": "模型认定的缺口",
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                tool_calls=[],
            )
        if kind == "adversarial":
            if "post_war_room" not in called:
                return LLMTurn(
                    content=None,
                    tool_calls=[
                        ToolCall(
                            id="challenge-1",
                            name="post_war_room",
                            arguments={
                                "body": "模型提出的质疑，不在 desired_challenges 清单里。",
                                "disagreement": True,
                                "disagreement_tag": "model_challenge",
                            },
                        )
                    ],
                )
            return LLMTurn(
                content=json.dumps(
                    {"raised": 1, "addressed": 0, "desired": ["model_challenge"]},
                    ensure_ascii=False,
                ),
                tool_calls=[],
            )
        return respond(messages, kwargs.get("tools"))

    from app.llm_client import LLMClient

    async with running_app(tmp_path / "model-decisions.db") as client:
        LLMClient.complete_with_tools = scripted
        case_id = await open_demo(client)
        await wait_status(client, case_id, "waiting_user")
        with open_session() as db:
            parsed = load_parsed(db, case_id)
            assert "model_only_gap" not in {gap["code"] for gap in compute_gaps(parsed)}
            assert "model_challenge" not in {item["tag"] for item in desired_challenges(parsed, compute_gaps(parsed))}
            analysis = db.exec(
                select(AgentTask).where(
                    AgentTask.case_id == case_id,
                    AgentTask.task_kind == "evidence_analysis",
                    AgentTask.status == "done",
                )
            ).all()
            recorded_gaps = json.loads(max(analysis, key=lambda row: row.created_at).output_ref)["gaps"]
            adversarial = db.exec(
                select(AgentTask).where(
                    AgentTask.case_id == case_id,
                    AgentTask.task_kind == "adversarial",
                    AgentTask.status == "done",
                )
            ).all()
            recorded_challenge = json.loads(max(adversarial, key=lambda row: row.created_at).output_ref)
        assert any(gap["code"] == "model_only_gap" for gap in recorded_gaps)
        assert recorded_challenge["desired"] == ["model_challenge"]
        war = (await client.get(f"/api/cases/{case_id}/war-room")).json()["messages"]
        assert any(item["disagreement_tag"] == "model_challenge" for item in war)
        blocked = await client.get(f"/api/cases/{case_id}/deliverables")
        assert blocked.status_code == 409

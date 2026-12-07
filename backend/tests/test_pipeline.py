import asyncio
import json
from pathlib import Path

import pytest

from app.config import BACKEND_ROOT
from tests.harness import open_demo, running_app, use_real_llm, wait_status

pytestmark = pytest.mark.asyncio


async def test_initial_collaboration_reaches_waiting_user(tmp_path):
    async with running_app(tmp_path / "case.db") as client:
        case_id = await open_demo(client)
        detail = await wait_status(client, case_id, "waiting_user")
        war = (await client.get(f"/api/cases/{case_id}/war-room")).json()["messages"]
        senders = {item["sender"] for item in war}
        for slug in ("efango", "evidence", "research", "adversarial", "review"):
            assert slug in senders
        assert any(item["sender"] == "adversarial" and item["disagreement"] for item in war)
        assert any(item["status"] == "open" for item in detail["actions"])
        filenames = {item["filename"] for item in detail["evidence"]}
        assert not any("考勤" in name for name in filenames)
        kinds = {item["kind"] for item in detail["facts"]}
        assert kinds >= {"confirmed_fact", "user_claim", "unverified_inference"}
        blocked = await client.get(f"/api/cases/{case_id}/deliverables")
        assert blocked.status_code == 409
        bots = (await client.get(f"/api/cases/{case_id}/bots")).json()["bots"]
        assert sum(1 for bot in bots if bot["origin"] == "builtin") == 5


async def test_restart_keeps_sqlite_state(tmp_path):
    db_path = tmp_path / "restart.db"
    async with running_app(db_path) as client:
        case_id = await open_demo(client)
        await wait_status(client, case_id, "waiting_user")
    async with running_app(db_path) as client:
        detail = (await client.get(f"/api/cases/{case_id}")).json()
        assert detail["status"] == "waiting_user"
        assert detail["evidence"]
        assert detail["facts"]
        assert detail["actions"]
        audit = (await client.get(f"/api/cases/{case_id}/audit")).json()["entries"]
        assert audit
        war = (await client.get(f"/api/cases/{case_id}/war-room")).json()["messages"]
        assert war
        bots = (await client.get(f"/api/cases/{case_id}/bots")).json()["bots"]
        spawned = [bot for bot in bots if bot["origin"] == "spawned"]
        assert spawned
        assert spawned[0]["system_prompt"]
        import asyncio

        await asyncio.sleep(0.4)
        again = (await client.get(f"/api/cases/{case_id}")).json()
        assert again["status"] == "waiting_user"
        assert again["deliverables_ready"] is False


async def test_supplement_wakes_review_and_writes_cited_deliverables(tmp_path):
    async with running_app(tmp_path / "supp.db") as client:
        case_id = await open_demo(client)
        await wait_status(client, case_id, "waiting_user")
        before = (await client.get(f"/api/cases/{case_id}")).json()
        research_sources = {item["source"] for item in before["citations"] if item["source"] != "kb_miss"}
        response = await client.post(f"/api/cases/{case_id}/demo/supplement")
        assert response.status_code == 200
        detail = await wait_status(client, case_id, "approved")
        filenames = {item["filename"] for item in detail["evidence"]}
        assert any("考勤" in name for name in filenames)
        delivered = await client.get(f"/api/cases/{case_id}/deliverables")
        assert delivered.status_code == 200
        body = delivered.json()
        for document in (body["plan_markdown"], body["application_markdown"]):
            assert document.startswith("AI 法律辅助参考，正式提交前建议由执业律师复核")
            assert document.rstrip().endswith("AI 法律辅助参考，正式提交前建议由执业律师复核")
            assert "第五十条" in document or "第三十条" in document
            assert "第二十七条" in document
            assert "第九十九条" not in document
        kb = json.loads((BACKEND_ROOT / "data" / "labor_law_kb.json").read_text(encoding="utf-8"))
        by_id = {item["id"]: item for item in kb["articles"]}
        after_sources = set()
        for citation in detail["citations"]:
            if citation["source"] == "kb_miss":
                assert citation["needs_verification"] is True
                assert citation["article_no"] == "[待核验]"
                continue
            source = by_id[citation["source"]]
            assert citation["text"] == source["text"]
            assert citation["article_no"] == source["article"]
            after_sources.add(citation["source"])
        assert research_sources <= after_sources
        rules = (await client.get("/api/strategy-rules")).json()["rules"]
        own = [rule for rule in rules if rule["source_case_id"] == case_id]
        assert own
        assert all(rule["status"] == "candidate" for rule in own)


async def test_strategy_verify_and_rollback_persist(tmp_path):
    async with running_app(tmp_path / "strategy.db") as client:
        created = await client.post("/api/cases", json={"title": "策略审核案", "summary": ""})
        case_id = created.json()["id"]
        rule = await client.post(
            "/api/strategy-rules",
            json={"title": "先补考勤再出方案", "body": "缺考勤时不得签发终稿。", "source_case_id": case_id},
        )
        assert rule.status_code == 200
        rule_id = rule.json()["id"]
        assert rule.json()["status"] == "candidate"
        assert rule.json()["reviewed_at"] is None
        verified = await client.post(f"/api/strategy-rules/{rule_id}/verify")
        assert verified.status_code == 200
        assert verified.json()["status"] == "verified"
        assert verified.json()["reviewed_at"]
        rolled = await client.post(f"/api/strategy-rules/{rule_id}/rollback")
        assert rolled.status_code == 200
        assert rolled.json()["status"] == "rolled_back"
        again = await client.post(f"/api/strategy-rules/{rule_id}/verify")
        assert again.status_code == 409
        listed = (await client.get("/api/strategy-rules")).json()["rules"]
        saved = next(item for item in listed if item["id"] == rule_id)
        assert saved["status"] == "rolled_back"


async def test_pipeline_without_api_key_stops_without_drafts(tmp_path):
    use_real_llm()
    async with running_app(tmp_path / "nokey.db", fake_llm=False) as client:
        health = (await client.get("/health")).json()
        assert health["llm_configured"] is False
        case_id = await open_demo(client)
        detail = None
        for _ in range(40):
            current = (await client.get(f"/api/cases/{case_id}")).json()
            if current.get("model_status"):
                detail = current
                break
            await asyncio.sleep(0.1)
        assert detail is not None
        assert detail["deliverables_ready"] is False
        assert (await client.get(f"/api/cases/{case_id}/deliverables")).status_code == 409
        audit = (await client.get(f"/api/cases/{case_id}/audit")).json()["entries"]
        assert any(item["action"] == "llm_call_failed" for item in audit)
        assert detail["model_status"][0]["stopped"] is True
        assert "需要配置 API" in detail["model_status"][0]["reason"]
        assert detail["facts"] == []
        assert detail["citations"] == []

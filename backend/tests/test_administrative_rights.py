"""Administrative and non-litigation workflows for an individual."""

import json
from io import BytesIO

from app.llm_client import LLMClient, LLMTurn
from tests.harness import running_app


async def test_administrative_reconsideration_material_draft_and_export(tmp_path, monkeypatch):
    quote = "申请人于2026年3月1日收到行政决定。"

    async def model(self, messages, **kwargs):
        assert "法律条文编号" in messages[0]["content"]
        assert "<<<UNTRUSTED_EVIDENCE>>>" in messages[1]["content"]
        source = messages[1]["content"]
        assert quote in source
        source_id = source.split('"id": "')[1].split('"')[0]
        return LLMTurn(content=json.dumps({"sections": [{
            "heading": "事实与理由", "text": "申请人称已收到行政决定。",
            "evidence_id": source_id, "quote": quote,
        }]}, ensure_ascii=False))

    async with running_app(tmp_path / "administrative.db", fake_llm=False) as client:
        created = await client.post("/api/cases", json={
            "title": "行政决定复议", "case_type": "administrative_reconsideration"
        })
        assert created.status_code == 200, created.text
        case = created.json()
        assert case["party_role"] == "plaintiff_applicant"
        assert case["document_kinds"][0] == "administrative_reconsideration"
        base = f"/api/cases/{case['id']}"
        state = (await client.get(base + "/litigation")).json()
        assert state["track"][0]["label"] == "复议申请准备"
        response = await client.put(base + "/litigation/jurisdiction", json={
            "administrative_agency": "某机关", "administrative_action": "作出行政决定",
            "reconsideration_required": True,
        })
        assert response.status_code == 200
        assert any(item["item"] == "被申请人或被告机关" and item["status"] == "provided"
                   for item in response.json()["jurisdiction"])
        kb = (await client.get("/api/kb/search", params={
            "case_id": case["id"], "statute": "中华人民共和国行政复议法", "q": "第11条",
        })).json()
        assert kb["total"] == 552 and kb["coverage_status"] == "verified"
        article = kb["articles"][0]
        assert article["article"] == "第十一条"
        assert "申请行政机关依法给付抚恤金" in article["text"]
        assert article["source_url"].startswith("https://flk.npc.gov.cn/detail?id=")
        uploaded = await client.post(base + "/evidence/text", json={"text": quote, "auto_start": False})
        assert uploaded.status_code == 200
        monkeypatch.setattr(LLMClient, "complete_with_tools", model)
        draft = await client.post(base + "/litigation/drafts/administrative_reconsideration/model", json={})
        assert draft.status_code == 200, draft.text
        assert quote in draft.json()["current"]["content"]
        assert "[待核验]" in draft.json()["current"]["content"]
        word = await client.get(base + "/artifacts/administrative_reconsideration/export?format=docx")
        assert word.status_code == 200
        from zipfile import ZipFile
        with ZipFile(BytesIO(word.content)) as docx:
            xml = docx.read("word/document.xml").decode()
            assert "申请人称已收到行政决定" in xml
            assert "行政复议申请书（草稿）" in xml
            assert "administrative_reconsideration" not in xml
        assert (await client.delete(base)).status_code == 200


async def test_other_personal_legal_matter_and_reject_fabricated_quote(tmp_path, monkeypatch):
    async def invented(self, messages, **kwargs):
        return LLMTurn(content=json.dumps({"sections": [{
            "heading": "事项", "text": "未经证实的陈述",
            "evidence_id": "fake", "quote": "不存在的原文",
        }]}, ensure_ascii=False))

    async with running_app(tmp_path / "personal.db", fake_llm=False) as client:
        created = await client.post("/api/cases", json={"title": "社会保障事项", "practice_area": "general_legal"})
        assert created.status_code == 200
        case = created.json()
        assert case["party_role"] == "non_litigation"
        base = f"/api/cases/{case['id']}"
        assert (await client.get(base + "/litigation")).json()["track"][0]["label"] == "事项接收"
        await client.post(base + "/evidence/text", json={"text": "本人需要核查社会保障待遇。"})
        monkeypatch.setattr(LLMClient, "complete_with_tools", invented)
        draft = await client.post(base + "/litigation/drafts/matter_checklist/model", json={})
        assert draft.status_code == 422
        assert (await client.get(base + "/artifacts/matter_checklist/versions")).status_code == 404
        assert (await client.delete(base)).status_code == 200

import pytest

from app.services.chat_intake import chat_fields
from tests.harness import running_app


@pytest.mark.parametrize("body,expected", [
    ("政府信息公开申请收到不予公开答复", "administrative_reconsideration"),
    ("行政诉讼起诉期限", "administrative_litigation"),
    ("公司欠薪", "wage_arrears"), ("养老金少发", "social_security"),
    ("隐私问题", "general_legal"), ("签约前的合同审查", "contract_review"),
    ("借款怎么追讨", "civil_loan"), ("股东会决议", "corporate"),
    ("申请执行", "enforcement"), ("商标授权", "intellectual_property"),
    ("被刑拘", "criminal_defense"),
])
def test_chat_routing(body, expected):
    assert chat_fields(body, None, None)["case_type"] == expected


@pytest.mark.asyncio
async def test_messenger_no_model_and_source_isolation(tmp_path):
    async with running_app(tmp_path / "inbox.db", fake_llm=False) as client:
        url = "/api/chat/bootstrap"
        assert (await client.post(url, json={"body": "问题"})).status_code == 503
        bad = await client.post(url, json={"body": "陈述", "mode": "guide", "case_type": "general_legal",
                                           "party_role": "defense_counsel"})
        assert bad.status_code == 422
        assert (await client.get("/api/cases")).json() == []
        resp = await client.post(url + "-with-files", data={"body": "我收到处罚决定", "mode": "guide"},
                                 files={"files": ("送达.txt", "签收日期为2026年8月9日".encode(), "text/plain")})
        assert resp.status_code == 200 and "2026年8月9日" in resp.text
        case, = (await client.get("/api/cases")).json()
        assert case["practice_area"] == "administrative_litigation"
        assert "本地整理" in case["last_message"] and case["unread_count"] == 1
        root = "/api/cases/" + case["id"]
        law = await client.post(root + "/messages/stream", json={"body": "《行政复议法》第23条", "mode": "statute"})
        assert "申请政府信息公开，行政机关不予公开" in law.text
        assert "https://flk.npc.gov.cn/" in law.text and "劳动合同" not in law.text
        assert (await client.post(root + "/read")).json()["updated"] == 2
        assert (await client.get(root)).json()["unread_count"] == 0
        missing = await client.post(url, json={"body": "《行政复议法》第23条", "case_type": "general_legal", "mode": "statute"})
        assert "no_knowledge_base" in missing.text and "https://" not in missing.text
        assert "2026年8月9日" not in missing.text


@pytest.mark.asyncio
async def test_stream_context_uses_selected_area_and_role(tmp_path, monkeypatch):
    from app.llm_client import LLMClient

    seen = []

    async def check_context(self, messages):
        seen.append(messages[1]["content"])
        yield "请核对答复和签收凭证。"

    async with running_app(tmp_path / "model.db", fake_llm=False) as client:
        monkeypatch.setenv("LLM_API_KEY", "unit-test-only")
        monkeypatch.setattr(LLMClient, "stream_chat", check_context)
        response = await client.post("/api/chat/bootstrap", json={
            "body": "《行政复议法》第23条", "case_type": "administrative_reconsideration",
            "party_role": "non_litigation",
        })
        assert response.status_code == 200
        assert len(seen) == 1
        assert "non_litigation" in seen[0] and "申请政府信息公开，行政机关不予公开" in seen[0]
        assert "劳动合同法" not in seen[0]
        case, = (await client.get("/api/cases")).json()
        assert case["party_role"] == "non_litigation"

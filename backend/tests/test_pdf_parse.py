import pytest

from tests.harness import running_app

pytestmark = pytest.mark.asyncio


async def test_unreadable_pdf_is_audited_and_asks_for_text(tmp_path):
    async with running_app(tmp_path / "pdf.db") as client:
        created = await client.post("/api/cases", json={"title": "PDF 解析", "summary": ""})
        case_id = created.json()["id"]
        response = await client.post(
            f"/api/cases/{case_id}/evidence",
            files={"file": ("scan.pdf", b"%PDF-1.4\nthis is not a real pdf", "application/pdf")},
        )
        assert response.status_code == 200
        assert response.json()["parsed"] is False
        audit = (await client.get(f"/api/cases/{case_id}/audit")).json()["entries"]
        assert any(item["action"] == "evidence_parse_failed" for item in audit)
        actions = (await client.get(f"/api/cases/{case_id}/actions")).json()["actions"]
        assert any("可检索" in item["title"] for item in actions)
        messages = (await client.get(f"/api/cases/{case_id}/messages")).json()["messages"]
        assert any(item["proactive"] and "可检索" in item["body"] for item in messages)

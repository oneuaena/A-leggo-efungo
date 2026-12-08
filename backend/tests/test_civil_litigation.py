"""Exercise civil records and real PDF/ledger output through the public API."""

import asyncio
from io import BytesIO

from pypdf import PdfReader

from app.config import PROJECT_ROOT
from app.llm_client import LLMClient, LLMTurn
from tests.harness import running_app

FIXTURE = PROJECT_ROOT / "demo_data" / "case_civil_0001"


async def test_civil_track_matrix_versions_reconciliation_and_printable_dossier(tmp_path):
    async with running_app(tmp_path / "litigation.db", fake_llm=False) as client:
        case = await client.post("/api/cases", json={
            "title": "民间借贷验收", "case_type": "civil_loan", "party_role": "plaintiff_applicant",
        })
        assert case.status_code == 200
        base = f"/api/cases/{case.json()['id']}"
        initial = (await client.get(f"{base}/litigation")).json()
        assert initial["procedural_stage"] == "pre_filing"
        assert {row["status"] for row in initial["jurisdiction"]} == {"needs_verification"}
        rejected = await client.post(f"{base}/litigation/stage", json={"expected": "pre_filing", "target": "hearing"})
        assert rejected.status_code == 409
        entered = await client.put(f"{base}/litigation/jurisdiction", json={
            "arbitration_clause": False, "defendant_domicile": "上海",
        })
        assert entered.status_code == 200
        stage = await client.post(f"{base}/litigation/stage", json={"expected": "pre_filing", "target": "filing_venue"})
        assert stage.json()["procedural_stage"] == "filing_venue"

        material = await client.post(f"{base}/evidence?defer_intake=true", files={
            "file": ("流水.csv", (FIXTURE / "plaintiff" / "流水.csv").read_bytes(), "text/csv"),
        })
        assert material.status_code == 200, material.text
        evidence_id = material.json()["id"]
        result = await client.get(f"{base}/litigation/evidence/{evidence_id}/ledger")
        assert result.status_code == 200, result.text
        assert result.json()["debit"] == "10000.10"
        assert result.json()["credit"] == "2000.00"

        reviewed = await client.put(f"{base}/litigation/evidence/{evidence_id}/review", json={
            "authenticity_risk": "核对原始回单", "legality_risk": "当事人提供", "relevance": "款项交付",
        })
        assert reviewed.status_code == 200
        matrix = await client.put(f"{base}/litigation/elements/new", json={
            "category": "构成要件", "claim_basis": "借款返还请求 [待核验]", "element": "交付款项",
            "burden": "主张借款的一方", "evidence_ids": [evidence_id], "coverage": "supported",
        })
        assert matrix.status_code == 200, matrix.text
        deadline = await client.post(f"{base}/litigation/deadlines", json={
            "kind": "civil_appeal", "anchor_date": "2026-10-01",
        })
        assert deadline.json()["due_date"] == "2026-10-16"
        draft = await client.post(f"{base}/litigation/drafts/civil_complaint", json={})
        assert draft.status_code == 200, draft.text
        assert "交付款项" in draft.json()["current"]["content"]
        assert "法律依据\n\n[待核验]" in draft.json()["current"]["content"]
        review = await client.post(f"{base}/lawyer-review", json={"reviewer_name": "测试复核记录", "outcome": "changes_required"})
        assert review.status_code == 200, review.text
        assert (await client.post(f"{base}/litigation/drafts/property_preservation", json={})).status_code == 200
        assert (await client.get(f"{base}/lawyer-review")).json()["status"] == "not_reviewed"

        dossier = await client.get(f"{base}/litigation/dossier.pdf")
        assert dossier.status_code == 200, dossier.text
        document = PdfReader(BytesIO(dossier.content))
        assert len(document.pages) >= 3
        assert len(document.outline) == 1
        assert "001 / 003" in document.pages[0].extract_text()
        assert (await client.delete(base)).status_code == 200


async def test_opponent_round_keeps_prior_answers_and_versions(tmp_path, monkeypatch):
    material = (FIXTURE / "defendant" / "答辩与质证线索.md").read_text()
    quote = "乙认可收到两笔记录所涉及的转账，但对款项性质提出异议。"

    async def controlled_model_response(self, messages, **kwargs):
        assert quote in messages[1]["content"]
        assert "<<<UNTRUSTED_EVIDENCE>>>" in messages[1]["content"]
        return LLMTurn(content='{"issues":[{"quote":"' + quote +
                       '","issue":"款项性质","response":"对照转账记录与借贷合意材料"}]}')

    async with running_app(tmp_path / "rounds.db", fake_llm=False) as client:
        monkeypatch.setattr(LLMClient, "complete_with_tools", controlled_model_response)
        created = await client.post("/api/cases", json={
            "title": "被告案卷", "case_type": "civil_loan", "party_role": "defendant_respondent",
        })
        base = f"/api/cases/{created.json()['id']}"
        first = await client.post(f"{base}/litigation/drafts/defense_statement", json={})
        assert first.status_code == 200, first.text
        uploaded = await client.post(f"{base}/evidence/text", json={
            "filename": "对方证据.md", "text": material, "document_role": "counter_evidence", "auto_start": True,
        })
        assert uploaded.json()["started"] is True
        async with asyncio.timeout(10):
            while True:
                data = (await client.get(f"{base}/litigation")).json()
                rounds = data["rounds"]
                if rounds and rounds[0]["status"] in {"done", "failed"}:
                    break
                await asyncio.sleep(0.05)
        assert rounds[0]["status"] == "done", rounds
        assert rounds[0]["result"]["issues"][0]["quote"] == quote
        history = await client.get(f"{base}/artifacts/defense_statement/versions")
        assert history.json()["current_version"] == 2
        assert history.json()["history"][1]["id"] == first.json()["current"]["id"]
        assert (await client.get(f"{base}/artifacts/evidence_cross_exam/versions")).json()["current_version"] == 1
        assert (await client.delete(base)).status_code == 200


async def test_audio_missing_weights_fails_closed_and_keeps_original(tmp_path, monkeypatch):
    monkeypatch.delenv("OFFLINE_ASR_MODEL_DIR", raising=False)
    async with running_app(tmp_path / "audio.db", fake_llm=False) as client:
        created = await client.post("/api/cases", json={"title": "音频核验"})
        base = f"/api/cases/{created.json()['id']}"
        original = b"test payload, audio recognition must not be claimed"
        uploaded = await client.post(f"{base}/evidence", files={"file": ("record.wav", original, "audio/wav")})
        assert uploaded.status_code == 200
        data = uploaded.json()
        assert data["parsed"] is False
        assert "未配置本机模型权重" in data["error"]
        downloaded = await client.get(f"{base}/evidence/{data['id']}/original")
        assert downloaded.content == original
        assert (await client.delete(base)).status_code == 200

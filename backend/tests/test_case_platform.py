"""Compatibility, draft gates, and scope checks for the general case workspace."""

import sqlite3

from app.db import init_db, reset_engine
from app.services.validation import DISCLAIMER
from tests.harness import running_app


async def test_case_platform_migrates_existing_labor_case(tmp_path, monkeypatch):
    path = tmp_path / "pre-upgrade.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{path}")
    init_db()
    reset_engine()
    with sqlite3.connect(path) as old_db:
        for field in ("practice_area", "party_role", "procedural_stage", "analysis_inputs"):
            old_db.execute(f'ALTER TABLE "case" DROP COLUMN {field}')
        old_db.execute(
            """INSERT INTO "case" (id, title, status, lifecycle_stage, created_at, updated_at,
                summary, origin, case_type, region_code, region_reanalysis_required, reminder_sent,
                wait_batch_id, halted, lawyer_review_status, plan_markdown, application_markdown)
                VALUES ('legacy', '历史欠薪案', 'approved', '结案', '2026-01-01', '2026-01-01',
                '', 'manual', 'wage_arrears', 'CN', 0, 0, '', 0, 'not_reviewed', '历史方案', '历史申请')"""
        )
    async with running_app(path) as client:
        result = await client.get("/api/cases/legacy")
        assert result.status_code == 200, result.text
        assert result.json()["practice_area"] == "labor_dispute"
        assert result.json()["party_role"] == "plaintiff_applicant"
        assert result.json()["deliverables_ready"] is True
        artifact = await client.get("/api/cases/legacy/artifacts/plan/versions")
        assert artifact.json()["current"]["content"] == "历史方案"


async def test_civil_area_roles_parties_and_draft_versions(tmp_path):
    async with running_app(tmp_path / "civil.db") as client:
        result = await client.post("/api/cases", json={
            "title": "合同履行争议", "practice_area": "civil_litigation",
            "party_role": "defendant_respondent",
        })
        assert result.status_code == 200, result.text
        case = result.json()
        case_id = case["id"]
        assert case["case_type"] == "civil_contract"
        assert case["document_kinds"][:2] == ["defense_statement", "evidence_cross_exam"]
        assert "jurisdiction_objection" in case["document_kinds"]
        base = f"/api/cases/{case_id}"
        kb = await client.get("/api/kb/search", params={"case_id": case_id, "q": "劳动合同"})
        assert kb.json()["coverage_status"] == "verified"
        assert set(kb.json()["statutes"]) == {"中华人民共和国民法典", "中华人民共和国民事诉讼法"}
        rejected = await client.post(f"{base}/parties", json={
            "name": "甲", "role_label": "被告", "evidence_ids": ["out-of-scope"],
        })
        assert rejected.status_code == 422
        party = await client.post(f"{base}/parties", json={"name": "甲", "role_label": "被告"})
        assert party.status_code == 200
        assert (await client.get(base)).json()["parties"][0]["name"] == "甲"

        measurements = await client.put(f"{base}/analytics/inputs", json={
            "awareness_date": "2024-02-29", "principal": "10.10",
            "contractual_interest": "0.20", "contractual_penalty": "0.00",
        })
        assert measurements.json()["amounts"]["claimed_total"] == "10.30"
        assert measurements.json()["statute_of_limitations"]["deadline"] == "2027-02-28"

        documents = f"{base}/artifacts"
        assert (await client.get(f"{documents}/civil_complaint/versions")).status_code == 404
        defense = f"{documents}/defense_statement/versions"
        sections = case["draft_sections"]["defense_statement"]
        draft = "\n\n".join([
            DISCLAIMER, *(f"## {section}\n\n[待核验]" for section in sections),
            "## 法律依据\n\n[待核验]", DISCLAIMER,
        ])
        rejected = await client.post(defense, json={"content": draft.replace("法律依据\n\n[待核验]", "法律依据\n\n第一条")})
        assert rejected.status_code == 422
        assert "已核验出处" in rejected.json()["detail"]
        forged = draft.replace("法律依据\n\n[待核验]", "法律依据\n\n《劳动法》第一条")
        assert (await client.post(defense, json={"content": forged})).status_code == 422
        initial = await client.post(defense, json={"content": draft})
        assert initial.status_code == 200, initial.text
        version = initial.json()["current"]
        updated = await client.post(defense, json={
            "content": draft.replace("答辩人\n\n[待核验]", "答辩人\n\n甲"),
            "base_version_id": version["id"],
        })
        assert updated.status_code == 200, updated.text
        assert updated.json()["current"]["parent_version"] == 1
        assert updated.json()["diff"]["additions"] > 0
        assert (await client.get(f"{defense}/1")).json()["version"]["content"] == draft

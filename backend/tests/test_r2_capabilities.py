"""Tests for r2.0 capabilities: KB hybrid search, multi-format files, Word export, scenarios, verified strategy feedback, analytics, and mock hearing."""

from __future__ import annotations

import io
import json
import shutil
import zipfile
from types import SimpleNamespace

import pytest
from sqlmodel import select

from app.agents.loop import run_model_loop
from app.config import BACKEND_ROOT
from app.db import init_db, reset_engine, session as open_session
from app.law_kb import load_articles, search as kb_search
from app.llm_client import LLMClient, LLMTurn
from app.models import (
    AgentDefinition,
    AgentTask,
    AuditLog,
    Case,
    Evidence,
    FactNode,
    LegalCitation,
    Message,
    StrategyRule,
)
from app.routers.search import search_evidence_snippets
from app.services.delivery import DISCLAIMER
from app.services.docx_export import markdown_to_docx_bytes
from app.services.files import ParseFailed, read_bytes
from app.services.strategy import active_verified_rules, create_candidate, rollback_rule, verify_rule
from app.tools.registry import ToolContext, execute_tool
from tests.harness import running_app


def _make_minimal_xlsx(rows: list[list[str]]) -> bytes:
    """Build a valid minimal .xlsx OOXML archive using only stdlib zipfile."""
    sheet_rows = []
    for r_idx, row in enumerate(rows, start=1):
        cells = []
        for c_idx, val in enumerate(row, start=1):
            col = chr(64 + c_idx)
            ref = f"{col}{r_idx}"
            if val.isdigit():
                cells.append(f'<c r="{ref}"><v>{val}</v></c>')
            else:
                cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{val}</t></is></c>')
        sheet_rows.append(f'<row r="{r_idx}">{"".join(cells)}</row>')
    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(sheet_rows)}</sheetData></worksheet>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml.encode("utf-8"))
    return buf.getvalue()


def test_kb_articles_provenance_and_hybrid_search():
    articles = load_articles()
    assert len(articles) == 115
    assert sum(bool(art.get("needs_verification")) for art in articles) == 10
    for art in articles:
        assert art.get("source_url"), f"Missing source_url on {art.get('id')}"
        assert art.get("version_date"), f"Missing version_date on {art.get('id')}"
        if not art.get("needs_verification"):
            assert art.get("source_url") and art.get("version_date")

    hits_2n = kb_search(query="2N", limit=5)
    assert any(h["id"] == "lcl-87" for h in hits_2n), f"Expected lcl-87 for 2N, got {[h['id'] for h in hits_2n]}"

    hits_n1 = kb_search(query="N+1 代通知金", limit=5)
    assert any(h["id"] == "lcl-40" for h in hits_n1)

    hits_ot = kb_search(query="周末加班", limit=5)
    assert any(h["id"] in {"labor-law-44", "lcl-31", "wage-13"} for h in hits_ot)

    hits_nocontract = kb_search(query="未签合同", limit=5)
    assert any(h["id"] == "lcl-82" for h in hits_nocontract)

    hits_num = kb_search(query="47条", limit=5)
    assert any(h["id"] == "lcl-47" for h in hits_num)


def test_files_multi_format_extraction_and_fail_closed():
    docx_bytes = markdown_to_docx_bytes(
        "劳动合同测试",
        "# 甲方：测试科技有限公司\n\n固定月薪：15000 元\n\n| 月份 | 金额 |\n| --- | --- |\n| 2026-08 | 15000 |",
    )
    extracted_docx = read_bytes("contract.docx", docx_bytes)
    assert "测试科技有限公司" in extracted_docx
    assert "15000" in extracted_docx
    assert "2026-08" in extracted_docx

    xlsx_bytes = _make_minimal_xlsx([["月份", "应发工资"], ["2026-09", "18000"]])
    extracted_xlsx = read_bytes("payroll.xlsx", xlsx_bytes)
    assert "月份" in extracted_xlsx
    assert "18000" in extracted_xlsx

    csv_bytes = "姓名,月薪,备注\n陈默,12000,工资\n".encode("utf-8")
    assert "陈默" in read_bytes("pay.csv", csv_bytes)

    json_bytes = json.dumps({"employer": "星海科技", "wage": 12000}, ensure_ascii=False).encode("utf-8")
    assert "星海科技" in read_bytes("meta.json", json_bytes)

    gbk_bytes = "员工加班说明\n周六出勤8小时".encode("gb18030")
    assert "周六出勤" in read_bytes("note.txt", gbk_bytes)

    with pytest.raises(ParseFailed):
        read_bytes("broken.docx", b"not a real zip")
    with pytest.raises(ParseFailed):
        read_bytes("broken.xlsx", b"broken zip bytes")


@pytest.mark.asyncio
async def test_search_endpoints_batch_text_delete_and_analytics(tmp_path):
    db_path = tmp_path / "r2_ops.db"
    created_case_ids: list[str] = []
    try:
        async with running_app(db_path, fake_llm=False) as client:
            # 1. KB Search endpoint
            kb_resp = await client.get("/api/kb/search", params={"q": "2N"})
            assert kb_resp.status_code == 200
            kb_data = kb_resp.json()
            assert kb_data["total"] == 91
            assert any(item["id"] == "lcl-87" for item in kb_data["articles"])

            # 2. Manual create case with case_type
            c_resp = await client.post(
                "/api/cases",
                json={"title": "周子墨违法解除案", "case_type": "illegal_dismissal", "summary": "单方辞退2N争议"},
            )
            assert c_resp.status_code == 200
            case_id = c_resp.json()["id"]
            created_case_ids.append(case_id)
            assert c_resp.json()["case_type"] == "illegal_dismissal"

            # Fail-closed start before any evidence
            start_empty = await client.post(f"/api/cases/{case_id}/start")
            assert start_empty.status_code == 400

            # Fail-closed deliverables/export & mock hearing generate in intake
            assert (await client.get(f"/api/cases/{case_id}/deliverables")).status_code == 409
            assert (await client.get(f"/api/cases/{case_id}/deliverables/export?doc=all&format=docx")).status_code == 409
            assert (await client.post(f"/api/cases/{case_id}/mock-hearing/generate")).status_code == 409

            # 3. Batch upload with defer_intake=true
            docx_bytes = markdown_to_docx_bytes(
                "解除通知",
                "甲方：上海云起数字科技有限公司\n乙方：周子墨\n用工期间：2023-01-10至2026-09-15\n停止用工日期：2026-09-15\n主张月工资：18000元",
            )
            csv_bytes = "月份,实发工资,备注\n2026-08,18000,工资\n".encode("utf-8")
            batch_resp = await client.post(
                f"/api/cases/{case_id}/evidence/batch?defer_intake=true",
                files=[
                    ("files", ("dismissal.docx", docx_bytes, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")),
                    ("files", ("payroll.csv", csv_bytes, "text/csv")),
                ],
            )
            assert batch_resp.status_code == 200
            batch_json = batch_resp.json()
            assert batch_json["uploaded_count"] == 2
            assert batch_json["parsed_count"] == 2

            # Still in intake because defer_intake=true
            detail = (await client.get(f"/api/cases/{case_id}")).json()
            assert detail["status"] == "intake"
            assert len(detail["evidence"]) == 2
            ev_id_1 = detail["evidence"][0]["id"]
            ev_id_2 = detail["evidence"][1]["id"]

            # 4. Paste text upload (auto_start=false)
            txt_resp = await client.post(
                f"/api/cases/{case_id}/evidence/text",
                json={"filename": "庭前说明", "text": "公司未提前通知工会委员会。", "auto_start": False},
            )
            assert txt_resp.status_code == 200
            assert txt_resp.json()["filename"] == "庭前说明.md"
            ev_text_id = txt_resp.json()["id"]

            # 5. Evidence detail GET & DELETE in intake
            det_ev = await client.get(f"/api/cases/{case_id}/evidence/{ev_text_id}")
            assert det_ev.status_code == 200
            assert "工会委员会" in det_ev.json()["raw_text"]

            del_ev = await client.delete(f"/api/cases/{case_id}/evidence/{ev_text_id}")
            assert del_ev.status_code == 200
            assert (await client.get(f"/api/cases/{case_id}/evidence/{ev_text_id}")).status_code == 404

            # Seed FactNode + Citation + WarRoom message for search & analytics testing
            with open_session() as db:
                db.add(
                    FactNode(
                        id="fact-1",
                        case_id=case_id,
                        kind="confirmed_fact",
                        content="2023-01-10入职至2026-09-15被单方解除，未发代通知金。",
                        evidence_ids=[ev_id_1],
                        event_time="2026-09-15",
                        created_by_agent="evidence",
                        stable_key="f1",
                    )
                )
                db.add(
                    LegalCitation(
                        id="cit-1",
                        case_id=case_id,
                        statute_name="中华人民共和国劳动合同法",
                        article_no="第八十七条",
                        text="用人单位违反本法规定解除或者终止劳动合同的，应当依照本法第四十七条规定的经济补偿标准的二倍向劳动者支付赔偿金。",
                        source="lcl-87",
                        conclusion="单位违法解除应支付2N赔偿金。",
                        needs_verification=False,
                    )
                )
                db.add(
                    Message(
                        id="war-1",
                        case_id=case_id,
                        channel="war_room",
                        sender="adversarial",
                        body="核查是否存在民主制定考核制度与工会通知回执。",
                        disagreement=True,
                        disagreement_tag="union_check",
                    )
                )
                db.commit()
                snippets = search_evidence_snippets(db, case_id, "云起", limit=5)
                assert len(snippets) >= 1

                # Verify search_evidence read-only agent tool
                tctx = ToolContext(
                    session=db,
                    case_id=case_id,
                    agent_slug="evidence",
                    allowlist=["search_evidence"],
                    enqueue=lambda _tid: None,
                    task_kind="evidence_analysis",
                    display_name="证据专员",
                )
                tool_res = execute_tool(tctx, "search_evidence", {"query": "云起"})
                assert tool_res["ok"] is True
                assert len(tool_res["hits"]) >= 1
                assert "上海云起数字科技有限公司" in tool_res["hits"][0]["snippet"]

            # 6. Case search endpoint
            cs_resp = await client.get(f"/api/cases/{case_id}/search", params={"q": "云起"})
            assert cs_resp.status_code == 200
            assert any(hit["type"] == "evidence" for hit in cs_resp.json()["hits"])

            cs_war = await client.get(f"/api/cases/{case_id}/search", params={"q": "工会", "scope": "war_room"})
            assert cs_war.status_code == 200
            assert any(hit["type"] == "war_room" for hit in cs_war.json()["hits"])

            # 7. Deterministic analytics
            ana = (await client.get(f"/api/cases/{case_id}/analytics")).json()
            assert ana["employer"] == "上海云起数字科技有限公司"
            assert ana["employee"] == "周子墨"
            assert ana["statute_of_limitations"]["deadline"] == "2027-09-15"
            assert ana["tenure"]["n_multiplier"] == 4.0
            assert ana["tenure"]["two_n_amount"] == 144000.0
            assert ana["coverage"]["fact_counts"]["confirmed_fact"] == 1
            assert ev_id_2 in ana["coverage"]["unlinked_evidence_ids"]
            assert ev_id_1 not in ana["coverage"]["unlinked_evidence_ids"]

            # 8. Approve case cleanly -> verify deliverables, .docx export, DELETE blocked (409), mock hearing keyless 503
            with open_session() as db:
                case_row = db.get(Case, case_id)
                assert case_row is not None
                case_row.status = "approved"
                case_row.lifecycle_stage = "方案与执行"
                case_row.plan_markdown = f"{DISCLAIMER}\n\n# 维权行动方案\n\n## 核心思路\n主张2N违法解除赔偿金。\n\n{DISCLAIMER}\n"
                case_row.application_markdown = f"{DISCLAIMER}\n\n# 劳动仲裁申请书\n\n## 仲裁请求\n支付第八十七条赔偿金。\n\n{DISCLAIMER}\n"
                db.add(case_row)
                db.commit()

            # Delete blocked once approved
            assert (await client.delete(f"/api/cases/{case_id}/evidence/{ev_id_1}")).status_code == 409

            # Deliverables include 3rd deliverable
            deliv = await client.get(f"/api/cases/{case_id}/deliverables")
            assert deliv.status_code == 200
            assert "证据目录与举证质证提纲" in deliv.json()["evidence_schedule_markdown"]
            assert DISCLAIMER in deliv.json()["evidence_schedule_markdown"]

            # Export .docx bundle and round-trip parse it
            exp = await client.get(f"/api/cases/{case_id}/deliverables/export", params={"doc": "all", "format": "docx"})
            assert exp.status_code == 200
            assert exp.content[:2] == b"PK"
            roundtrip = read_bytes("bundle.docx", exp.content)
            assert "证据目录与举证质证提纲" in roundtrip
            assert "主张2N违法解除赔偿金" in roundtrip

            # Export single .md
            exp_md = await client.get(
                f"/api/cases/{case_id}/deliverables/export",
                params={"doc": "evidence_schedule", "format": "md"},
            )
            assert exp_md.status_code == 200
            assert "证据清单总表" in exp_md.text

            # Mock hearing fail-closed keyless 503
            mh_503 = await client.post(f"/api/cases/{case_id}/mock-hearing/generate")
            assert mh_503.status_code == 503

            # Mock hearing with stubbed LLM turn -> generates drills & evaluates answer
            orig = LLMClient.complete_with_tools

            async def _fake_hearing_llm(self, messages, **kwargs):
                sys_text = messages[0]["content"]
                if "庭审前实战教练" in sys_text:
                    return LLMTurn(
                        content=json.dumps(
                            {
                                "drills": [
                                    {
                                        "role": "仲裁员",
                                        "question": "被申请人称因不能胜任工作解除劳动合同，你方有何反驳依据？",
                                        "risk_point": "若承认绩效不佳但未指出未培训未调岗，会削弱违法解除主张。",
                                        "suggested_answer": "申请人2025年考核为A，单位既未公示考核制度也未安排培训或调岗。",
                                        "evidence_refs": ["dismissal.docx"],
                                        "caution": "切忌口头承认考核不合格",
                                    }
                                ]
                            },
                            ensure_ascii=False,
                        )
                    )
                return LLMTurn(
                    content=json.dumps(
                        {
                            "score": 88,
                            "verdict": "稳健",
                            "strengths": ["准确点明2025年A评级和未培训调岗"],
                            "risks": ["可补充说明未通知工会"],
                            "improved_answer": "申请人2025年绩效为A，公司未经过民主制度考核及培训调岗即单方解除且未通知工会，构成违法解除。",
                        },
                        ensure_ascii=False,
                    )
                )

            LLMClient.complete_with_tools = _fake_hearing_llm
            try:
                gen = await client.post(f"/api/cases/{case_id}/mock-hearing/generate")
                assert gen.status_code == 200
                drills = gen.json()["items"]
                assert len(drills) == 1
                drill_id = drills[0]["id"]

                ans = await client.post(
                    f"/api/cases/{case_id}/mock-hearing/{drill_id}/answer",
                    json={"answer": "我2025年绩效是A，公司从未培训或调岗也未通知工会。"},
                )
                assert ans.status_code == 200
                evaluated = ans.json()
                assert evaluated["ai_feedback_detail"]["score"] == 88
                assert evaluated["ai_feedback_detail"]["verdict"] == "稳健"
            finally:
                LLMClient.complete_with_tools = orig

            # Archive preserves deliverable exportability
            arch = await client.post(f"/api/cases/{case_id}/archive")
            assert arch.status_code == 200
            assert arch.json()["deliverables_ready"] is True
            assert (await client.get(f"/api/cases/{case_id}/deliverables")).status_code == 200
    finally:
        for cid in created_case_ids:
            shutil.rmtree(BACKEND_ROOT / "data" / "uploads" / cid, ignore_errors=True)


@pytest.mark.asyncio
async def test_multi_scenario_demo_endpoints(tmp_path):
    db_path = tmp_path / "r2_scenarios.db"
    async with running_app(db_path, fake_llm=False) as client:
        sc_resp = await client.get("/api/cases/demo/scenarios")
        assert sc_resp.status_code == 200
        keys = {item["key"] for item in sc_resp.json()["items"]}
        assert {"wage_arrears", "illegal_dismissal", "overtime_no_contract"} <= keys

        # Bad scenario -> 400
        assert (await client.post("/api/cases/demo", params={"scenario": "does_not_exist"})).status_code == 400

        # Load illegal_dismissal demo + attach scenario supplement
        d2 = await client.post("/api/cases/demo", params={"scenario": "illegal_dismissal"})
        assert d2.status_code == 200
        case2 = d2.json()
        assert case2["case_type"] == "illegal_dismissal"
        assert any("解除" in ev["filename"] for ev in case2["evidence"])

        s2 = await client.post(f"/api/cases/{case2['id']}/demo/supplement")
        assert s2.status_code == 200
        assert any("12个月" in ev["filename"] for ev in s2.json()["evidence"])

        # Load overtime_no_contract demo
        d3 = await client.post("/api/cases/demo", params={"scenario": "overtime_no_contract"})
        assert d3.status_code == 200
        assert d3.json()["case_type"] == "overtime_no_contract"
        assert any("录用" in ev["filename"] for ev in d3.json()["evidence"])


@pytest.mark.asyncio
async def test_verified_only_strategy_injection_in_model_loop(tmp_path, monkeypatch):
    import os

    db_path = tmp_path / "r2_strategy.db"
    os.environ["DATABASE_URL"] = f"sqlite:///{db_path}"
    os.environ["LLM_API_KEY"] = "test-key-not-used"
    reset_engine()
    init_db()

    with open_session() as db:
        case = Case(
            id="case-strat",
            title="策略注入测试",
            case_type="wage_arrears",
            status="analyzing",
            lifecycle_stage="研究与证据分析",
        )
        db.add(case)
        defn = AgentDefinition(
            id="def-ev",
            slug="evidence",
            display_name="证据专员",
            role="specialist",
            system_prompt="test prompt",
            tool_allowlist=[],
            tool_denylist=[],
            status="active",
            origin="builtin",
            created_by="system",
        )
        db.add(defn)
        task = AgentTask(
            id="task-strat",
            case_id="case-strat",
            agent_id="evidence",
            status="running",
            task_kind="evidence_analysis",
            expected_output="ok",
        )
        db.add(task)
        db.commit()

        r_cand = create_candidate(db, title="仅候选规则标题XYZ", body="候选内容不应注入", source_case_id=None)
        r_roll = create_candidate(db, title="已回滚规则标题XYZ", body="回滚内容不应注入", source_case_id=None)
        rollback_rule(db, r_roll.id)
        r_ver = create_candidate(db, title="已验证规则标题ABC", body="核查对公转账备注与排班。", source_case_id=None)
        verify_rule(db, r_ver.id)

        active = active_verified_rules(db)
        assert [r["id"] for r in active] == [r_ver.id]
        assert r_cand.id not in [r["id"] for r in active]
        assert r_roll.id not in [r["id"] for r in active]

        captured_user_prompts: list[str] = []
        orig = LLMClient.complete_with_tools

        async def _capture_llm(self, messages, **kwargs):
            captured_user_prompts.append(messages[1]["content"])
            return LLMTurn(content='{"gaps": []}')

        monkeypatch.setattr(LLMClient, "complete_with_tools", _capture_llm)
        ctx = SimpleNamespace(
            session=db,
            case=db.get(Case, "case-strat"),
            definition=db.get(AgentDefinition, "def-ev"),
            task=db.get(AgentTask, "task-strat"),
            tools=ToolContext(
                session=db,
                case_id="case-strat",
                agent_slug="evidence",
                allowlist=["list_facts"],
                enqueue=lambda _tid: None,
                task_kind="evidence_analysis",
                display_name="证据专员",
            ),
        )
        result = await run_model_loop(ctx, {"instruction": "check"})
        assert result == {"gaps": []}
        assert captured_user_prompts
        prompt_blob = captured_user_prompts[0]
        assert "已验证规则标题ABC" in prompt_blob
        assert "仅候选规则标题XYZ" not in prompt_blob
        assert "已回滚规则标题XYZ" not in prompt_blob

        audits = db.exec(select(AuditLog)).all()
        assert any(a.action == "strategy_rules_applied" for a in audits)
        _ = orig

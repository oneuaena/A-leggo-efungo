"""Team packs and practice areas.

A pack must be portable and safe: it may describe structure, never credentials,
conversations, memory, permissions or computer access. These tests pin that
contract down, and pin the practice-area rule that an area without a verified
knowledge base is never served another area's statutes.
"""

from __future__ import annotations

import pytest
from sqlmodel import select

from app.db import session as open_session
from app.models import AgentDefinition, BotGroup, BotRoutine, BotSkill, Case
from app.practice_areas import (
    PRACTICE_AREAS,
    area_for_case_type,
    is_valid_case_type,
    list_areas,
)
from app.services.team_packs import (
    TeamPackError,
    apply_pack,
    export_pack,
    get_builtin_pack,
    list_builtin_packs,
    parse_pack,
    preview_pack,
)
from tests.harness import running_app

MINIMAL = """---
version: 1
slug: minimal-pack
name: 最小模板
practice_area: labor_dispute
---

# 最小模板
"""


def _pack(**overrides) -> str:
    lines = ["---", "version: 1", "slug: sample-pack", "name: 示例团队"]
    lines.append(f"practice_area: {overrides.get('practice_area', 'labor_dispute')}")
    if overrides.get("extra"):
        lines.append(overrides["extra"])
    bots = overrides.get("bots")
    if bots is not None:
        lines.append("bots:")
        for bot in bots:
            lines.append(f"  - name: {bot['name']}")
            lines.append(f"    role: {bot.get('role', '角色')}")
            lines.append(f"    mandate: {bot.get('mandate', '任务授权')}")
            if bot.get("tools"):
                lines.append(f"    tools: [{', '.join(bot['tools'])}]")
    if overrides.get("groups"):
        lines.append("groups:")
        for group in overrides["groups"]:
            lines.append(f"  - name: {group['name']}")
            if group.get("purpose"):
                lines.append(f"    purpose: {group['purpose']}")
            lines.append(f"    members: [{', '.join(group['members'])}]")
            if group.get("reply_mode"):
                lines.append(f"    reply_mode: {group['reply_mode']}")
    if overrides.get("skills"):
        lines.append("skills:")
        for skill in overrides["skills"]:
            lines.append(f"  - slug: {skill['slug']}")
            lines.append(f"    title: {skill['title']}")
            lines.append(f"    prompt: {skill['prompt']}")
    if overrides.get("routines"):
        lines.append("routines:")
        for routine in overrides["routines"]:
            lines.append(f"  - kind: {routine['kind']}")
            if routine.get("title"):
                lines.append(f"    title: {routine['title']}")
            if routine.get("prompt"):
                lines.append(f"    prompt: {routine['prompt']}")
            if routine.get("interval_minutes"):
                lines.append(f"    interval_minutes: {routine['interval_minutes']}")
    lines.append("---")
    lines.append("")
    lines.append("# 示例团队")
    return "\n".join(lines) + "\n"


def _make_case(db, *, case_type: str = "wage_arrears", title: str = "测试案卷") -> str:
    from uuid import uuid4

    from app.clock import now_iso

    case = Case(
        id=str(uuid4()),
        title=title,
        case_type=case_type,
        status="intake",
        lifecycle_stage="接受委托",
        origin="manual",
        created_at=now_iso(),
        updated_at=now_iso(),
    )
    db.add(case)
    db.commit()
    return case.id


def _research_context(db, case_id: str):
    """A research-specialist tool view, as the engine would build it."""
    from app.services.roster import ensure_builtins
    from app.tools.catalog import RESEARCH_TOOLS
    from app.tools.registry import ToolContext

    ensure_builtins(db)
    return ToolContext(
        session=db,
        case_id=case_id,
        agent_slug="research",
        allowlist=list(RESEARCH_TOOLS),
        enqueue=lambda _task_id: None,
        task_kind="legal_research",
        display_name="研究专员",
    )


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    """Point the engine at a throwaway SQLite file for direct-service tests."""
    from app.db import reset_engine

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'direct.db'}")
    reset_engine()
    from app.db import init_db

    init_db()
    yield
    reset_engine()


# ---------------------------------------------------------------- practice areas


def test_labor_area_keeps_every_existing_case_type():
    area = PRACTICE_AREAS["labor_dispute"]
    for case_type in ("wage_arrears", "illegal_dismissal", "overtime_no_contract", "general_labor"):
        assert area.allows_case_type(case_type)
        assert is_valid_case_type(case_type)
    assert area.has_knowledge_base


def test_unknown_case_type_falls_back_to_labor_area():
    # Rows written before practice areas existed must keep their old behaviour.
    assert area_for_case_type("something_unknown").slug == "labor_dispute"
    assert area_for_case_type(None).slug == "labor_dispute"


def test_new_areas_declare_their_missing_knowledge_base():
    for slug in ("general_legal",):
        area = PRACTICE_AREAS[slug]
        assert not area.has_knowledge_base
        assert area.coverage_notice
        # The rules must explicitly forbid inventing statute numbers.
        joined = " ".join(area.agent_rules)
        assert "待核验" in joined
        assert "不得" in joined


def test_list_areas_reports_coverage():
    payload = {item["slug"]: item for item in list_areas()}
    assert payload["labor_dispute"]["coverage_status"] == "verified"
    assert payload["general_legal"]["coverage_status"] == "no_knowledge_base"
    assert payload["contract_review"]["coverage_status"] == "verified"
    assert payload["general_legal"]["has_knowledge_base"] is False


# ------------------------------------------------------------------- pack parsing


def test_minimal_pack_parses():
    pack = parse_pack(MINIMAL)
    assert pack.slug == "minimal-pack"
    assert pack.practice_area == "labor_dispute"
    assert pack.bots == []


def test_pack_without_frontmatter_is_rejected():
    with pytest.raises(TeamPackError):
        parse_pack("# 只有正文，没有 frontmatter")


def test_pack_rejects_every_credential_and_state_field():
    forbidden = [
        "api_key",
        "token",
        "password",
        "secret",
        "credentials",
        "conversation",
        "messages",
        "history",
        "memory",
        "approval",
        "permission",
        "computer_access",
        "connector",
        "pairing",
        "model",
        "audit",
    ]
    for key in forbidden:
        document = _pack(extra=f"{key}: something")
        with pytest.raises(TeamPackError) as excinfo:
            parse_pack(document)
        assert key in str(excinfo.value)


def test_pack_rejects_nested_forbidden_field():
    document = _pack(bots=[{"name": "A", "role": "r", "mandate": "m"}], extra="")
    document = document.replace(
        "    mandate: m", "    mandate: m\n    api_key: leaked"
    )
    with pytest.raises(TeamPackError) as excinfo:
        parse_pack(document)
    assert "api_key" in str(excinfo.value)


@pytest.mark.parametrize(
    "secret",
    [
        "sk-abcdefghijklmnopqrstuvwxyz0123",
        "ghp_abcdefghijklmnopqrstuvwxyz0123",
        "xoxb-1234567890-abcdefghij",
        "AKIAIOSFODNN7EXAMPLE",
        "-----BEGIN RSA PRIVATE KEY-----",
    ],
)
def test_pack_rejects_secret_looking_values(secret):
    document = _pack(extra=f'description: "{secret}"')
    with pytest.raises(TeamPackError):
        parse_pack(document)


def test_pack_cannot_grant_supervisor_tools():
    for tool in ("spawn_agent", "disable_agent", "notify_user", "dispatch_pipeline", "set_case_status"):
        document = _pack(bots=[{"name": "A", "tools": [tool]}])
        with pytest.raises(TeamPackError) as excinfo:
            parse_pack(document)
        assert tool in str(excinfo.value)


def test_pack_cannot_grant_forbidden_or_unknown_tools():
    for tool in ("shell", "exec", "python", "http_request", "delete_audit", "not_a_tool"):
        document = _pack(bots=[{"name": "A", "tools": [tool]}])
        with pytest.raises(TeamPackError):
            parse_pack(document)


def test_pack_bot_cap_matches_spawn_cap():
    from app.services.roster import SPAWN_CAP

    bots = [{"name": f"Bot{index}"} for index in range(SPAWN_CAP + 1)]
    with pytest.raises(TeamPackError):
        parse_pack(_pack(bots=bots))


def test_pack_rejects_duplicate_bot_names():
    with pytest.raises(TeamPackError):
        parse_pack(_pack(bots=[{"name": "同名"}, {"name": "同名"}]))


def test_pack_rejects_unknown_practice_area():
    with pytest.raises(TeamPackError):
        parse_pack(_pack(practice_area="not_a_real_area"))


def test_pack_rejects_unsupported_version():
    document = MINIMAL.replace("version: 1", "version: 2")
    with pytest.raises(TeamPackError):
        parse_pack(document)


def test_pack_rejects_routine_not_valid_for_area():
    # limitation_watch is a labour-arbitration concept; it must not appear in a
    # contract review pack.
    with pytest.raises(TeamPackError):
        parse_pack(
            _pack(practice_area="contract_review", routines=[{"kind": "limitation_watch"}])
        )


def test_pack_custom_routine_requires_title_and_prompt():
    with pytest.raises(TeamPackError):
        parse_pack(_pack(routines=[{"kind": "custom", "title": "只有标题"}]))


def test_pack_group_member_bounds():
    with pytest.raises(TeamPackError):
        parse_pack(_pack(groups=[{"name": "G", "members": ["只有一个"]}]))
    with pytest.raises(TeamPackError):
        parse_pack(
            _pack(groups=[{"name": "G", "members": [f"M{i}" for i in range(7)]}])
        )


def test_pack_rejects_invalid_reply_mode():
    with pytest.raises(TeamPackError):
        parse_pack(
            _pack(groups=[{"name": "G", "members": ["A", "B"], "reply_mode": "endless"}])
        )


def test_pack_warns_when_area_has_no_knowledge_base():
    pack = parse_pack(_pack(practice_area="general_legal"))
    assert pack.warnings
    assert "知识库" in pack.warnings[0]


def test_preview_reports_safety_contract():
    preview = preview_pack(MINIMAL)
    safety = preview["safety"]
    assert safety["carries_credentials"] is False
    assert safety["carries_conversations"] is False
    assert safety["carries_memory"] is False
    assert safety["carries_computer_access"] is False
    assert safety["routines_start_paused"] is True
    assert safety["requires_lawyer_review"] is True
    assert preview["area_has_knowledge_base"] is True


# ------------------------------------------------------------------- builtin packs


def test_builtin_packs_all_parse():
    packs = list_builtin_packs()
    assert packs, "应当至少内置一套团队模板"
    slugs = {pack["slug"] for pack in packs}
    assert "labor-dispute-team" in slugs
    for pack in packs:
        assert pack["name"]
        assert pack["practice_area"] in PRACTICE_AREAS


def test_builtin_packs_never_request_supervisor_tools():
    from app.tools.catalog import DELEGABLE_TOOLS

    for pack in list_builtin_packs():
        for bot in pack["bots"]:
            for tool in bot["tools"]:
                assert tool in DELEGABLE_TOOLS


def test_builtin_labor_pack_is_labour_only():
    pack = get_builtin_pack("labor-dispute-team")
    assert pack is not None
    assert pack.practice_area == "labor_dispute"
    assert pack.bots
    for bot in pack.bots:
        assert "劳动" in " ".join([bot.role, bot.mandate]) or bot.tools


# ---------------------------------------------------------------------- applying


@pytest.mark.asyncio
async def test_apply_pack_creates_roster_and_pauses_routines(tmp_path):
    document = _pack(
        bots=[
            {"name": "时效核对员", "tools": ["list_facts", "post_war_room"]},
            {"name": "金额测算员", "tools": ["list_facts"]},
        ],
        groups=[{"name": "办案组", "members": ["Efango", "时效核对员", "金额测算员"]}],
        skills=[{"slug": "pack-skill", "title": "打包技能", "prompt": "请梳理事实。"}],
        routines=[{"kind": "limitation_watch", "interval_minutes": 1440}],
    )
    async with running_app(tmp_path / "pack.db") as client:
        created = await client.post(
            "/api/cases", json={"title": "导入测试", "case_type": "wage_arrears"}
        )
        created.raise_for_status()
        case_id = created.json()["id"]

        response = await client.post(
            f"/api/cases/{case_id}/team-packs/apply", json={"content": document}
        )
        assert response.status_code == 200, response.text
        report = response.json()
        assert report["ok"] is True
        assert all(item["ok"] for item in report["bots"])
        assert all(item["ok"] for item in report["groups"])

        with open_session() as db:
            spawned = db.exec(
                select(AgentDefinition).where(
                    AgentDefinition.case_id == case_id,
                    AgentDefinition.origin == "spawned",
                )
            ).all()
            assert {row.display_name for row in spawned} == {"时效核对员", "金额测算员"}

            groups = db.exec(select(BotGroup).where(BotGroup.case_id == case_id)).all()
            assert len(groups) == 1
            # Efango is a global builtin, not a case-scoped definition, so it is
            # named in the pack for readability but never becomes a member.
            assert "efango" not in groups[0].member_slugs
            assert len(groups[0].member_slugs) == 2

            # A routine created by an import must never start firing on its own.
            routines = db.exec(select(BotRoutine).where(BotRoutine.case_id == case_id)).all()
            assert routines
            assert all(row.enabled is False for row in routines)

            skill = db.exec(select(BotSkill).where(BotSkill.slug == "pack-skill")).first()
            assert skill is not None

            audit = db.exec(select(Case).where(Case.id == case_id)).first()
            assert audit is not None


@pytest.mark.asyncio
async def test_group_needs_two_case_scoped_bots(tmp_path):
    """A pack whose group only names Efango plus one Bot cannot form a group."""
    document = _pack(
        bots=[{"name": "唯一专员"}],
        groups=[{"name": "单人组", "members": ["Efango", "唯一专员"]}],
    )
    async with running_app(tmp_path / "single.db") as client:
        created = await client.post(
            "/api/cases", json={"title": "单人群", "case_type": "wage_arrears"}
        )
        created.raise_for_status()
        case_id = created.json()["id"]
        response = await client.post(
            f"/api/cases/{case_id}/team-packs/apply", json={"content": document}
        )
        assert response.status_code == 200
        report = response.json()
        assert report["bots"][0]["ok"] is True
        assert report["groups"][0]["ok"] is False
        assert "至少" in (report["groups"][0]["reason"] or "")


@pytest.mark.asyncio
async def test_apply_pack_refuses_area_mismatch(tmp_path):
    document = _pack(practice_area="contract_review")
    async with running_app(tmp_path / "mismatch.db") as client:
        created = await client.post(
            "/api/cases", json={"title": "劳动案", "case_type": "wage_arrears"}
        )
        created.raise_for_status()
        case_id = created.json()["id"]
        response = await client.post(
            f"/api/cases/{case_id}/team-packs/apply", json={"content": document}
        )
        assert response.status_code == 409
        assert "领域" in response.json()["detail"]


@pytest.mark.asyncio
async def test_apply_pack_is_rejected_for_unknown_case(tmp_path):
    async with running_app(tmp_path / "missing.db") as client:
        response = await client.post(
            "/api/cases/does-not-exist/team-packs/apply", json={"content": MINIMAL}
        )
        assert response.status_code == 404


@pytest.mark.asyncio
async def test_apply_pack_never_overwrites_existing_skill(tmp_path):
    document = _pack(
        skills=[{"slug": "case-summary", "title": "覆盖尝试", "prompt": "覆盖内置技能。"}]
    )
    async with running_app(tmp_path / "skill.db") as client:
        created = await client.post(
            "/api/cases", json={"title": "技能测试", "case_type": "wage_arrears"}
        )
        created.raise_for_status()
        case_id = created.json()["id"]
        response = await client.post(
            f"/api/cases/{case_id}/team-packs/apply", json={"content": document}
        )
        assert response.status_code == 200
        report = response.json()
        assert report["skills"][0]["ok"] is False
        with open_session() as db:
            row = db.exec(select(BotSkill).where(BotSkill.slug == "case-summary")).first()
            assert row is not None
            assert row.title != "覆盖尝试"


@pytest.mark.asyncio
async def test_apply_pack_rejects_bad_document_over_http(tmp_path):
    async with running_app(tmp_path / "bad.db") as client:
        created = await client.post(
            "/api/cases", json={"title": "坏模板", "case_type": "wage_arrears"}
        )
        created.raise_for_status()
        case_id = created.json()["id"]
        response = await client.post(
            f"/api/cases/{case_id}/team-packs/apply",
            json={"content": _pack(extra="api_key: leaked")},
        )
        assert response.status_code == 400
        assert "api_key" in response.json()["detail"]


@pytest.mark.asyncio
async def test_preview_endpoint_does_not_create_anything(tmp_path):
    async with running_app(tmp_path / "preview.db") as client:
        created = await client.post(
            "/api/cases", json={"title": "预览测试", "case_type": "wage_arrears"}
        )
        created.raise_for_status()
        case_id = created.json()["id"]
        response = await client.post(
            "/api/team-packs/preview",
            json={"content": _pack(bots=[{"name": "预览员"}])},
        )
        assert response.status_code == 200
        assert response.json()["preview"]["would_create"]["bots"] == 1
        with open_session() as db:
            spawned = db.exec(
                select(AgentDefinition).where(
                    AgentDefinition.case_id == case_id,
                    AgentDefinition.origin == "spawned",
                )
            ).all()
            assert spawned == []


@pytest.mark.asyncio
async def test_list_and_get_pack_endpoints(tmp_path):
    async with running_app(tmp_path / "list.db") as client:
        listed = await client.get("/api/team-packs")
        assert listed.status_code == 200
        assert listed.json()["packs"]

        single = await client.get("/api/team-packs/labor-dispute-team")
        assert single.status_code == 200
        assert single.json()["pack"]["slug"] == "labor-dispute-team"

        missing = await client.get("/api/team-packs/not-real")
        assert missing.status_code == 404


@pytest.mark.asyncio
async def test_practice_area_endpoint(tmp_path):
    async with running_app(tmp_path / "areas.db") as client:
        response = await client.get("/api/practice-areas")
        assert response.status_code == 200
        areas = {item["slug"]: item for item in response.json()["practice_areas"]}
        assert areas["labor_dispute"]["has_knowledge_base"] is True
        assert areas["general_legal"]["has_knowledge_base"] is False
        assert areas["contract_review"]["has_knowledge_base"] is True


# ------------------------------------------------------- statute isolation by area


@pytest.mark.asyncio
async def test_kb_search_refuses_to_serve_labor_law_to_other_areas(tmp_path):
    async with running_app(tmp_path / "kb.db") as client:
        created = await client.post(
            "/api/cases", json={"title": "合同案", "case_type": "general_legal"}
        )
        created.raise_for_status()
        case_id = created.json()["id"]
        response = await client.get(f"/api/kb/search?q=工资&case_id={case_id}")
        assert response.status_code == 200
        payload = response.json()
        assert payload["articles"] == []
        assert payload["coverage_status"] == "no_knowledge_base"
        assert payload["coverage_notice"]


@pytest.mark.asyncio
async def test_kb_search_still_serves_labor_area(tmp_path):
    async with running_app(tmp_path / "kb2.db") as client:
        created = await client.post(
            "/api/cases", json={"title": "劳动案", "case_type": "wage_arrears"}
        )
        created.raise_for_status()
        case_id = created.json()["id"]
        response = await client.get(f"/api/kb/search?q=工资&case_id={case_id}")
        assert response.status_code == 200
        payload = response.json()
        assert payload["articles"], "劳动争议领域必须仍能检索到法规"


def test_search_statutes_tool_refuses_area_without_knowledge_base(isolated_db):
    from app.tools.registry import ToolContext, execute_tool

    with open_session() as db:
        case_id = _make_case(db, case_type="general_legal")
        ctx = _research_context(db, case_id)
        result = execute_tool(ctx, "search_statutes", {"query": "违约责任"})
        assert result.get("ok") is False
        assert result.get("reason") == "no_knowledge_base"
        assert result.get("articles") == []


def test_save_citation_tool_refuses_area_without_knowledge_base(isolated_db):
    from app.tools.registry import ToolContext, execute_tool

    with open_session() as db:
        case_id = _make_case(db, case_type="general_legal")
        ctx = _research_context(db, case_id)
        result = execute_tool(
            ctx,
            "save_citation",
            {
                "kb_id": "labor-law-3",
                "statute_name": "中华人民共和国劳动法",
                "article_no": "第三条",
                "text": "编造的条文",
            },
        )
        assert result.get("ok") is False
        assert result.get("reason") == "no_knowledge_base"


def test_search_statutes_tool_still_works_for_labor_area(isolated_db):
    from app.tools.registry import ToolContext, execute_tool

    with open_session() as db:
        case_id = _make_case(db, case_type="wage_arrears")
        ctx = _research_context(db, case_id)
        result = execute_tool(ctx, "search_statutes", {"query": "工资"})
        assert result.get("ok") is True
        assert result.get("articles")


# ----------------------------------------------------------------------- exporting


def test_export_round_trips_and_carries_no_state(isolated_db):
    with open_session() as db:
        case_id = _make_case(db, case_type="wage_arrears")
        apply_pack(
            db,
            case_id,
            _pack(bots=[{"name": "导出员", "tools": ["list_facts"]}]),
            actor="user",
        )
        document = export_pack(db, case_id, name="导出团队", slug="exported-team")

    assert "导出员" in document
    repacked = parse_pack(document, source="export")
    assert repacked.slug == "exported-team"
    assert repacked.practice_area == "labor_dispute"
    assert [bot.name for bot in repacked.bots] == ["导出员"]
    # Nothing beyond structure may survive the round trip.
    for forbidden in ("api_key", "token", "password", "conversation", "memory", "computer"):
        assert forbidden not in document


def test_export_rejects_bad_slug(isolated_db):
    with open_session() as db:
        case_id = _make_case(db)
        with pytest.raises(TeamPackError):
            export_pack(db, case_id, name="名称", slug="Bad Slug!")


@pytest.mark.asyncio
async def test_every_builtin_pack_imports_cleanly(tmp_path):
    """Each shipped pack must actually install, not merely parse."""
    from app.services.team_packs import PACK_DIR

    for path in sorted(PACK_DIR.glob("*.md")):
        document = path.read_text(encoding="utf-8")
        pack = parse_pack(document, source="builtin")
        async with running_app(tmp_path / f"{pack.slug}.db") as client:
            created = await client.post(
                "/api/cases",
                json={"title": pack.name, "case_type": pack.practice_area},
            )
            if created.status_code == 400:
                # The area's default case type differs from the area slug.
                area = PRACTICE_AREAS[pack.practice_area]
                created = await client.post(
                    "/api/cases",
                    json={"title": pack.name, "case_type": area.default_case_type},
                )
            created.raise_for_status()
            case_id = created.json()["id"]

            response = await client.post(
                f"/api/cases/{case_id}/team-packs/apply", json={"content": document}
            )
            assert response.status_code == 200, f"{pack.slug}: {response.text}"
            report = response.json()
            assert all(item["ok"] for item in report["bots"]), f"{pack.slug}: {report['bots']}"
            assert all(item["ok"] for item in report["groups"]), f"{pack.slug}: {report['groups']}"
            # Every imported routine stays paused.
            assert all(
                item["enabled"] is False for item in report["routines"] if item["ok"]
            ), pack.slug

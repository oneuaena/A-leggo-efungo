import json

import pytest

from app.tools.catalog import PLATFORM_TOOL_NAMES, SUPERVISOR_ONLY
from app.tools.registry import ToolContext, execute_tool
from tests.harness import open_demo, running_app, wait_status

pytestmark = pytest.mark.asyncio


async def _spawn_until_cap(client, case_id: str) -> None:
    bots = (await client.get(f"/api/cases/{case_id}/bots")).json()["bots"]
    have = sum(1 for bot in bots if bot["origin"] == "spawned")
    index = 0
    while have < 5:
        index += 1
        response = await client.post(
            f"/api/cases/{case_id}/bots",
            json={
                "name": f"程序协助{index}",
                "role": "只整理已有材料",
                "mandate": "不新增法律结论，只把已有事实列清楚。",
                "tool_allowlist": ["list_facts", "post_war_room"],
            },
        )
        assert response.status_code == 200, response.text
        have += 1
    overflow = await client.post(
        f"/api/cases/{case_id}/bots",
        json={
            "name": "程序协助溢出",
            "role": "不应被创建",
            "mandate": "这条创建应当失败。",
            "tool_allowlist": ["list_facts", "post_war_room"],
        },
    )
    assert overflow.status_code == 409
    assert "上限" in overflow.json()["detail"]
    war = (await client.get(f"/api/cases/{case_id}/war-room")).json()["messages"]
    assert any("上限" in item["body"] for item in war)
    bots = (await client.get(f"/api/cases/{case_id}/bots")).json()["bots"]
    assert sum(1 for bot in bots if bot["origin"] == "spawned") == 5


async def test_spawn_speaks_and_guards_reject(tmp_path):
    db_path = tmp_path / "spawn.db"
    async with running_app(db_path) as client:
        case_id = await open_demo(client)
        await wait_status(client, case_id, "waiting_user")
        bots = (await client.get(f"/api/cases/{case_id}/bots")).json()["bots"]
        specialist = next(bot for bot in bots if bot["display_name"] == "劳动关系补强专员")
        assert specialist["origin"] == "spawned"
        assert specialist["status"] == "active"
        assert specialist["system_prompt"]
        assert "劳动关系补强" in specialist["system_prompt"]
        efango = next(bot for bot in bots if bot["slug"] == "efango")
        assert specialist["system_prompt"] != efango["system_prompt"]
        allow = set(specialist["tool_allowlist"])
        assert allow <= PLATFORM_TOOL_NAMES
        assert allow.isdisjoint(SUPERVISOR_ONLY)
        assert "write_fact_node" not in allow
        detail = (await client.get(f"/api/cases/{case_id}")).json()
        assert any(
            agent["slug"] == specialist["slug"] and agent["last_task_status"] == "done"
            for agent in detail["agents"]
        )
        war = (await client.get(f"/api/cases/{case_id}/war-room")).json()["messages"]
        assert any(item["sender"] == specialist["slug"] for item in war)
        assert any("新同事加入" in item["body"] for item in war)

        from app.db import session as open_session

        with open_session() as db:
            denied = execute_tool(
                ToolContext(
                    session=db,
                    case_id=case_id,
                    agent_slug=specialist["slug"],
                    allowlist=list(specialist["tool_allowlist"]),
                    enqueue=lambda _task_id: None,
                    task_kind="specialist_work",
                    display_name=specialist["display_name"],
                ),
                "notify_user",
                {"body": "不该发出去"},
            )
            assert denied["ok"] is False
            impersonated = execute_tool(
                ToolContext(
                    session=db,
                    case_id=case_id,
                    agent_slug="efango",
                    allowlist=["spawn_agent", "post_war_room", "notify_user"],
                    enqueue=lambda _task_id: None,
                    task_kind="efango_gate",
                    display_name="Efango",
                ),
                "spawn_agent",
                {
                    "name": "Efango",
                    "role": "冒充",
                    "mandate": "试图冒用首席身份。",
                    "tool_allowlist": ["list_facts"],
                },
            )
            assert impersonated["ok"] is False
        audit = (await client.get(f"/api/cases/{case_id}/audit")).json()["entries"]
        assert any(item["action"] == "tool_denied" for item in audit)
        assert any(item["action"] == "spawn_rejected" and item["payload"].get("reason") == "impersonation" for item in audit)

        bad_tool = await client.post(
            f"/api/cases/{case_id}/bots",
            json={
                "name": "越权网络专员",
                "role": "不该存在",
                "mandate": "试图拿平台外工具。",
                "tool_allowlist": ["http_request"],
            },
        )
        assert bad_tool.status_code == 409
        await _spawn_until_cap(client, case_id)
        retired = await client.post(f"/api/cases/{case_id}/bots/{specialist['id']}/retire")
        assert retired.status_code == 200
        blocked = await client.post(
            f"/api/cases/{case_id}/bots",
            json={
                "name": "劳动关系补强专员",
                "role": "事实劳动关系履行证据补强",
                "mandate": "试图把用户停用的专员重新启用。",
                "tool_allowlist": ["list_facts", "post_war_room"],
            },
        )
        assert blocked.status_code == 409
        bots = (await client.get(f"/api/cases/{case_id}/bots")).json()["bots"]
        again = next(bot for bot in bots if bot["id"] == specialist["id"])
        assert again["status"] == "disabled"
        assert again["disabled_by"] == "user"

    async with running_app(db_path) as client:
        bots = (await client.get(f"/api/cases/{case_id}/bots")).json()["bots"]
        again = next(bot for bot in bots if bot["id"] == specialist["id"])
        assert again["status"] == "disabled"
        assert again["system_prompt"]


async def test_proactive_message_persists_and_replays_on_sse(tmp_path):
    db_path = tmp_path / "proactive.db"
    async with running_app(db_path) as client:
        case_id = await open_demo(client)
        detail = await wait_status(client, case_id, "waiting_user")
        messages = (await client.get(f"/api/cases/{case_id}/messages?channel=user")).json()["messages"]
        assert all(item["sender"] != "user" for item in messages)
        proactive = [item for item in messages if item["proactive"] is True]
        assert proactive
        joined = "\n".join(item["body"] for item in proactive)
        assert "审查" in joined
        assert "补" in joined
        assert detail["unread_count"] >= 1
        assert any(item["read_at"] is None for item in proactive)
        assert any(item["status"] == "open" for item in detail["actions"])
        replay = await client.get(
            f"/api/cases/{case_id}/stream?once=1",
            headers={"Last-Event-ID": "0"},
        )
        assert replay.status_code == 200
        assert "event: case-event" in replay.text
        assert '"proactive": true' in replay.text

    async with running_app(db_path) as client:
        detail = (await client.get(f"/api/cases/{case_id}")).json()
        assert detail["status"] == "waiting_user"
        assert detail["unread_count"] >= 1
        assert any(item["status"] == "open" for item in detail["actions"])
        messages = (await client.get(f"/api/cases/{case_id}/messages?channel=user")).json()["messages"]
        assert any(item["proactive"] is True and item["read_at"] is None for item in messages)
        replay = await client.get(f"/api/cases/{case_id}/stream?once=1&last_event_id=0")
        assert '"proactive": true' in replay.text
        payload = json.loads(replay.text.split("data: ", 1)[1].split("\n", 1)[0])
        assert payload["id"] is None or payload["id"] >= 1

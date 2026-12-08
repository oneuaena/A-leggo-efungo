"""Platform tool names. Spawned agents may only receive a subset."""

from __future__ import annotations

PLATFORM_TOOL_NAMES = frozenset(
    {
        "search_statutes",
        "search_evidence",
        "list_evidence",
        "parse_evidence",
        "write_fact_node",
        "list_facts",
        "list_citations",
        "save_citation",
        "record_unverified",
        "post_war_room",
        "cite_evidence",
        "list_challenges",
        "create_action_item",
        "set_case_status",
        "spawn_agent",
        "disable_agent",
        "dispatch_task",
        "dispatch_pipeline",
        "notify_user",
        "reply_user",
        "create_subbot",
        "create_bot_group",
        "post_bot_group_message",
        "handoff_group_reply",
        "propose_agent_memory",
    }
)

# Subagents cannot spawn or take other control actions. DeerFlow keeps that off by default.
NON_DELEGABLE_TOOLS = frozenset(
    {
        "spawn_agent",
        "disable_agent",
        "set_case_status",
        "notify_user",
        "dispatch_task",
        "dispatch_pipeline",
        "create_action_item",
    }
)

DELEGABLE_TOOLS = PLATFORM_TOOL_NAMES - NON_DELEGABLE_TOOLS
SUPERVISOR_ONLY = NON_DELEGABLE_TOOLS

FORBIDDEN_TOOLS = frozenset(
    {
        "exec",
        "python",
        "shell",
        "http_request",
        "network",
        "delete_audit",
        "rewrite_prompt",
        "code",
    }
)

EFANGO_TOOLS = [
    "post_war_room",
    "list_facts",
    "list_evidence",
    "search_evidence",
    "list_citations",
    "list_challenges",
    "cite_evidence",
    "create_action_item",
    "set_case_status",
    "spawn_agent",
    "disable_agent",
    "dispatch_task",
    "dispatch_pipeline",
    "notify_user",
    "reply_user",
    "create_subbot",
    "create_bot_group",
    "post_bot_group_message",
    "propose_agent_memory",
]

EVIDENCE_TOOLS = [
    "parse_evidence",
    "list_evidence",
    "search_evidence",
    "write_fact_node",
    "list_facts",
    "post_war_room",
    "cite_evidence",
    "reply_user",
    "create_subbot",
    "create_bot_group",
    "post_bot_group_message",
    "propose_agent_memory",
]

RESEARCH_TOOLS = [
    "search_statutes",
    "save_citation",
    "record_unverified",
    "list_facts",
    "list_evidence",
    "post_war_room",
    "cite_evidence",
    "reply_user",
    "create_subbot",
    "create_bot_group",
    "post_bot_group_message",
    "propose_agent_memory",
]

ADVERSARIAL_TOOLS = [
    "list_facts",
    "list_evidence",
    "search_evidence",
    "list_citations",
    "list_challenges",
    "post_war_room",
    "cite_evidence",
    "reply_user",
    "create_subbot",
    "create_bot_group",
    "post_bot_group_message",
    "propose_agent_memory",
]

REVIEW_TOOLS = [
    "list_facts",
    "list_evidence",
    "search_evidence",
    "list_citations",
    "list_challenges",
    "post_war_room",
    "cite_evidence",
    "reply_user",
    "create_subbot",
    "create_bot_group",
    "post_bot_group_message",
    "propose_agent_memory",
]

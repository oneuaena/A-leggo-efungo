"""Team packs: one portable file that installs a whole firm team into a case.

A pack is Markdown with a YAML frontmatter block. The frontmatter is the
machine-readable part; the body is an ordinary playbook a human (or a model) can
read. This mirrors the portable-team idea used by other open-source agent
workspaces, but the import path here is built on this project's own safety
model and never copies another project's code.

What a pack may carry:
  - bots (name, role, mandate, tool allowlist)
  - bot groups (name, purpose, members, reply mode)
  - slash skills (slug, title, description, prompt)
  - routines (preset kinds and custom read-only checks)

What a pack may never carry, and what import therefore strips or refuses:
  - API keys, tokens, passwords, connector credentials or any secret-looking text
  - conversation history, memory notes, approvals, audit rows
  - computer access, connector assignments, device pairings
  - model choices, permission grants beyond the delegable tool set

Imported bots arrive with tools off unless the pack asks for a delegable subset,
routines arrive paused, and every import is written to the audit log.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

import yaml
from sqlmodel import Session, select

from app.audit import write_audit
from app.clock import now_iso
from app.config import BACKEND_ROOT
from app.models import AgentDefinition, BotGroup, BotRoutine, BotSkill, Case
from app.practice_areas import area_for_case_type, get_area
from app.services.bot_features import _ROUTINE_KINDS, create_custom_routine
from app.services.bot_groups import MAX_GROUP_MEMBERS, MIN_GROUP_MEMBERS, create_bot_group
from app.services.roster import SPAWN_CAP, spawn_agent
from app.tools.catalog import DELEGABLE_TOOLS, FORBIDDEN_TOOLS, PLATFORM_TOOL_NAMES

PACK_DIR = BACKEND_ROOT / "data" / "team_packs"
PACK_FORMAT_VERSION = 1

MAX_PACK_BYTES = 256 * 1024
MAX_BOTS_PER_PACK = SPAWN_CAP
MAX_GROUPS_PER_PACK = 3
MAX_SKILLS_PER_PACK = 10
MAX_ROUTINES_PER_PACK = 6
MAX_NAME_CHARS = 40
MAX_ROLE_CHARS = 200
MAX_MANDATE_CHARS = 1000
MAX_TEXT_CHARS = 4000
MAX_INSTRUCTIONS_CHARS = 4000

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,39}$")
_FRONTMATTER_RE = re.compile(r"\A---\s*\r?\n(.*?)\r?\n---\s*(?:\r?\n|\Z)", re.DOTALL)

# Keys that must never appear in a pack. They are refused rather than silently
# dropped so a pack author learns their file is not portable.
_FORBIDDEN_KEYS = frozenset(
    {
        "api_key",
        "apikey",
        "api_keys",
        "token",
        "tokens",
        "access_token",
        "refresh_token",
        "password",
        "passwd",
        "secret",
        "secrets",
        "client_secret",
        "credentials",
        "credential",
        "private_key",
        "auth",
        "authorization",
        "cookie",
        "cookies",
        "session",
        "sessions",
        "conversation",
        "conversations",
        "messages",
        "history",
        "memory",
        "memories",
        "approval",
        "approvals",
        "permission",
        "permissions",
        "computer",
        "computers",
        "computer_access",
        "connector",
        "connectors",
        "pairing",
        "devices",
        "model",
        "models",
        "llm",
        "audit",
    }
)

# Value patterns that look like credentials. A pack containing one is refused.
_SECRET_VALUE_RE = re.compile(
    r"(sk-[A-Za-z0-9]{16,}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}"
    r"|xox[baprs]-[A-Za-z0-9-]{10,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})"
)


class TeamPackError(ValueError):
    """A pack could not be parsed or violates a portability rule."""


@dataclass
class PackBot:
    name: str
    role: str
    mandate: str
    tools: list[str] = field(default_factory=list)

    def to_payload(self) -> dict:
        return {
            "name": self.name,
            "role": self.role,
            "mandate": self.mandate,
            "tools": list(self.tools),
        }


@dataclass
class PackGroup:
    name: str
    purpose: str = ""
    members: list[str] = field(default_factory=list)
    reply_mode: str = "roundtable"

    def to_payload(self) -> dict:
        return {
            "name": self.name,
            "purpose": self.purpose,
            "members": list(self.members),
            "reply_mode": self.reply_mode,
        }


@dataclass
class PackSkill:
    slug: str
    title: str
    description: str
    prompt: str

    def to_payload(self) -> dict:
        return {
            "slug": self.slug,
            "title": self.title,
            "description": self.description,
            "prompt": self.prompt,
        }


@dataclass
class PackRoutine:
    kind: str
    title: str = ""
    prompt: str = ""
    interval_minutes: int = 1440

    def to_payload(self) -> dict:
        return {
            "kind": self.kind,
            "title": self.title,
            "prompt": self.prompt,
            "interval_minutes": self.interval_minutes,
        }


@dataclass
class TeamPack:
    slug: str
    name: str
    description: str
    practice_area: str
    version: int = PACK_FORMAT_VERSION
    author: str = ""
    shared_instructions: str = ""
    bots: list[PackBot] = field(default_factory=list)
    groups: list[PackGroup] = field(default_factory=list)
    skills: list[PackSkill] = field(default_factory=list)
    routines: list[PackRoutine] = field(default_factory=list)
    playbook: str = ""
    source: str = "builtin"
    warnings: list[str] = field(default_factory=list)

    def to_payload(self) -> dict:
        area = get_area(self.practice_area)
        return {
            "slug": self.slug,
            "name": self.name,
            "description": self.description,
            "practice_area": self.practice_area,
            "practice_area_name": area.display_name if area else self.practice_area,
            "version": self.version,
            "author": self.author,
            "shared_instructions": self.shared_instructions,
            "bots": [bot.to_payload() for bot in self.bots],
            "groups": [group.to_payload() for group in self.groups],
            "skills": [skill.to_payload() for skill in self.skills],
            "routines": [routine.to_payload() for routine in self.routines],
            "playbook": self.playbook,
            "source": self.source,
            "warnings": list(self.warnings),
            "coverage_status": area.coverage_status if area else "unknown",
            "coverage_notice": area.coverage_notice if area else "",
        }


def _require_text(value, label: str, *, max_chars: int, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise TeamPackError(f"{label} 必须是文字")
    text = value.strip()
    if not text and not allow_empty:
        raise TeamPackError(f"{label} 不能为空")
    if len(text) > max_chars:
        raise TeamPackError(f"{label} 不能超过 {max_chars} 个字符")
    if _SECRET_VALUE_RE.search(text):
        raise TeamPackError(f"{label} 含有疑似凭据内容，团队模板不能携带密钥或令牌")
    return text


def _reject_forbidden_keys(node, path: str = "") -> None:
    """Refuse any key that would make a pack carry state it must not carry."""
    if isinstance(node, dict):
        for key, value in node.items():
            key_text = str(key).strip().lower()
            if key_text in _FORBIDDEN_KEYS:
                location = f"{path}.{key}" if path else str(key)
                raise TeamPackError(
                    f"团队模板不能包含字段 {location}：模板不携带凭据、对话、记忆、"
                    "权限、电脑访问或模型设置"
                )
            _reject_forbidden_keys(value, f"{path}.{key}" if path else str(key))
    elif isinstance(node, list):
        for index, item in enumerate(node):
            _reject_forbidden_keys(item, f"{path}[{index}]")


def _clean_tools(value, label: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise TeamPackError(f"{label} 必须是列表")
    tools: list[str] = []
    for item in value:
        name = _require_text(item, f"{label} 中的工具名", max_chars=60)
        if name in FORBIDDEN_TOOLS:
            raise TeamPackError(f"{label} 不能请求被禁止的工具：{name}")
        if name not in PLATFORM_TOOL_NAMES:
            raise TeamPackError(f"{label} 只能使用平台工具：{name}")
        if name not in DELEGABLE_TOOLS:
            raise TeamPackError(
                f"{label} 不能授予主管专用工具：{name}（该工具只能由 Efango 或用户使用）"
            )
        if name not in tools:
            tools.append(name)
    return tools


def parse_pack(text: str, *, source: str = "import") -> TeamPack:
    """Parse and validate a pack document. Raises TeamPackError on any problem."""
    if not isinstance(text, str) or not text.strip():
        raise TeamPackError("团队模板内容为空")
    if len(text.encode("utf-8")) > MAX_PACK_BYTES:
        raise TeamPackError(f"团队模板不能超过 {MAX_PACK_BYTES // 1024} KiB")
    if _SECRET_VALUE_RE.search(text):
        raise TeamPackError("团队模板含有疑似凭据内容，模板不携带密钥或令牌")

    match = _FRONTMATTER_RE.match(text)
    if match is None:
        raise TeamPackError("团队模板必须以 YAML frontmatter（--- 开头）开始")
    raw_front = match.group(1)
    body = text[match.end() :]
    try:
        data = yaml.safe_load(raw_front)
    except yaml.YAMLError as exc:
        raise TeamPackError(f"团队模板的 YAML 无法解析：{exc}") from exc
    if not isinstance(data, dict):
        raise TeamPackError("团队模板的 frontmatter 必须是键值映射")

    _reject_forbidden_keys(data)

    version = data.get("version", PACK_FORMAT_VERSION)
    if not isinstance(version, int) or version != PACK_FORMAT_VERSION:
        raise TeamPackError(f"不支持的模板版本：{version}（当前支持 {PACK_FORMAT_VERSION}）")

    slug = _require_text(data.get("slug"), "slug", max_chars=40).lower()
    if not _SLUG_RE.fullmatch(slug):
        raise TeamPackError("slug 仅支持小写字母、数字、短横线和下划线")
    name = _require_text(data.get("name"), "name", max_chars=MAX_NAME_CHARS)
    description = _require_text(
        data.get("description", ""), "description", max_chars=500, allow_empty=True
    )
    practice_area = _require_text(data.get("practice_area"), "practice_area", max_chars=40).lower()
    area = get_area(practice_area)
    if area is None:
        raise TeamPackError(f"未知的业务领域：{practice_area}")
    author = _require_text(data.get("author", ""), "author", max_chars=120, allow_empty=True)
    shared_instructions = _require_text(
        data.get("shared_instructions", ""),
        "shared_instructions",
        max_chars=MAX_INSTRUCTIONS_CHARS,
        allow_empty=True,
    )

    warnings: list[str] = []
    if not area.has_knowledge_base:
        warnings.append(
            f"{area.display_name}领域尚未接入已核验的法规知识库：导入后 Bot 只能做事实梳理、"
            "清单和文书结构，不能引用法条或输出法律意见。"
        )

    raw_bots = data.get("bots") or []
    if not isinstance(raw_bots, list):
        raise TeamPackError("bots 必须是列表")
    if len(raw_bots) > MAX_BOTS_PER_PACK:
        raise TeamPackError(f"每个模板最多定义 {MAX_BOTS_PER_PACK} 名增补 Bot")
    bots: list[PackBot] = []
    seen_names: set[str] = set()
    for index, item in enumerate(raw_bots):
        if not isinstance(item, dict):
            raise TeamPackError(f"bots[{index}] 必须是键值映射")
        bot_name = _require_text(item.get("name"), f"bots[{index}].name", max_chars=MAX_NAME_CHARS)
        folded = bot_name.casefold()
        if folded in seen_names:
            raise TeamPackError(f"模板中有重名 Bot：{bot_name}")
        seen_names.add(folded)
        bots.append(
            PackBot(
                name=bot_name,
                role=_require_text(item.get("role"), f"bots[{index}].role", max_chars=MAX_ROLE_CHARS),
                mandate=_require_text(
                    item.get("mandate"), f"bots[{index}].mandate", max_chars=MAX_MANDATE_CHARS
                ),
                tools=_clean_tools(item.get("tools"), f"bots[{index}].tools"),
            )
        )

    raw_groups = data.get("groups") or []
    if not isinstance(raw_groups, list):
        raise TeamPackError("groups 必须是列表")
    if len(raw_groups) > MAX_GROUPS_PER_PACK:
        raise TeamPackError(f"每个模板最多定义 {MAX_GROUPS_PER_PACK} 个群聊")
    groups: list[PackGroup] = []
    for index, item in enumerate(raw_groups):
        if not isinstance(item, dict):
            raise TeamPackError(f"groups[{index}] 必须是键值映射")
        members = item.get("members") or []
        if not isinstance(members, list):
            raise TeamPackError(f"groups[{index}].members 必须是列表")
        clean_members = [
            _require_text(member, f"groups[{index}].members", max_chars=MAX_NAME_CHARS)
            for member in members
        ]
        if clean_members and not MIN_GROUP_MEMBERS <= len(clean_members) <= MAX_GROUP_MEMBERS:
            raise TeamPackError(
                f"groups[{index}] 的成员数需在 {MIN_GROUP_MEMBERS}–{MAX_GROUP_MEMBERS} 之间"
            )
        reply_mode = str(item.get("reply_mode") or "roundtable").strip().lower()
        if reply_mode not in {"roundtable", "relay"}:
            raise TeamPackError(f"groups[{index}].reply_mode 只能是 roundtable 或 relay")
        groups.append(
            PackGroup(
                name=_require_text(item.get("name"), f"groups[{index}].name", max_chars=80),
                purpose=_require_text(
                    item.get("purpose", ""),
                    f"groups[{index}].purpose",
                    max_chars=500,
                    allow_empty=True,
                ),
                members=clean_members,
                reply_mode=reply_mode,
            )
        )

    raw_skills = data.get("skills") or []
    if not isinstance(raw_skills, list):
        raise TeamPackError("skills 必须是列表")
    if len(raw_skills) > MAX_SKILLS_PER_PACK:
        raise TeamPackError(f"每个模板最多定义 {MAX_SKILLS_PER_PACK} 个快捷技能")
    skills: list[PackSkill] = []
    seen_slugs: set[str] = set()
    for index, item in enumerate(raw_skills):
        if not isinstance(item, dict):
            raise TeamPackError(f"skills[{index}] 必须是键值映射")
        skill_slug = _require_text(item.get("slug"), f"skills[{index}].slug", max_chars=40).lower()
        if not _SLUG_RE.fullmatch(skill_slug):
            raise TeamPackError(f"skills[{index}].slug 格式不合法：{skill_slug}")
        if skill_slug in seen_slugs:
            raise TeamPackError(f"模板中有重复的技能 slug：{skill_slug}")
        seen_slugs.add(skill_slug)
        skills.append(
            PackSkill(
                slug=skill_slug,
                title=_require_text(item.get("title"), f"skills[{index}].title", max_chars=80),
                description=_require_text(
                    item.get("description", ""),
                    f"skills[{index}].description",
                    max_chars=240,
                    allow_empty=True,
                ),
                prompt=_require_text(item.get("prompt"), f"skills[{index}].prompt", max_chars=MAX_TEXT_CHARS),
            )
        )

    raw_routines = data.get("routines") or []
    if not isinstance(raw_routines, list):
        raise TeamPackError("routines 必须是列表")
    if len(raw_routines) > MAX_ROUTINES_PER_PACK:
        raise TeamPackError(f"每个模板最多定义 {MAX_ROUTINES_PER_PACK} 个巡检")
    routines: list[PackRoutine] = []
    for index, item in enumerate(raw_routines):
        if not isinstance(item, dict):
            raise TeamPackError(f"routines[{index}] 必须是键值映射")
        kind = _require_text(item.get("kind"), f"routines[{index}].kind", max_chars=40).lower()
        if kind != "custom" and kind not in _ROUTINE_KINDS:
            raise TeamPackError(
                f"routines[{index}].kind 只能是 custom 或 {'、'.join(sorted(_ROUTINE_KINDS))}"
            )
        if kind not in area.routine_kinds and kind != "custom":
            raise TeamPackError(
                f"routines[{index}].kind={kind} 不适用于 {area.display_name}领域"
            )
        interval = item.get("interval_minutes", 1440)
        if not isinstance(interval, int) or isinstance(interval, bool):
            raise TeamPackError(f"routines[{index}].interval_minutes 必须是整数")
        if not 60 <= interval <= 525_600:
            raise TeamPackError(f"routines[{index}].interval_minutes 需在 60 到 525600 之间")
        title = _require_text(
            item.get("title", ""), f"routines[{index}].title", max_chars=100, allow_empty=True
        )
        prompt = _require_text(
            item.get("prompt", ""),
            f"routines[{index}].prompt",
            max_chars=MAX_TEXT_CHARS,
            allow_empty=True,
        )
        if kind == "custom" and (not title or not prompt):
            raise TeamPackError(f"routines[{index}] 是自定义巡检，必须同时提供 title 和 prompt")
        routines.append(
            PackRoutine(kind=kind, title=title, prompt=prompt, interval_minutes=interval)
        )

    playbook = body.strip()
    if len(playbook) > MAX_TEXT_CHARS * 4:
        raise TeamPackError("模板正文（playbook）过长")

    return TeamPack(
        slug=slug,
        name=name,
        description=description,
        practice_area=practice_area,
        version=version,
        author=author,
        shared_instructions=shared_instructions,
        bots=bots,
        groups=groups,
        skills=skills,
        routines=routines,
        playbook=playbook,
        source=source,
        warnings=warnings,
    )


def load_builtin_packs() -> list[TeamPack]:
    """Read every pack shipped in data/team_packs. A broken file is skipped."""
    packs: list[TeamPack] = []
    if not PACK_DIR.is_dir():
        return packs
    for path in sorted(PACK_DIR.glob("*.md")):
        try:
            packs.append(parse_pack(path.read_text(encoding="utf-8"), source="builtin"))
        except (TeamPackError, OSError):
            # A malformed shipped file must not take the whole app down; it is
            # simply not offered for import.
            continue
    return packs


def list_builtin_packs() -> list[dict]:
    return [pack.to_payload() for pack in load_builtin_packs()]


def get_builtin_pack(slug: str) -> TeamPack | None:
    for pack in load_builtin_packs():
        if pack.slug == slug:
            return pack
    return None


def preview_pack(text: str) -> dict:
    """Parse a pack and describe exactly what an import would create."""
    pack = parse_pack(text, source="import")
    payload = pack.to_payload()
    area = get_area(pack.practice_area)
    payload["would_create"] = {
        "bots": len(pack.bots),
        "groups": len(pack.groups),
        "skills": len(pack.skills),
        "routines": len(pack.routines),
    }
    payload["safety"] = {
        "carries_credentials": False,
        "carries_conversations": False,
        "carries_memory": False,
        "carries_computer_access": False,
        "routines_start_paused": True,
        "tools_limited_to_delegable": True,
        "requires_lawyer_review": True,
    }
    payload["area_has_knowledge_base"] = bool(area and area.has_knowledge_base)
    return payload


def _resolve_group_members(
    session: Session, case_id: str, group: PackGroup, slug_by_name: dict[str, str]
) -> list[str]:
    """Map pack member names onto real slugs of bots created in this case.

    Builtin identities such as Efango are global rather than case-scoped, and the
    group service only accepts case-scoped active definitions. A pack may still
    name Efango for readability; that name is simply not passed through as a
    member.
    """
    members: list[str] = []
    for member in group.members:
        folded = member.casefold()
        if folded in {"efango", "首席案件管理"}:
            continue
        candidate = slug_by_name.get(folded)
        if candidate is None:
            continue
        if candidate not in members:
            members.append(candidate)
    return members


def apply_pack(session: Session, case_id: str, text: str, *, actor: str = "user") -> dict:
    """Import a pack into a case. Returns a per-item report; never half-applies silently.

    Bots and groups are created through the existing guarded services, so every
    cap (spawn cap, group caps, tool allowlists) still applies. Routines are
    created paused. Skills are global rows and are only added when the slug is
    free; an existing slug is reported as skipped rather than overwritten.
    """
    pack = parse_pack(text, source="import")
    case = session.get(Case, case_id)
    if case is None or case.status == "deleting":
        return {"ok": False, "reason": "案件不存在"}
    session.refresh(case)

    case_area = area_for_case_type(case.case_type)
    if case_area.slug != pack.practice_area:
        return {
            "ok": False,
            "reason": (
                f"模板属于「{get_area(pack.practice_area).display_name}」领域，"
                f"但本案是「{case_area.display_name}」领域。请先按模板领域新建案件。"
            ),
        }

    report: dict = {
        "ok": True,
        "pack": {"slug": pack.slug, "name": pack.name, "practice_area": pack.practice_area},
        "bots": [],
        "groups": [],
        "skills": [],
        "routines": [],
        "warnings": list(pack.warnings),
    }

    slug_by_name: dict[str, str] = {}
    for bot in pack.bots:
        result = spawn_agent(
            session,
            case_id=case_id,
            name=bot.name,
            role=bot.role,
            mandate=bot.mandate,
            tool_allowlist=list(bot.tools),
            tool_denylist=[],
            created_by=actor if actor == "user" else "efango",
        )
        entry = {
            "name": bot.name,
            "ok": bool(result.get("ok")),
            "slug": result.get("slug"),
            "reason": result.get("reason"),
            "stripped_tools": result.get("stripped_tools") or [],
        }
        report["bots"].append(entry)
        if result.get("ok"):
            slug_by_name[bot.name.casefold()] = result["slug"]

    for group in pack.groups:
        members = _resolve_group_members(session, case_id, group, slug_by_name)
        if len(members) < MIN_GROUP_MEMBERS:
            report["groups"].append(
                {
                    "name": group.name,
                    "ok": False,
                    "reason": (
                        f"群聊至少需要 {MIN_GROUP_MEMBERS} 名本案专员，当前只有 {len(members)} 名"
                        "（模板里的 Efango 是全局内置身份，不计入本案群成员）"
                    ),
                }
            )
            continue
        result = create_bot_group(
            session,
            case_id=case_id,
            name=group.name,
            purpose=group.purpose,
            member_slugs=members,
            created_by="user",
            creator_name="团队模板",
            initial_message="",
            reply_mode=group.reply_mode,
        )
        report["groups"].append(
            {
                "name": group.name,
                "ok": bool(result.get("ok")),
                "reason": result.get("reason"),
                "member_slugs": members,
            }
        )

    for skill in pack.skills:
        existing = session.exec(select(BotSkill).where(BotSkill.slug == skill.slug)).first()
        if existing is not None:
            report["skills"].append(
                {"slug": skill.slug, "ok": False, "reason": "已存在同名快捷技能，未覆盖"}
            )
            continue
        session.add(
            BotSkill(
                id=str(uuid4()),
                slug=skill.slug,
                title=skill.title,
                description=skill.description,
                prompt=skill.prompt,
                enabled=True,
                created_at=now_iso(),
            )
        )
        session.commit()
        report["skills"].append({"slug": skill.slug, "ok": True})

    for routine in pack.routines:
        try:
            if routine.kind == "custom":
                row = create_custom_routine(
                    session,
                    case_id,
                    title=routine.title,
                    prompt=routine.prompt,
                    interval_minutes=routine.interval_minutes,
                )
            else:
                from app.services.bot_features import create_or_update_routine

                row = create_or_update_routine(
                    session, case_id, routine.kind, routine.interval_minutes
                )
            # Routines arrive paused: a schedule must never start firing just
            # because a pack was imported.
            row.enabled = False
            session.add(row)
            session.commit()
            report["routines"].append(
                {"kind": routine.kind, "title": routine.title, "ok": True, "enabled": False}
            )
        except ValueError as exc:
            report["routines"].append(
                {"kind": routine.kind, "title": routine.title, "ok": False, "reason": str(exc)}
            )

    if pack.shared_instructions:
        report["shared_instructions"] = pack.shared_instructions
        report["warnings"].append(
            "模板的共享指令已随导入返回，但不会自动写入任何 Bot 的系统提示词；"
            "请在案卷中人工确认后再使用。"
        )

    write_audit(
        session,
        case_id=case_id,
        actor=actor,
        action="team_pack_applied",
        payload={
            "pack_slug": pack.slug,
            "pack_name": pack.name,
            "practice_area": pack.practice_area,
            "bots_created": sum(1 for item in report["bots"] if item["ok"]),
            "groups_created": sum(1 for item in report["groups"] if item["ok"]),
            "skills_created": sum(1 for item in report["skills"] if item["ok"]),
            "routines_created": sum(1 for item in report["routines"] if item["ok"]),
        },
    )
    return report


def export_pack(session: Session, case_id: str, *, name: str, slug: str) -> str:
    """Export a case's spawned roster as a portable pack document.

    Only structure is exported. Prompts are rebuilt from role and mandate, and
    nothing from conversations, memory, approvals, connectors or computers is
    included.
    """
    case = session.get(Case, case_id)
    if case is None:
        raise TeamPackError("案件不存在")
    area = area_for_case_type(case.case_type)
    definitions = session.exec(
        select(AgentDefinition).where(
            AgentDefinition.case_id == case_id,
            AgentDefinition.origin == "spawned",
            AgentDefinition.status == "active",
        )
    ).all()
    groups = session.exec(
        select(BotGroup).where(BotGroup.case_id == case_id, BotGroup.status == "active")
    ).all()
    clean_slug = (slug or "").strip().lower()
    if not _SLUG_RE.fullmatch(clean_slug):
        raise TeamPackError("slug 仅支持小写字母、数字、短横线和下划线")
    clean_name = _require_text(name, "name", max_chars=MAX_NAME_CHARS)

    front: dict = {
        "version": PACK_FORMAT_VERSION,
        "slug": clean_slug,
        "name": clean_name,
        "description": f"由案卷「{case.title}」导出的团队模板。",
        "practice_area": area.slug,
        "author": "",
        "shared_instructions": "",
        "bots": [
            {
                "name": row.display_name,
                "role": row.role,
                "mandate": "由案卷导出；请补充该 Bot 的具体任务授权。",
                "tools": [tool for tool in (row.tool_allowlist or []) if tool in DELEGABLE_TOOLS],
            }
            for row in definitions
        ],
        "groups": [
            {
                "name": group.name,
                "purpose": group.purpose,
                "members": [
                    "Efango"
                    if member == "efango"
                    else next(
                        (
                            row.display_name
                            for row in definitions
                            if row.slug == member
                        ),
                        member,
                    )
                    for member in (group.member_slugs or [])
                ],
                "reply_mode": group.reply_mode,
            }
            for group in groups
        ],
        "skills": [],
        "routines": [],
    }
    front = {key: value for key, value in front.items() if value not in ([], "")}
    front["version"] = PACK_FORMAT_VERSION
    front["slug"] = clean_slug
    front["name"] = clean_name
    front["practice_area"] = area.slug

    rendered = yaml.safe_dump(front, allow_unicode=True, sort_keys=False, width=100)
    body = (
        f"# {clean_name}\n\n"
        "本模板由案卷导出，只包含团队结构。导入后 Bot 的工具权限会被重新校验，"
        "巡检保持暂停，对话、记忆、审批、连接器和电脑访问都不会随模板传递。\n\n"
        "## 团队成员\n\n"
        + "".join(f"- **{row.display_name}**：{row.role}\n" for row in definitions)
        + "\n正式使用前请由执业律师复核模板内容。\n"
    )
    document = f"---\n{rendered}---\n\n{body}"
    # Round-trip the export so a broken document can never be handed back.
    parse_pack(document, source="export")
    return document

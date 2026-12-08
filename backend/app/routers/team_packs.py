"""Team pack endpoints: list, preview, apply, export.

Preview never touches the database. Apply is a single explicit call so the UI
can show the user exactly what will be created before anything is imported.
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.db import session as open_session
from app.models import Case
from app.services.team_packs import (
    PACK_DIR,
    TeamPackError,
    apply_pack,
    export_pack,
    get_builtin_pack,
    list_builtin_packs,
    preview_pack,
)

router = APIRouter(tags=["team-packs"])

MAX_PACK_TEXT_CHARS = 256 * 1024


class PackDocument(BaseModel):
    content: str = Field(min_length=1, max_length=MAX_PACK_TEXT_CHARS)


class PackExportRequest(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    slug: str = Field(min_length=2, max_length=40)


@router.get("/api/team-packs")
def get_team_packs() -> dict:
    """List the packs shipped with the app."""
    return {"packs": list_builtin_packs()}


@router.get("/api/team-packs/{slug}")
def get_team_pack(slug: str) -> dict:
    pack = get_builtin_pack(slug)
    if pack is None:
        raise HTTPException(status_code=404, detail="找不到这个团队模板")
    payload = pack.to_payload()
    # The UI reviews the exact document that would be imported, so the original
    # text is returned alongside the parsed structure.
    document = ""
    path = PACK_DIR / f"{pack.slug}.md"
    if path.is_file():
        document = path.read_text(encoding="utf-8")
    payload["document"] = document
    return {"pack": payload}


@router.post("/api/team-packs/preview")
def preview_team_pack(body: PackDocument) -> dict:
    """Validate a pack document and report what an import would create."""
    try:
        return {"preview": preview_pack(body.content)}
    except TeamPackError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/cases/{case_id}/team-packs/apply")
def apply_team_pack(case_id: str, body: PackDocument) -> dict:
    """Import a pack into a case. Routines arrive paused; nothing carries credentials."""
    with open_session() as db:
        case = db.get(Case, case_id)
        if case is None or case.status == "deleting":
            raise HTTPException(status_code=404, detail="案件不存在")
        try:
            result = apply_pack(db, case_id, body.content, actor="user")
        except TeamPackError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not result.get("ok"):
        raise HTTPException(status_code=409, detail=result.get("reason") or "未能导入团队模板")
    return result


@router.post("/api/cases/{case_id}/team-packs/export")
def export_team_pack(case_id: str, body: PackExportRequest) -> dict:
    """Export a case roster as a portable pack document."""
    with open_session() as db:
        if db.get(Case, case_id) is None:
            raise HTTPException(status_code=404, detail="案件不存在")
        try:
            document = export_pack(db, case_id, name=body.name, slug=body.slug)
        except TeamPackError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"content": document}

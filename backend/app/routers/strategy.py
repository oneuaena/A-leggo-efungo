from fastapi import APIRouter, HTTPException
from sqlmodel import select

from app.db import session as open_session
from app.models import StrategyRule
from app.schemas import StrategyCreate
from app.services.strategy import StrategyError, create_candidate, rollback_rule, verify_rule

router = APIRouter(prefix="/api/strategy-rules", tags=["strategy"])


def _dump(rule: StrategyRule) -> dict:
    return {
        "id": rule.id,
        "title": rule.title,
        "body": rule.body,
        "status": rule.status,
        "source_case_id": rule.source_case_id,
        "created_at": rule.created_at,
        "reviewed_at": rule.reviewed_at,
    }


@router.get("")
def list_rules() -> dict:
    with open_session() as db:
        rows = db.exec(select(StrategyRule).order_by(StrategyRule.created_at.desc())).all()
        return {"rules": [_dump(row) for row in rows]}


@router.post("")
def post_rule(body: StrategyCreate) -> dict:
    with open_session() as db:
        rule = create_candidate(db, title=body.title, body=body.body, source_case_id=body.source_case_id)
        return _dump(rule)


@router.post("/{rule_id}/verify")
def post_verify(rule_id: str) -> dict:
    with open_session() as db:
        try:
            rule = verify_rule(db, rule_id)
        except StrategyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return _dump(rule)


@router.post("/{rule_id}/rollback")
def post_rollback(rule_id: str) -> dict:
    with open_session() as db:
        try:
            rule = rollback_rule(db, rule_id)
        except StrategyError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return _dump(rule)

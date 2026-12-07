"""Mock hearing preparation endpoints."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.db import session as open_session
from app.llm_client import LLMError, LLMNotConfiguredError
from app.schemas import MockAnswerSubmit
from app.services.mock_hearing import evaluate_answer, generate_drills, list_drills

router = APIRouter(prefix="/api/cases", tags=["hearing"])


@router.get("/{case_id}/mock-hearing")
def get_mock_hearing(case_id: str) -> dict:
    with open_session() as db:
        try:
            items = list_drills(db, case_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"items": items}


@router.post("/{case_id}/mock-hearing/generate")
async def generate_mock_hearing(case_id: str) -> dict:
    with open_session() as db:
        try:
            items = await generate_drills(db, case_id)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except LLMNotConfiguredError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except LLMError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {"items": items}


@router.post("/{case_id}/mock-hearing/{drill_id}/answer")
async def answer_mock_hearing(case_id: str, drill_id: str, body: MockAnswerSubmit) -> dict:
    with open_session() as db:
        try:
            return await evaluate_answer(db, case_id, drill_id, body.answer)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except PermissionError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except LLMNotConfiguredError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except LLMError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

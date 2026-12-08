"""Load demo dossiers across supported labor-dispute scenarios."""

from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from sqlmodel import Session

from app.clock import now_iso
from app.config import PROJECT_ROOT
from app.models import Case, Evidence
from app.services.files import ParseFailed, read_bytes

DEMO_ROOT = PROJECT_ROOT / "demo_data" / "case_0001"
INITIAL = DEMO_ROOT / "initial"
SUPPLEMENT = DEMO_ROOT / "supplement"

DEMO_SCENARIOS: dict[str, dict] = {
    "wage_arrears": {
        "key": "wage_arrears",
        "folder": "case_0001",
        "case_type": "wage_arrears",
        "region_code": "330100",
        "label": "拖欠劳动报酬（欠薪 / 劳务费定性）",
        "title": "林晓晨与杭州市青澄餐饮管理有限公司劳动报酬争议",
        "summary": "演示案件：初始材料故意缺少一个月工资记录、考勤和主管安排。",
        "description": "重点演示证据缺口拦截、补证复核、服务费转工资定性及薪资测算口径标注。",
    },
    "illegal_dismissal": {
        "key": "illegal_dismissal",
        "folder": "case_0002",
        "case_type": "illegal_dismissal",
        "region_code": "310000",
        "label": "违法解除劳动合同赔偿金（2N 争议）",
        "title": "周子墨与上海云起数字科技有限公司违法解除争议",
        "summary": "演示案件：公司以绩效未达预期当日单方辞退，未付补偿、未培训调岗且未通知工会。",
        "description": "重点演示 2N 违法解除赔偿金审查、近 12 个月工资流水补证及绩效/工会程序抗辩分析。",
    },
    "overtime_no_contract": {
        "key": "overtime_no_contract",
        "folder": "case_0003",
        "case_type": "overtime_no_contract",
        "region_code": "440300",
        "label": "加班费及未签书面合同二倍工资争议",
        "title": "陈默与深圳市星海智造科技有限公司加班费及二倍工资争议",
        "summary": "演示案件：入职十一个月未签书面劳动合同，且长期周末及工作日加班未付报酬。",
        "description": "重点演示未签书面合同二倍工资时效与上限计算、休息日/延时加班排班考勤举证。",
    },
}

_SUPPORTED_DEMO_SUFFIXES = {".md", ".txt", ".pdf", ".docx", ".xlsx", ".csv", ".tsv", ".json"}


def list_demo_scenarios() -> list[dict]:
    items: list[dict] = []
    for meta in DEMO_SCENARIOS.values():
        root = PROJECT_ROOT / "demo_data" / meta["folder"]
        initial_dir = root / "initial"
        supp_dir = root / "supplement"
        items.append(
            {
                "key": meta["key"],
                "case_type": meta["case_type"],
                "label": meta["label"],
                "title": meta["title"],
                "summary": meta["summary"],
                "description": meta["description"],
                "initial_files": [p.name for p in sorted(initial_dir.iterdir()) if p.is_file()]
                if initial_dir.exists()
                else [],
                "supplement_files": [p.name for p in sorted(supp_dir.iterdir()) if p.is_file()]
                if supp_dir.exists()
                else [],
            }
        )
    return items


def _resolve_scenario(key_or_type: str) -> dict:
    clean = (key_or_type or "wage_arrears").strip()
    if clean in DEMO_SCENARIOS:
        return DEMO_SCENARIOS[clean]
    for meta in DEMO_SCENARIOS.values():
        if meta["folder"] == clean or meta["case_type"] == clean:
            return meta
    raise ValueError(f"未知演示场景：{key_or_type}")


def _add_files(session: Session, case_id: str, folder: Path, source_kind: str) -> list[Evidence]:
    saved: list[Evidence] = []
    if not folder.exists():
        return saved
    for path in sorted(folder.iterdir()):
        suffix = path.suffix.lower()
        if not path.is_file() or suffix not in _SUPPORTED_DEMO_SUFFIXES:
            continue
        if suffix in {".md", ".txt"}:
            text = path.read_text(encoding="utf-8")
        else:
            data = path.read_bytes()
            try:
                text = read_bytes(path.name, data)
            except ParseFailed:
                text = ""
        row = Evidence(
            id=str(uuid4()),
            case_id=case_id,
            filename=path.name,
            mime="text/markdown" if suffix == ".md" else "text/plain",
            raw_text=text,
            source_kind=source_kind,
            storage_path=str(path),
            created_at=now_iso(),
        )
        session.add(row)
        saved.append(row)
    session.commit()
    return saved


def create_demo_case(session: Session, scenario: str = "wage_arrears") -> Case:
    meta = _resolve_scenario(scenario)
    initial_dir = PROJECT_ROOT / "demo_data" / meta["folder"] / "initial"
    case = Case(
        id=str(uuid4()),
        title=meta["title"],
        case_type=meta["case_type"],
        region_code=meta.get("region_code", "UNSET"),
        status="intake",
        lifecycle_stage="建立案卷",
        summary=meta["summary"],
        origin="demo",
        created_at=now_iso(),
        updated_at=now_iso(),
    )
    session.add(case)
    session.commit()
    _add_files(session, case.id, initial_dir, "initial")
    session.refresh(case)
    return case


def attach_supplement(session: Session, case_id: str) -> list[Evidence]:
    case = session.get(Case, case_id)
    folder = SUPPLEMENT
    if case is not None and case.case_type in DEMO_SCENARIOS:
        folder = PROJECT_ROOT / "demo_data" / DEMO_SCENARIOS[case.case_type]["folder"] / "supplement"
    return _add_files(session, case_id, folder, "supplement")

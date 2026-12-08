"""Read official eCFR search excerpts and public GLEIF LEI records."""

import json

import httpx

from examples.mcp_http import serve

_ECFR = "https://www.ecfr.gov/api/search/v1/results"
_GLEIF = "https://api.gleif.org/api/v1/lei-records"


def _lookup(url: str, parameters: dict) -> dict:
    try:
        with httpx.Client(timeout=12, follow_redirects=False) as client:
            with client.stream("GET", url, params=parameters, headers={"Accept": "application/json"}) as response:
                response.raise_for_status()
                data = bytearray()
                for chunk in response.iter_bytes():
                    data.extend(chunk)
                    if len(data) > 2 * 1024 * 1024:
                        raise ValueError("Public source response limit exceeded")
        payload = json.loads(data)
        if not isinstance(payload, dict):
            raise ValueError("Unexpected source response")
        return payload
    except (httpx.HTTPError, ValueError) as exc:
        raise ValueError("Public source lookup failed") from exc


def search_ecfr(arguments: dict) -> dict:
    if not arguments["query"].strip():
        raise ValueError("Search query is empty")
    hits = _lookup(_ECFR, {"query": arguments["query"], "per_page": 5}).get("results")
    if not isinstance(hits, list):
        raise ValueError("eCFR response has no result list")
    records = []
    for hit in hits[:5]:
        hierarchy = hit.get("hierarchy") or {}
        title = hierarchy.get("title")
        section = hierarchy.get("section")
        url = f"https://www.ecfr.gov/current/title-{title}/section-{section}" if title and section else "https://www.ecfr.gov/"
        records.append({"source_url": url, "hierarchy": hierarchy, "headings": hit.get("hierarchy_headings"),
                        "version_starts_on": hit.get("starts_on"), "excerpt": str(hit.get("full_text_excerpt") or "")[:1800]})
    return {"source_url": _ECFR, "jurisdiction": "US", "needs_verification": True, "records": records}


def search_lei(arguments: dict) -> dict:
    if not arguments["query"].strip():
        raise ValueError("Search query is empty")
    records = _lookup(_GLEIF, {"filter[entity.legalName]": arguments["query"], "page[size]": 5}).get("data")
    if not isinstance(records, list):
        raise ValueError("GLEIF response has no result list")
    matches = []
    for entry in records[:5]:
        attributes = entry.get("attributes", {})
        entity = attributes.get("entity", {})
        registration = attributes.get("registration", {})
        lei = entry.get("id")
        matches.append({
            "lei": lei, "name": entity.get("legalName", {}).get("name"), "jurisdiction": entity.get("jurisdiction"),
            "entity_status": entity.get("status"), "registration_status": registration.get("status"),
            "record_updated": registration.get("lastUpdateDate"), "source_url": f"{_GLEIF}/{lei}",
        })
    return {"source_url": _GLEIF, "needs_verification": True, "records": matches}


_SCHEMA = {"type": "object", "properties": {"query": {"type": "string", "minLength": 1, "maxLength": 160}},
           "required": ["query"], "additionalProperties": False}
TOOLS = [
    {"name": "search_ecfr", "description": "Search public United States eCFR text excerpts and version metadata.",
     "annotations": {"readOnlyHint": True}, "inputSchema": _SCHEMA},
    {"name": "search_lei", "description": "Search public Global LEI records by registered legal name.",
     "annotations": {"readOnlyHint": True}, "inputSchema": _SCHEMA},
]
app = serve("A-leggo Public Records", TOOLS, {"search_ecfr": search_ecfr, "search_lei": search_lei})

import { API_BASE } from "./types";

export type ArtifactDocumentKind = string;

export class ArtifactRequestError extends Error {
  constructor(message: string, readonly status: number) {
    super(message);
  }
}

export type ArtifactVersion = {
  id: string;
  case_id: string;
  document_kind: ArtifactDocumentKind;
  version: number;
  content_hash: string;
  source: string;
  source_task_id: string | null;
  parent_version: number | null;
  author: string;
  author_verified: boolean;
  created_at: string;
  content_chars: number;
  content?: string;
};

export type ArtifactDiff = {
  from_version: number;
  to_version: number;
  unified_diff: string;
  additions: number;
  deletions: number;
};

export type ArtifactHistory = {
  case_id: string;
  document_kind: ArtifactDocumentKind;
  current_version: number;
  current: ArtifactVersion & { content: string };
  history: ArtifactVersion[];
  diff: ArtifactDiff | null;
};

async function parse<T>(response: Response): Promise<T> {
  const raw = await response.text();
  let data: unknown;
  try {
    data = raw ? JSON.parse(raw) : {};
  } catch {
    data = { detail: raw || response.statusText };
  }
  if (!response.ok) {
    const detail =
      data && typeof data === "object" && "detail" in data && typeof data.detail === "string"
        ? data.detail
        : `请求失败 ${response.status}`;
    throw new ArtifactRequestError(detail, response.status);
  }
  return data as T;
}

function artifactPath(caseId: string, kind: ArtifactDocumentKind): string {
  return `${API_BASE}/api/cases/${encodeURIComponent(caseId)}/artifacts/${encodeURIComponent(kind)}/versions`;
}

export async function getArtifactHistory(
  caseId: string,
  kind: ArtifactDocumentKind,
  diffFrom?: number,
): Promise<ArtifactHistory> {
  const url = new URL(artifactPath(caseId, kind));
  if (diffFrom !== undefined) url.searchParams.set("diff_from", String(diffFrom));
  return parse<ArtifactHistory>(await fetch(url.toString()));
}

export async function getArtifactVersion(
  caseId: string,
  kind: ArtifactDocumentKind,
  version: number,
): Promise<{ case_id: string; document_kind: ArtifactDocumentKind; version: ArtifactVersion & { content: string } }> {
  return parse(
    await fetch(`${artifactPath(caseId, kind)}/${encodeURIComponent(String(version))}`),
  );
}

export async function saveArtifactVersion(
  caseId: string,
  kind: Exclude<ArtifactDocumentKind, "evidence_schedule">,
  baseVersionId: string | null,
  content: string,
): Promise<ArtifactHistory> {
  return parse<ArtifactHistory>(
    await fetch(artifactPath(caseId, kind), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ base_version_id: baseVersionId, content }),
    }),
  );
}

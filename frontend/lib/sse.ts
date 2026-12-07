import { API_BASE, type StreamEvent } from "./types";

/**
 * SSE is a push channel. A gap means the replay is incomplete:
 * discard transient progress, REST-refetch, then resubscribe from latest_id.
 */
export function subscribeCase(
  caseId: string,
  onEvent: (event: StreamEvent) => void,
  onGap: (latestId: string) => Promise<void>,
): () => void {
  let closed = false;
  let source: EventSource | null = null;

  const open = (lastId?: string) => {
    if (closed) return;
    const url = new URL(`${API_BASE}/api/cases/${caseId}/stream`);
    if (lastId) url.searchParams.set("last_event_id", lastId);
    source = new EventSource(url.toString());
    source.addEventListener("case-event", (raw) => {
      const event = JSON.parse((raw as MessageEvent).data) as StreamEvent;
      if (event.event_type === "gap") {
        const latest = String((event.payload.latest_id as number | string | undefined) ?? "");
        source?.close();
        void onGap(latest).then(() => {
          if (!closed) open(latest);
        });
        return;
      }
      if (event.event_type === "caught_up") return;
      onEvent(event);
    });
    source.addEventListener("heartbeat", () => {
      /* connection stays open; the database remains the source of truth */
    });
  };

  open();
  return () => {
    closed = true;
    source?.close();
  };
}

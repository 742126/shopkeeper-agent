import type { AgentEvent } from "../types/agent";

const API_BASE_URL = import.meta.env?.VITE_API_BASE_URL?.replace(/\/$/, "") ?? "";

export class QueryHttpError extends Error {
  status: number;
  constructor(status: number) {
    super(status === 410 ? "会话已过期。请重新输入完整问题。"
      : status === 409 ? "会话忙或没有可用的上文。请稍后重试，或重新输入完整问题。"
      : status === 422 ? "请检查问题格式，最多 500 字。" : "问数请求失败（HTTP " + status + "）");
    this.status = status;
  }
}

export class IncompleteStream extends Error {}

export async function createSession(signal?: AbortSignal): Promise<string> {
  const res = await fetch(API_BASE_URL + "/api/sessions", { method: "POST", signal });
  if (!res.ok) throw new QueryHttpError(res.status);
  const session = await res.json();
  if (typeof session?.session_id !== "string" || !session.session_id) throw new Error("会话创建失败。");
  return session.session_id;
}

export async function clearSession(sessionId: string) {
  const res = await fetch(API_BASE_URL + "/api/sessions", {
    method: "DELETE", headers: { "X-Session-Id": sessionId },
  });
  if (!res.ok && res.status !== 410) throw new QueryHttpError(res.status);
}

type QueryOptions = {
  signal?: AbortSignal;
  onEvent: (event: AgentEvent) => void;
  sessionId?: string;
  followUp?: boolean;
};

export async function streamQuery(query: string, options: QueryOptions) {
  const { signal, onEvent, sessionId, followUp = false } = options;
  if (followUp && !sessionId) throw new Error("追问需要可用的会话。");
  const response = await fetch(API_BASE_URL + "/api/query", {
    method: "POST",
    headers: {
      "Content-Type": "application/json", Accept: "text/event-stream",
      ...(sessionId ? { "X-Session-Id": sessionId } : {}),
    },
    body: JSON.stringify({ query, follow_up: followUp }),
    signal,
  });
  if (!response.ok) throw new QueryHttpError(response.status);
  if (!response.body || !response.headers.get("content-type")?.includes("text/event-stream")) {
    throw new IncompleteStream("未收到问数事件流。");
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const chunks = buffer.split(/\r?\n\r?\n/);
      buffer = chunks.pop() ?? "";
      for (const chunk of chunks) {
        signal?.throwIfAborted();
        const event = parseSseChunk(chunk);
        if (!event) continue;
        onEvent(event);
        // A fully framed terminal event is authoritative, even if the socket later drops.
        if (event.type !== "progress") return;
      }
    }
    throw new IncompleteStream("连接结束前没有收到完整结果。");
  } catch (error) {
    if (signal?.aborted || error instanceof IncompleteStream) throw error;
    throw new IncompleteStream("接收结果时连接中断。");
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

function parseSseChunk(chunk: string): AgentEvent | null {
  const payload = chunk.split(/\r?\n/).filter(line => line.startsWith("data:"))
    .map(line => line.replace(/^data: ?/, "")).join("\n").trim();
  if (!payload) return null;
  let event;
  try {
    event = JSON.parse(payload);
  } catch {
    throw new IncompleteStream("事件数据损坏。");
  }
  if (event?.type === "progress" && typeof event.step === "string" &&
      ["running", "success", "error"].includes(event.status)) return event;
  if (event?.type === "result" && Array.isArray(event.data)) return event;
  if (event?.type === "error" && typeof event.message === "string") return event;
  throw new IncompleteStream("收到无法识别的问数事件。");
}

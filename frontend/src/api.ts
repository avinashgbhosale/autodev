export type Status = "idle" | "running" | "waiting" | "stopped" | "error";

export interface Session {
  id: string;
  title: string;
  status: Status;
  repo: string | null;
  created_at: number;
  updated_at: number;
}

export interface AgentEvent {
  session_id: string;
  seq: number;
  type: "user_message" | "assistant_message" | "tool_call" | "tool_result" | "plan" | "status" | "error";
  data: Record<string, any>;
  ts: number;
}

export interface Config {
  model: string;
  llm_configured: boolean;
  github_configured: boolean;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(path, {
    ...init,
    headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
  });
  if (!resp.ok) {
    let detail = `Request failed (${resp.status})`;
    try {
      const body = await resp.json();
      if (typeof body.detail === "string") detail = body.detail;
      else if (Array.isArray(body.detail) && body.detail[0]?.msg) detail = body.detail[0].msg;
    } catch {
      /* keep the default message */
    }
    throw new Error(detail);
  }
  return resp.status === 204 ? (undefined as T) : resp.json();
}

export const api = {
  config: () => request<Config>("/api/config"),
  sessions: () => request<Session[]>("/api/sessions"),
  create: (prompt: string, repo: string) =>
    request<Session>("/api/sessions", { method: "POST", body: JSON.stringify({ prompt, repo: repo || null }) }),
  send: (id: string, text: string) =>
    request<void>(`/api/sessions/${id}/messages`, { method: "POST", body: JSON.stringify({ text }) }),
  stop: (id: string) => request<Session>(`/api/sessions/${id}/stop`, { method: "POST" }),
  remove: (id: string) => request<void>(`/api/sessions/${id}`, { method: "DELETE" }),
};

export function openStream(id: string, onEvent: (e: AgentEvent) => void): () => void {
  let closed = false;
  let last = 0;
  let ws: WebSocket | null = null;
  let timer: number | undefined;

  const connect = () => {
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    ws = new WebSocket(`${scheme}://${location.host}/api/sessions/${id}/ws?after=${last}`);
    ws.onmessage = (msg) => {
      const event = JSON.parse(msg.data);
      if (event.type === "ping" || event.seq <= last) return;
      last = event.seq;
      onEvent(event);
    };
    ws.onclose = () => {
      if (!closed) timer = window.setTimeout(connect, 1500);
    };
  };
  connect();

  return () => {
    closed = true;
    window.clearTimeout(timer);
    ws?.close();
  };
}

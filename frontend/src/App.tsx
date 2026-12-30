import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AgentEvent, Config, Session, Status, api, openStream } from "./api";

const STATUS_LABEL: Record<Status, string> = {
  idle: "Idle",
  running: "Working",
  waiting: "Waiting for you",
  stopped: "Stopped",
  error: "Error",
};

interface PlanStep {
  title: string;
  status: "pending" | "in_progress" | "completed";
}

interface ToolItem {
  kind: "tool";
  key: string;
  name: string;
  args: Record<string, any>;
  result?: Record<string, any>;
}

type Item =
  | { kind: "user" | "assistant" | "error"; key: string; text: string }
  | ToolItem;

function parseArgs(raw: string): Record<string, any> {
  try {
    const value = JSON.parse(raw || "{}");
    return value && typeof value === "object" ? value : {};
  } catch {
    return { raw };
  }
}

function buildItems(events: AgentEvent[]): Item[] {
  const items: Item[] = [];
  const tools = new Map<string, ToolItem>();
  for (const e of events) {
    const key = String(e.seq);
    if (e.type === "user_message") items.push({ kind: "user", key, text: e.data.text });
    else if (e.type === "assistant_message") items.push({ kind: "assistant", key, text: e.data.text });
    else if (e.type === "error") items.push({ kind: "error", key, text: e.data.message });
    else if (e.type === "tool_call") {
      const item: ToolItem = { kind: "tool", key, name: e.data.name, args: parseArgs(e.data.arguments) };
      tools.set(e.data.id, item);
      items.push(item);
    } else if (e.type === "tool_result") {
      const item = tools.get(e.data.id);
      if (item) item.result = e.data;
    }
  }
  return items;
}

function toolSummary(item: ToolItem): string {
  const a = item.args;
  switch (item.name) {
    case "shell":
      return a.command ?? "";
    case "read_file":
    case "write_file":
    case "edit_file":
      return a.path ?? "";
    case "browser":
      return [a.action, a.url ?? a.text ?? a.key ?? (a.element_id != null ? `#${a.element_id}` : "")]
        .filter(Boolean)
        .join(" ");
    case "git_clone":
      return a.repo ?? "";
    case "git_push":
      return `${a.repo_dir ?? ""} ${a.branch ?? ""}`.trim();
    case "create_pull_request":
      return a.title ?? "";
    case "update_plan":
      return `${(a.steps ?? []).length} steps`;
    default:
      return "";
  }
}

const TOOL_LABEL: Record<string, string> = {
  shell: "Shell",
  read_file: "Read",
  write_file: "Write",
  edit_file: "Edit",
  browser: "Browser",
  git_clone: "Clone",
  git_push: "Push",
  create_pull_request: "Pull request",
  update_plan: "Plan",
};

function Linked({ text }: { text: string }) {
  // stop at Markdown and sentence punctuation that follows a URL
  const parts = text.split(/(https?:\/\/[^\s<>"'`)\]*]*[^\s<>"'`)\]*.,;:!?])/g);
  return (
    <>
      {parts.map((part, i) =>
        /^https?:\/\//.test(part) ? (
          <a key={i} href={part} target="_blank" rel="noreferrer">
            {part}
          </a>
        ) : (
          <span key={i}>{part}</span>
        ),
      )}
    </>
  );
}

function ToolCard({ item }: { item: ToolItem }) {
  const [open, setOpen] = useState(false);
  const state = !item.result ? "running" : item.result.ok ? "ok" : "failed";
  const detail =
    item.name === "write_file"
      ? item.args.content
      : item.name === "edit_file"
        ? `- ${item.args.old_text}\n+ ${item.args.new_text}`
        : null;
  return (
    <div className={`tool tool-${state}`}>
      <button className="tool-head" onClick={() => setOpen(!open)} aria-expanded={open}>
        <span className={`dot dot-${state}`} />
        <span className="tool-name">{TOOL_LABEL[item.name] ?? item.name}</span>
        <code className="tool-summary">{toolSummary(item)}</code>
        <span className="chev">{open ? "▾" : "▸"}</span>
      </button>
      {open && (
        <div className="tool-body">
          {detail && <pre>{detail}</pre>}
          <pre>{item.result ? item.result.output || "(no output)" : "Running…"}</pre>
        </div>
      )}
    </div>
  );
}

function NewSession({ config, onCreated }: { config: Config | null; onCreated: (s: Session) => void }) {
  const [prompt, setPrompt] = useState("");
  const [repo, setRepo] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const submit = async () => {
    if (!prompt.trim() || busy) return;
    setBusy(true);
    setError("");
    try {
      onCreated(await api.create(prompt.trim(), repo.trim()));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="new">
      <h1>What should I build?</h1>
      <p className="muted">
        Describe a task. The agent plans it, then works in its own sandbox with a shell, an editor and a browser.
      </p>
      {config && !config.llm_configured && (
        <div className="notice notice-bad">No LLM API key is set. Add LLM_API_KEY to .env and restart.</div>
      )}
      <textarea
        autoFocus
        placeholder="e.g. Build a Flask todo API with tests and run them"
        value={prompt}
        onChange={(e) => setPrompt(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) submit();
        }}
      />
      <label className="field">
        <span>GitHub repository (optional)</span>
        <input placeholder="owner/name" value={repo} onChange={(e) => setRepo(e.target.value)} />
      </label>
      {config && !config.github_configured && (
        <div className="notice">
          No GitHub token is set, so the agent can clone public repositories but cannot push or open pull requests.
        </div>
      )}
      {error && <div className="notice notice-bad">{error}</div>}
      <div className="row">
        <span className="muted small">{config ? `Model: ${config.model}` : ""}</span>
        <button className="primary" disabled={!prompt.trim() || busy} onClick={submit}>
          {busy ? "Starting…" : "Start session"}
        </button>
      </div>
    </div>
  );
}

function SidePanel({ events, sessionId }: { events: AgentEvent[]; sessionId: string }) {
  const [tab, setTab] = useState<"plan" | "terminal" | "browser">("plan");
  const termRef = useRef<HTMLDivElement>(null);

  const plan: PlanStep[] = useMemo(() => {
    for (let i = events.length - 1; i >= 0; i--) if (events[i].type === "plan") return events[i].data.steps;
    return [];
  }, [events]);

  const commands = useMemo(() => {
    const calls = new Map<string, { command: string; output?: string; ok?: boolean }>();
    for (const e of events) {
      if (e.type === "tool_call" && e.data.name === "shell") {
        calls.set(e.data.id, { command: parseArgs(e.data.arguments).command ?? "" });
      } else if (e.type === "tool_result" && calls.has(e.data.id)) {
        const entry = calls.get(e.data.id)!;
        entry.output = String(e.data.output ?? "").replace(/^exit code: \d+\n?/, "");
        entry.ok = e.data.ok;
      }
    }
    return [...calls.values()];
  }, [events]);

  const shots = useMemo(
    () => events.filter((e) => e.type === "tool_result" && e.data.screenshot).map((e) => e.data),
    [events],
  );
  const [shotIndex, setShotIndex] = useState<number | null>(null);
  const shot = shots.length ? shots[Math.min(shotIndex ?? shots.length - 1, shots.length - 1)] : null;
  const shownIndex = shots.length ? Math.min(shotIndex ?? shots.length - 1, shots.length - 1) : 0;

  useEffect(() => {
    if (tab === "terminal" && termRef.current) termRef.current.scrollTop = termRef.current.scrollHeight;
  }, [commands, tab]);

  const done = plan.filter((s) => s.status === "completed").length;

  return (
    <aside className="side">
      <div className="tabs" role="tablist">
        <button role="tab" aria-selected={tab === "plan"} onClick={() => setTab("plan")}>
          Plan{plan.length ? ` ${done}/${plan.length}` : ""}
        </button>
        <button role="tab" aria-selected={tab === "terminal"} onClick={() => setTab("terminal")}>
          Terminal{commands.length ? ` ${commands.length}` : ""}
        </button>
        <button role="tab" aria-selected={tab === "browser"} onClick={() => setTab("browser")}>
          Browser{shots.length ? ` ${shots.length}` : ""}
        </button>
      </div>
      {tab === "plan" && (
        <div className="pane">
          {plan.length === 0 && <p className="muted">The agent has not written a plan yet.</p>}
          <ol className="plan">
            {plan.map((step, i) => (
              <li key={i} className={`step step-${step.status}`}>
                <span className="mark">{step.status === "completed" ? "✓" : step.status === "in_progress" ? "●" : ""}</span>
                <span>{step.title}</span>
              </li>
            ))}
          </ol>
        </div>
      )}
      {tab === "terminal" && (
        <div className="pane terminal" ref={termRef}>
          {commands.length === 0 && <p className="muted">No commands have run yet.</p>}
          {commands.map((c, i) => (
            <div key={i} className="cmd">
              <div className="prompt">
                <span>$</span> {c.command}
              </div>
              {c.output === undefined ? (
                <div className="muted">running…</div>
              ) : (
                c.output && <pre className={c.ok ? "" : "bad"}>{c.output}</pre>
              )}
            </div>
          ))}
        </div>
      )}
      {tab === "browser" && (
        <div className="pane">
          {!shot && <p className="muted">The agent has not opened the browser yet.</p>}
          {shot && (
            <>
              <div className="urlbar" title={shot.url}>
                {shot.url}
              </div>
              <img
                className="shot"
                alt={shot.title || "Browser screenshot"}
                src={`/api/sessions/${sessionId}/screenshots/${shot.screenshot}`}
              />
              {shots.length > 1 && (
                <div className="row shot-nav">
                  <button disabled={shownIndex === 0} onClick={() => setShotIndex(shownIndex - 1)}>
                    Previous
                  </button>
                  <span className="muted small">
                    {shownIndex + 1} of {shots.length}
                  </span>
                  <button
                    disabled={shownIndex >= shots.length - 1}
                    onClick={() => setShotIndex(shownIndex + 1 >= shots.length - 1 ? null : shownIndex + 1)}
                  >
                    Next
                  </button>
                </div>
              )}
            </>
          )}
        </div>
      )}
    </aside>
  );
}

function SessionView({
  session,
  onChanged,
  onDeleted,
}: {
  session: Session;
  onChanged: () => void;
  onDeleted: () => void;
}) {
  const [events, setEvents] = useState<AgentEvent[]>([]);
  const [text, setText] = useState("");
  const [error, setError] = useState("");
  const bottom = useRef<HTMLDivElement>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const stick = useRef(true);

  useEffect(() => {
    setEvents([]);
    stick.current = true;
    return openStream(session.id, (e) => {
      setEvents((prev) => [...prev, e]);
      if (e.type === "status") onChanged();
    });
  }, [session.id, onChanged]);

  const items = useMemo(() => buildItems(events), [events]);
  const status: Status = useMemo(() => {
    for (let i = events.length - 1; i >= 0; i--) if (events[i].type === "status") return events[i].data.status;
    return session.status;
  }, [events, session.status]);

  useEffect(() => {
    if (stick.current) bottom.current?.scrollIntoView({ block: "end" });
  }, [items]);

  const send = async () => {
    const value = text.trim();
    if (!value) return;
    setText("");
    setError("");
    stick.current = true;
    try {
      await api.send(session.id, value);
    } catch (e) {
      setError((e as Error).message);
      setText(value);
    }
  };

  const remove = async () => {
    if (!window.confirm("Delete this session and its sandbox? This cannot be undone.")) return;
    try {
      await api.remove(session.id);
      onDeleted();
    } catch (e) {
      setError((e as Error).message);
    }
  };

  return (
    <div className="session">
      <div className="chat">
        <header className="chat-head">
          <div className="title">
            <h2 title={session.title}>{session.title}</h2>
            <span className="muted small">
              <span className={`dot dot-${status}`} /> {STATUS_LABEL[status]}
              {session.repo ? ` · ${session.repo}` : ""}
            </span>
          </div>
          {status === "running" && (
            <button onClick={() => api.stop(session.id).catch((e) => setError(e.message))}>Stop</button>
          )}
          <button className="danger" onClick={remove}>
            Delete
          </button>
        </header>
        <div
          className="timeline"
          ref={scroller}
          onScroll={() => {
            const el = scroller.current!;
            stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
          }}
        >
          {items.map((item) =>
            item.kind === "tool" ? (
              <ToolCard key={item.key} item={item} />
            ) : (
              <div key={item.key} className={`msg msg-${item.kind}`}>
                <Linked text={item.text} />
              </div>
            ),
          )}
          {status === "running" && <div className="thinking">Working…</div>}
          <div ref={bottom} />
        </div>
        {error && <div className="notice notice-bad">{error}</div>}
        <div className="composer">
          <textarea
            placeholder={status === "running" ? "Send a message while the agent works" : "Reply to the agent"}
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                send();
              }
            }}
          />
          <button className="primary" disabled={!text.trim()} onClick={send}>
            Send
          </button>
        </div>
      </div>
      <SidePanel events={events} sessionId={session.id} />
    </div>
  );
}

export default function App() {
  const [sessions, setSessions] = useState<Session[]>([]);
  const [config, setConfig] = useState<Config | null>(null);
  const [selected, setSelected] = useState<string | null>(() => location.hash.slice(1) || null);
  const [offline, setOffline] = useState(false);

  const refresh = useCallback(() => {
    api
      .sessions()
      .then((list) => {
        setSessions(list);
        setOffline(false);
      })
      .catch(() => setOffline(true));
  }, []);

  useEffect(() => {
    api.config().then(setConfig).catch(() => setOffline(true));
    refresh();
    const timer = window.setInterval(refresh, 4000);
    return () => window.clearInterval(timer);
  }, [refresh]);

  useEffect(() => {
    history.replaceState(null, "", selected ? `#${selected}` : location.pathname);
  }, [selected]);

  const current = sessions.find((s) => s.id === selected) ?? null;

  return (
    <div className="app">
      <nav className="sidebar">
        <div className="brand">Autodev</div>
        <button className="primary wide" onClick={() => setSelected(null)}>
          New session
        </button>
        <div className="list">
          {sessions.length === 0 && <p className="muted small">No sessions yet.</p>}
          {sessions.map((s) => (
            <button
              key={s.id}
              className={`item ${s.id === selected ? "active" : ""}`}
              onClick={() => setSelected(s.id)}
              title={s.title}
            >
              <span className={`dot dot-${s.status}`} />
              <span className="item-title">{s.title}</span>
            </button>
          ))}
        </div>
        {offline && <div className="notice notice-bad">Cannot reach the server.</div>}
      </nav>
      <main>
        {current ? (
          <SessionView
            key={current.id}
            session={current}
            onChanged={refresh}
            onDeleted={() => {
              setSelected(null);
              refresh();
            }}
          />
        ) : (
          <NewSession
            config={config}
            onCreated={(s) => {
              setSessions((prev) => [s, ...prev]);
              setSelected(s.id);
            }}
          />
        )}
      </main>
    </div>
  );
}

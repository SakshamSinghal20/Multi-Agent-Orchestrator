import { KeyboardEvent, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { Account, AgentInfo, ApiError, ChatDetail, ChatSummary, FileEntry, Message, Source, Step, api, json, sendMessage } from "./api";
import FilesPanel from "./FilesPanel";
import Markdown, { citedNumbers } from "./Markdown";
import Sidebar from "./Sidebar";
import { AgentMark } from "./marks";

type Live = {
  agent: string | null; text: string; question: string; status?: string; sources?: Source[]; activity?: Step[];
};

const SUGGESTIONS = [
  "Explain how HTTPS keeps a connection private",
  "Draft a short email asking to move a meeting to Friday",
  "Compare SQL and NoSQL databases for a small web app",
];

export default function Workspace({ me, onSignedOut }: { me: Account; onSignedOut: () => void }) {
  const [chats, setChats] = useState<ChatSummary[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [agents, setAgents] = useState<AgentInfo[]>([]);
  const [agent, setAgent] = useState("auto");
  const [draft, setDraft] = useState("");
  const [live, setLive] = useState<Live | null>(null);
  const [notice, setNotice] = useState("");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [files, setFiles] = useState<FileEntry[]>([]);
  const [filesOpen, setFilesOpen] = useState(false);
  const active = useRef<string | null>(null);
  const abort = useRef<AbortController | null>(null);
  const liveText = useRef("");
  const liveSources = useRef<Source[] | null>(null);
  const liveActivity = useRef<Step[]>([]);

  const fail = useCallback((e: unknown) => {
    if (e instanceof ApiError && e.status === 401) onSignedOut();
    else setNotice(e instanceof Error ? e.message : "Something went wrong. Try again.");
  }, [onSignedOut]);

  const refreshChats = useCallback(() => api<ChatSummary[]>("/chats").then(setChats).catch(fail), [fail]);
  const refreshFiles = useCallback((id: string) => {
    api<FileEntry[]>(`/chats/${id}/files`).then((list) => active.current === id && setFiles(list)).catch(fail);
  }, [fail]);

  useEffect(() => {
    refreshChats();
    api<AgentInfo[]>("/agents").then(setAgents).catch(fail);
  }, [refreshChats, fail]);

  useEffect(() => {
    if (!sidebarOpen) return;
    const close = (e: globalThis.KeyboardEvent) => e.key === "Escape" && setSidebarOpen(false);
    addEventListener("keydown", close);
    return () => removeEventListener("keydown", close);
  }, [sidebarOpen]);

  async function openChat(id: string | null) {
    abort.current?.abort();
    active.current = id;
    setActiveId(id);
    setMessages([]);
    setNotice("");
    setSidebarOpen(false);
    setFiles([]);
    setFilesOpen(false);
    if (!id) return;
    refreshFiles(id);
    try {
      const chat = await api<ChatDetail>(`/chats/${id}`);
      if (active.current === id) setMessages(chat.messages);
    } catch (e) {
      fail(e);
    }
  }

  async function send(text: string) {
    text = text.trim();
    if (!text || live) return;
    setNotice("");
    setDraft("");
    const controller = new AbortController();
    abort.current = controller;
    liveText.current = "";
    liveSources.current = null;
    liveActivity.current = [];
    setLive({ agent: null, text: "", question: text });
    let started = false;
    try {
      let id = active.current;
      if (!id) {
        const chat = await api<ChatSummary>("/chats", json("POST"));
        id = active.current = chat.id;
        setActiveId(chat.id);
        setChats((list) => [chat, ...list]);
      }
      const chatId = id;
      await sendMessage(id, text, agent, (event) => {
        if (event.event === "start") {
          started = true;
          setMessages((list) => [...list, event.data.user_message]);
          setLive((l) => l && { ...l, agent: event.data.agent, question: "" });
        } else if (event.event === "status") {
          setLive((l) => l && { ...l, status: event.data.text });
        } else if (event.event === "sources") {
          liveSources.current = event.data.sources;
          setLive((l) => l && { ...l, sources: event.data.sources });
        } else if (event.event === "activity") {
          liveActivity.current = [...liveActivity.current, event.data];
          setLive((l) => l && { ...l, activity: liveActivity.current });
          if (["write_file", "edit_file", "delete_file", "run_command"].includes(event.data.tool)) refreshFiles(chatId);
        } else if (event.event === "token") {
          liveText.current += event.data.text;
          setLive((l) => l && { ...l, text: liveText.current });
        } else {
          const { message, error } = event.data;
          setMessages((list) => [...list, message]);
          if (error) setErrors((all) => ({ ...all, [message.id]: error }));
        }
      }, controller.signal);
    } catch (e) {
      if (controller.signal.aborted) {
        // Stopped: the server saves what arrived; show the same until the chat is next loaded.
        if (started && active.current) {
          setMessages((list) => [...list, { id: `stopped-${Date.now()}`, role: "assistant", content: liveText.current,
            agent: null, model: null, status: liveText.current ? "partial" : "failed", sources: liveSources.current,
            activity: liveActivity.current, created_at: "" }]);
        }
      } else {
        if (!started) setDraft(text);  // nothing was saved, so the question goes back into the box
        fail(e);
      }
    } finally {
      setLive(null);
      abort.current = null;
      refreshChats();
      if (active.current) refreshFiles(active.current);
    }
  }

  const title = chats.find((c) => c.id === activeId)?.title ?? "New chat";
  return (
    <div className={`workspace${sidebarOpen ? " sidebar-open" : ""}${filesOpen && activeId ? " files-open" : ""}`}>
      <Sidebar
        me={me}
        chats={chats}
        activeId={activeId}
        onOpen={openChat}
        onChanged={refreshChats}
        onDeleted={(id) => { if (id === activeId) openChat(null); refreshChats(); }}
        onError={fail}
        onSignedOut={onSignedOut}
      />
      <button className="scrim" aria-label="Close the chat list" onClick={() => setSidebarOpen(false)} tabIndex={-1} />
      <main className="chat">
        <header className="chat-head">
          <button className="icon-button menu-button" aria-label="Show chats" onClick={() => setSidebarOpen(true)}>
            <svg width="20" height="20" viewBox="0 0 20 20" aria-hidden="true"><path d="M3 5h14M3 10h14M3 15h14" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" /></svg>
          </button>
          <h1>{title}</h1>
          {files.length > 0 && (
            <button className="files-button" aria-expanded={filesOpen} onClick={() => setFilesOpen((open) => !open)}>
              <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true"><path d="M2 3.5h4l1.5 1.5H14v8H2z" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinejoin="round" /></svg>
              Files <span className="count">{files.length}</span>
            </button>
          )}
        </header>
        <Transcript messages={messages} live={live} errors={errors} onPick={send} />
        <div className="composer-wrap">
          {notice && <p className="notice" role="alert">{notice}</p>}
          <Composer
            agents={agents}
            agent={agent}
            onAgent={setAgent}
            draft={draft}
            onDraft={setDraft}
            busy={!!live}
            onSend={() => send(draft)}
            onStop={() => abort.current?.abort()}
          />
        </div>
      </main>
      {filesOpen && activeId && files.length > 0 && (
        <FilesPanel chatId={activeId} title={title} files={files} onClose={() => setFilesOpen(false)} onError={fail} />
      )}
    </div>
  );
}

function Transcript({ messages, live, errors, onPick }: {
  messages: Message[]; live: Live | null; errors: Record<string, string>; onPick: (text: string) => void;
}) {
  const scroller = useRef<HTMLDivElement>(null);
  const stick = useRef(true);

  useLayoutEffect(() => {
    const el = scroller.current;
    if (el && stick.current) el.scrollTop = el.scrollHeight;
  }, [messages, live?.text, live?.question]);

  if (!messages.length && !live) {
    return (
      <div className="transcript empty">
        <div className="column">
          <h2>What should we work on?</h2>
          <p>Ask a question, or start from one of these.</p>
          <div className="suggestions">
            {SUGGESTIONS.map((s) => <button key={s} onClick={() => onPick(s)}>{s}</button>)}
          </div>
        </div>
      </div>
    );
  }
  return (
    <div className="transcript" ref={scroller} aria-live="polite" aria-busy={!!live}
         onScroll={(e) => { const el = e.currentTarget; stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80; }}>
      <div className="column">
        {messages.map((m) => m.role === "user"
          ? <UserTurn key={m.id} text={m.content} />
          : <AssistantTurn key={m.id} message={m} error={errors[m.id]} />)}
        {live?.question && <UserTurn text={live.question} />}
        {live && <AssistantTurn live={live} />}
      </div>
    </div>
  );
}

function UserTurn({ text }: { text: string }) {
  return <div className="turn user"><p>{text}</p></div>;
}

function AssistantTurn({ message, live, error }: { message?: Message; live?: Live; error?: string }) {
  const agent = message?.agent ?? live?.agent ?? null;
  const text = message?.content ?? live?.text ?? "";
  const model = message?.model?.split(":").slice(1).join(":");
  const sources = message?.sources ?? live?.sources ?? [];
  const activity = message?.activity ?? live?.activity ?? [];
  return (
    <article className="turn assistant">
      <div className="byline">
        {agent ? <AgentMark agent={agent} /> : <span className="agent-mark pending" aria-hidden="true" />}
        <span className="agent-name">{agent ? agent[0].toUpperCase() + agent.slice(1) : "Choosing an agent"}</span>
        {model && <span className="model" title={message?.model ?? ""}>{model}</span>}
      </div>
      {activity.length > 0 && <Activity steps={activity} />}
      {text
        ? <Markdown text={text} sources={sources} />
        : live && <p className="thinking"><span /><span /><span /> {live.status ?? "Thinking"}</p>}
      {sources.length > 0 && <Sources sources={sources} text={text} live={!!live} />}
      {message?.status === "partial" && <p className="turn-note">{error ?? "Stopped before the reply finished."}</p>}
      {message?.status === "failed" && <p className="turn-note failed">{error ?? "This reply failed. Send the message again."}</p>}
    </article>
  );
}

function Composer({ agents, agent, onAgent, draft, onDraft, busy, onSend, onStop }: {
  agents: AgentInfo[]; agent: string; onAgent: (id: string) => void; draft: string; onDraft: (text: string) => void;
  busy: boolean; onSend: () => void; onStop: () => void;
}) {
  const box = useRef<HTMLTextAreaElement>(null);
  useLayoutEffect(() => {
    const el = box.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 240)}px`;
  }, [draft]);

  function keys(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      if (!busy) onSend();
    }
  }

  const choices = [{ id: "auto", label: "Auto", description: "Let the router pick the agent for each message." }, ...agents];
  return (
    <form className="composer" onSubmit={(e) => { e.preventDefault(); onSend(); }}>
      <div className="agent-picker" role="radiogroup" aria-label="Agent">
        {choices.map((a) => (
          <button key={a.id} type="button" role="radio" aria-checked={agent === a.id} title={a.description}
                  onClick={() => onAgent(a.id)}>
            {a.id !== "auto" && <AgentMark agent={a.id} />}
            {a.label}
          </button>
        ))}
      </div>
      <div className="input-row">
        <textarea ref={box} rows={1} value={draft} onChange={(e) => onDraft(e.target.value)} onKeyDown={keys}
                  placeholder="Message the team" aria-label="Message" maxLength={8000} autoFocus />
        {busy
          ? <button type="button" className="send stop" onClick={onStop}>Stop</button>
          : <button className="send" disabled={!draft.trim()}>Send</button>}
      </div>
      <p className="composer-hint">Enter sends. Shift+Enter adds a line.</p>
    </form>
  );
}

/** The sources the reply cites, keeping their numbers. A finished reply that cites none lists them all, so what
 * was searched stays visible. */
function Sources({ sources, text, live }: { sources: Source[]; text: string; live: boolean }) {
  const cited = citedNumbers(text);
  const shown = sources.map((s, i) => ({ ...s, n: i + 1 }))
    .filter((s) => /^https?:\/\//i.test(s.url) && (cited.has(s.n) || (!cited.size && !live)));
  if (!shown.length) return null;
  return (
    <ol className="sources" aria-label="Sources">
      {shown.map((s) => (
        <li key={s.url}>
          <a href={s.url} target="_blank" rel="noopener noreferrer" title={s.title}>
            <span className="source-n">{s.n}</span>
            <span className="source-title">{s.title}</span>
            <span className="source-host">{host(s.url)}</span>
          </a>
        </li>
      ))}
    </ol>
  );
}

function host(url: string) {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return url;
  }
}

const VERBS: Record<string, string> = {
  list_files: "Listed files", read_file: "Read", write_file: "Wrote", edit_file: "Edited", delete_file: "Deleted",
  run_command: "Ran",
};

/** The Code agent's tool calls, one line each; a command's output opens below it. */
function Activity({ steps }: { steps: Step[] }) {
  return (
    <ol className="activity" aria-label="Steps">
      {steps.map((step, i) => {
        const line = (
          <>
            <span className={`step-mark${step.ok ? "" : " failed"}`} aria-label={step.ok ? "Succeeded" : "Failed"}>
              {step.ok ? "✓" : "✕"}
            </span>
            <span className="step-verb">{VERBS[step.tool] ?? step.tool}</span>
            {step.target && <code className="step-target">{step.target}</code>}
            {step.exit !== undefined && step.exit !== 0 && <span className="step-exit">exit {step.exit}</span>}
          </>
        );
        return (
          <li key={i}>
            {step.tool === "run_command" && step.detail.trim()
              ? <details><summary>{line}</summary><pre className="step-output">{step.detail}</pre></details>
              : <div className="step-line">{line}{!step.ok && step.detail && <span className="step-error">{step.detail}</span>}</div>}
          </li>
        );
      })}
    </ol>
  );
}

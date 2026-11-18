// The conversation: its messages, the reply streaming in, and what each reply carries (sources, the Code agent's steps).
import { useLayoutEffect, useRef } from "react";
import { Message, Source, Step } from "./api";
import Markdown, { citedNumbers } from "./Markdown";
import { AgentMark } from "./marks";
import RunCard from "./RunCard";

/** The reply while it streams in, before it's saved. */
export type Live = {
  agent: string | null; text: string; question: string; status?: string; sources?: Source[]; activity?: Step[];
};

const SUGGESTIONS = [
  "Explain how HTTPS keeps a connection private",
  "Draft a short email asking to move a meeting to Friday",
  "Compare SQL and NoSQL databases for a small web app",
];

export default function Transcript({ messages, live, errors, onPick, onRunFinished }: {
  messages: Message[]; live: Live | null; errors: Record<string, string>; onPick: (text: string) => void;
  onRunFinished: () => void;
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
          : <AssistantTurn key={m.id} message={m} error={errors[m.id]} onRunFinished={onRunFinished} />)}
        {live?.question && <UserTurn text={live.question} />}
        {live && <AssistantTurn live={live} />}
      </div>
    </div>
  );
}

function UserTurn({ text }: { text: string }) {
  return <div className="turn user"><p>{text}</p></div>;
}

function AssistantTurn({ message, live, error, onRunFinished }: {
  message?: Message; live?: Live; error?: string; onRunFinished?: () => void;
}) {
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
      {message?.run_id && (
        <RunCard runId={message.run_id} waiting={message.status === "running"} onFinished={onRunFinished ?? (() => {})} />
      )}
      {activity.length > 0 && <Activity steps={activity} />}
      {text
        ? <Markdown text={text} sources={sources} />
        : live && <p className="thinking"><span /><span /><span /> {live.status ?? "Thinking"}</p>}
      {sources.length > 0 && <Sources sources={sources} text={text} live={!!live} />}
      {message?.status === "partial" && !message.run_id && <p className="turn-note">{error ?? "Stopped before the reply finished."}</p>}
      {message?.status === "failed" && !message.run_id && <p className="turn-note failed">{error ?? "This reply failed. Send the message again."}</p>}
    </article>
  );
}

/** The sources the reply cites, keeping their numbers. A finished reply that cites none lists them all, so what
 * was searched stays visible. */
function Sources({ sources, text, live }: { sources: Source[]; text: string; live: boolean }) {
  const cited = citedNumbers(text);
  const shown = sources.map((s, i) => ({ ...s, n: i + 1 }))
    // A web page, or one of this app's document links; anything else (javascript:, data:) is never a link.
    .filter((s) => /^(https?:\/\/|\/api\/v1\/)/i.test(s.url) && (cited.has(s.n) || (!cited.size && !live)));
  if (!shown.length) return null;
  return (
    <ol className="sources" aria-label="Sources">
      {shown.map((s) => (
        <li key={`${s.n}-${s.url}`}>
          <a href={s.url} target="_blank" rel="noopener noreferrer" title={s.title}>
            <span className="source-n">{s.n}</span>
            <span className="source-title">{s.title}</span>
            <span className="source-host">{s.detail ?? host(s.url)}</span>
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

// The conversation: its messages, the reply streaming in, and what each reply carries (sources, the Code agent's steps).
import { useLayoutEffect, useRef } from "react";
import { Message, Source, Step, replyPdfUrl } from "../../lib/api";
import Markdown, { citedNumbers } from "../../components/Markdown";
import { AgentMark, agentName } from "../../components/marks";
import RunCard from "../research/RunCard";
import ReplyEditor from "../documents/ReplyEditor";

/** The reply while it streams in, before it's saved. */
export type Live = {
  agent: string | null; text: string; question: string; status?: string; sources?: Source[]; activity?: Step[];
};

/** What a new chat offers to start from, for the agent picked under the message box (Auto shows a mix). */
const STARTERS: Record<string, { line: string; examples: string[] }> = {
  auto: {
    line: "Ask anything, and the right agent picks it up. Or start from one of these.",
    examples: [
      "Explain how HTTPS keeps a connection private",
      "What's new in the latest stable Python release?",
      "Write a Python script that renames photos by the date they were taken",
    ],
  },
  chat: {
    line: "Chat answers from what it knows: explanations, writing, advice and ideas.",
    examples: [
      "Explain how HTTPS keeps a connection private",
      "Draft a short email asking to move a meeting to Friday",
      "Give me five names for a coffee shop near a university",
    ],
  },
  search: {
    line: "Search answers from the web, with a numbered source for every fact.",
    examples: [
      "What's the current RBI repo rate?",
      "Who won the most recent Formula 1 drivers' championship?",
      "What's new in the latest stable Python release?",
    ],
  },
  code: {
    line: "Code writes and runs programs in a sandbox, fixes what fails, and keeps the files.",
    examples: [
      "Write a Python script that finds duplicate files in a folder, and test it",
      "Build a small to-do list web page I can preview",
      "Write a Go program that counts how often each word appears in a text",
    ],
  },
  docs: {
    line: "Docs answers from the PDFs you attach with the paperclip, citing the page.",
    examples: [
      "Summarise the attached PDF in five bullet points",
      "What are the key dates and deadlines in this document?",
      "List every figure the document mentions, with its page",
    ],
  },
  analyst: {
    line: "Data answers questions about CSV and Excel files you attach with the paperclip, with exact calculations.",
    examples: [
      "Average salary by department in employees.csv",
      "Total sales per region",
      "How many orders came from each city?",
    ],
  },
  deep: {
    line: "Deep plans a bigger goal across the agents, runs it once you approve the plan, and writes up the answer.",
    examples: [
      "Compare Notion and Obsidian for a student and recommend one",
      "Research the pros and cons of remote work for software teams and give me a PDF report",
      "Find me the best wireless earbuds under ₹5000 for running",
    ],
  },
};

export default function Transcript({ chatId, agent, messages, live, errors, onPick, onRunFinished }: {
  chatId: string | null; agent: string; messages: Message[]; live: Live | null; errors: Record<string, string>;
  onPick: (text: string) => void; onRunFinished: () => void;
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
          <p>{(STARTERS[agent] ?? STARTERS.auto).line}</p>
          <div className="suggestions" key={agent}>
            {(STARTERS[agent] ?? STARTERS.auto).examples.map((s) => <button key={s} onClick={() => onPick(s)}>{s}</button>)}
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
          : <AssistantTurn key={m.id} chatId={chatId} message={m} error={errors[m.id]} onRunFinished={onRunFinished} />)}
        {live?.question && <UserTurn text={live.question} />}
        {live && <AssistantTurn live={live} />}
      </div>
    </div>
  );
}

function UserTurn({ text }: { text: string }) {
  return <div className="turn user"><p>{text}</p></div>;
}

function AssistantTurn({ chatId, message, live, error, onRunFinished }: {
  chatId?: string | null; message?: Message; live?: Live; error?: string; onRunFinished?: () => void;
}) {
  const agent = message?.agent ?? live?.agent ?? null;
  const text = message?.content ?? live?.text ?? "";
  const model = message?.model?.split(":").slice(1).join(":");
  const sources = message?.sources ?? live?.sources ?? [];
  const activity = message?.activity ?? live?.activity ?? [];
  return (
    <article className="turn assistant">
      <div className="byline">
        <AgentMark agent={agent} busy={!!live} />
        <span className="agent-name">{agent ? agentName(agent) : "Choosing an agent"}</span>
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
      {chatId && message?.report && <ReportCard chatId={chatId} messageId={message.id} report={message.report} />}
      {chatId && message && printable(message) && <ReplyEditor chatId={chatId} messageId={message.id} />}
      {chatId && message && printable(message) && !message.report && (
        <div className="turn-actions">
          <a href={replyPdfUrl(chatId, message.id, true)} download>
            <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><path d="M8 2v8m0 0L5 7m3 3 3-3M3 12.5h10" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" /></svg>
            Save as PDF
          </a>
        </div>
      )}
      {message?.status === "partial" && !message.run_id && <p className="turn-note">{error ?? message.error ?? "Stopped before the reply finished."}</p>}
      {message?.status === "failed" && !message.run_id && <p className="turn-note failed">{error ?? message.error ?? "This reply failed. Send the message again."}</p>}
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

/** A finished reply with something to print (not one still running, and not the stand-in for a stopped reply). */
function printable(message: Message) {
  return (message.status === "complete" || message.status === "partial") && message.content.trim() !== ""
    && !message.id.startsWith("stopped-");
}

/** The PDF report a Deep mode answer came with. */
function ReportCard({ chatId, messageId, report }: {
  chatId: string; messageId: string; report: { title: string; pages: number };
}) {
  return (
    <div className="report-card">
      <svg width="28" height="34" viewBox="0 0 28 34" aria-hidden="true">
        <path d="M2 1h16l8 8v24H2z" fill="var(--surface)" stroke="var(--line)" strokeWidth="1.5" strokeLinejoin="round" />
        <path d="M18 1v8h8" fill="none" stroke="var(--line)" strokeWidth="1.5" strokeLinejoin="round" />
        <rect x="5" y="20" width="18" height="8" rx="2" fill="var(--accent)" />
        <text x="14" y="26.4" textAnchor="middle" fontSize="6" fontWeight="700" fill="var(--accent-ink)" fontFamily="sans-serif">PDF</text>
      </svg>
      <div className="report-text">
        <span className="report-title">{report.title}</span>
        <span className="report-meta">PDF report, {report.pages} {report.pages === 1 ? "page" : "pages"}</span>
      </div>
      <a className="report-action" href={replyPdfUrl(chatId, messageId)} target="_blank" rel="noopener noreferrer">Open</a>
      <a className="report-action primary" href={replyPdfUrl(chatId, messageId, true)} download>Download</a>
    </div>
  );
}

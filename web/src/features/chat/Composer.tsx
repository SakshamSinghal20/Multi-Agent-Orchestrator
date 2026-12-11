// The message box and the agent picker under the conversation.
import { KeyboardEvent, useLayoutEffect, useRef } from "react";
import { AgentInfo } from "../../lib/api";
import { AgentMark } from "../../components/marks";

export default function Composer({ agents, agent, showAgentPicker, onAgent, draft, onDraft, busy, onSend, onStop, onAttach }: {
  agents: AgentInfo[]; agent: string; onAgent: (id: string) => void; draft: string; onDraft: (text: string) => void;
  showAgentPicker: boolean;
  busy: boolean; onSend: () => void; onStop: () => void; onAttach: (file: File) => void;
}) {
  const box = useRef<HTMLTextAreaElement>(null);
  const picker = useRef<HTMLInputElement>(null);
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
    <form className={`composer${busy ? " working" : ""}`} onSubmit={(e) => { e.preventDefault(); onSend(); }}>
      {/* A beam of light travels the border while a reply is being written (styles.css, "the working beam"). */}
      <span className="beam" aria-hidden="true"><span className="beam-ring" /></span>
      {showAgentPicker && <div className="agent-picker" role="radiogroup" aria-label="Agent">
        {choices.map((a) => (
          <button key={a.id} type="button" role="radio" aria-checked={agent === a.id} title={a.description}
                  onClick={() => onAgent(a.id)}>
            {a.id !== "auto" && <AgentMark agent={a.id} />}
            {a.label}
          </button>
        ))}
      </div>}
      <div className="input-row">
        <button type="button" className="icon-button attach" aria-label="Attach a PDF or spreadsheet" title="Attach a PDF (for Docs) or a CSV or Excel file (for Data)"
                onClick={() => picker.current?.click()}>
          <svg width="18" height="18" viewBox="0 0 20 20" aria-hidden="true"><path d="M13.5 6.5l-6 6a2 2 0 002.8 2.8l6.4-6.3a3.5 3.5 0 00-5-5L5.3 10.4a5 5 0 007.1 7.1l5.1-5" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" /></svg>
        </button>
        <input ref={picker} type="file" accept="application/pdf,.pdf,.csv,.xlsx" hidden
               onChange={(e) => { const file = e.target.files?.[0]; e.target.value = ""; if (file) onAttach(file); }} />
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

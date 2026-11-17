// The message box and the agent picker under the conversation.
import { KeyboardEvent, useLayoutEffect, useRef } from "react";
import { AgentInfo } from "./api";
import { AgentMark } from "./marks";

export default function Composer({ agents, agent, onAgent, draft, onDraft, busy, onSend, onStop }: {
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

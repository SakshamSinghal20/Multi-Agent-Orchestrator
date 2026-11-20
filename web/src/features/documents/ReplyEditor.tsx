import { useState } from "react";
import { api, ApiError, json, Source } from "../../lib/api";
import "./editing.css";
import Markdown from "../../components/Markdown";

type Proposal = { section: number; instruction: string; before: string; after: string; sources?: Source[] };
type Revision = Proposal & { decision: "accept" | "reject"; date: string };
type Draft = { version: number; sections: string[]; sources: Source[]; proposal: Proposal | null; history: Revision[] };

function Changes({ proposal }: { proposal: Proposal }) {
  return <div className="revision-comparison">
    <div><h5>Current text</h5><pre>{proposal.before}</pre></div>
    <div><h5>Proposed text</h5><pre>{proposal.after}</pre></div>
    {proposal.sources?.length ? <ol aria-label="Revision sources">{proposal.sources.map((s, i) =>
      <li key={i}>{/^(https?:\/\/|\/api\/v1\/)/i.test(s.url)
        ? <a href={s.url} target="_blank" rel="noreferrer">{s.title} {s.detail}</a> : s.title}</li>)}</ol> : null}
  </div>;
}

export default function ReplyEditor({ chatId, messageId }: { chatId: string; messageId: string }) {
  const path = `/chats/${chatId}/messages/${messageId}/draft`;
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [section, setSection] = useState(0);
  const [manual, setManual] = useState(false);
  const [input, setInput] = useState("");
  const [selection, setSelection] = useState<[number, number] | null>(null);
  const [attachedOnly, setAttachedOnly] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function update(endpoint = "", body?: object) {
    setBusy(true);
    setError("");
    try {
      const next = await api<Draft>(path + endpoint, body ? json("POST", body) : undefined);
      setDraft(next);
      setSection(next.proposal?.section ?? section);
      setInput("");
      setManual(false);
      setSelection(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Couldn't load the document.");
      if (e instanceof ApiError && e.status === 409) setDraft(await api<Draft>(path).catch(() => null));
    } finally {
      setBusy(false);
    }
  }
  if (!open) return <button className="open-editor" onClick={() => { setOpen(true); void update(); }}>
    Edit as document
  </button>;
  const proposal = draft?.proposal;
  return <section className="reply-editor" aria-label="Document workspace" aria-busy={busy}>
    <header><h3>Document workspace</h3>
      <button disabled={busy} onClick={() => setOpen(false)}>Close</button></header>
    {busy && <p role="status">{draft ? "Updating document…" : "Opening document…"}</p>}
    {error && <p role="alert">{error} <button disabled={busy} onClick={() => void update()}>Reload</button></p>}
    {draft && <>
      <details><summary>Preview document</summary><Markdown text={draft.sections.join("")} sources={draft.sources} /></details>
      <label>Section<select disabled={busy || !!proposal} value={proposal?.section ?? section} onChange={(e) => {
        setSection(Number(e.target.value)); setInput(""); setManual(false); setSelection(null);
      }}>{draft.sections.map((s, i) => <option key={i} value={i}>
        {i + 1}. {s.trim().split("\n")[0].replace(/^#+\s*/, "").slice(0, 72)}
      </option>)}</select></label>
      {proposal ? <>
        <p>{proposal.instruction}</p><Changes proposal={proposal} />
        <div className="run-actions">{(["accept", "reject"] as const).map((decision) =>
          <button key={decision} className={decision === "accept" ? "primary" : ""} disabled={busy}
            onClick={() => void update("/decision", { expected_version: draft.version, decision })}>
            {decision === "accept" ? "Accept change" : "Reject change"}
          </button>)}</div>
      </> : <form onSubmit={(e) => { e.preventDefault(); void update("/proposals", {
        expected_version: draft.version, section, instruction: manual ? "Manual edit" : input,
        ...(manual ? { replacement: input } : {}),
        selection, attached_only: attachedOnly,
      }); }}>
        {!manual && <label>Select a passage to revise, or use the whole section
          <textarea readOnly rows={6} value={draft.sections[section]} onSelect={(e) => {
            const field = e.currentTarget;
            // Textareas count UTF-16 units and collapse CRLF. Python indexes Unicode code points.
            const original = draft.sections[section];
            const positions = [0];
            let count = 0;
            for (const token of original.match(/\r\n|[\s\S]/gu) ?? []) {
              count += [...token].length;
              if (token.length === 2 && token !== "\r\n") positions.push(count - 1);
              positions.push(count);
            }
            setSelection(field.selectionStart === field.selectionEnd ? null :
              [positions[field.selectionStart], positions[field.selectionEnd]]);
          }} /></label>}
        {selection && <small>Editing selected passage</small>}
        <label>{manual ? "Edit section text" : "What should change?"}
          <textarea value={input} maxLength={manual ? 32000 : 2000} rows={manual ? 8 : 3}
            disabled={busy} onChange={(e) => setInput(e.target.value)} /></label>
        {!manual && <label className="draft-sources"><input type="checkbox" checked={attachedOnly}
          disabled={busy} onChange={(e) => setAttachedOnly(e.target.checked)} />Use only attached PDFs</label>}
        <div className="run-actions">
          <button className="primary" disabled={busy || !input.trim()}>Preview change</button>
          <button type="button" disabled={busy} onClick={() => {
            const text = draft.sections[section];
            setInput(manual ? "" : selection ? [...text].slice(...selection).join("") : text); setManual(!manual);
          }}>{manual ? "Ask for a revision" : "Edit text myself"}</button>
        </div>
      </form>}
      {!!draft.history.length && <details><summary>Revision history ({draft.history.length})</summary>
        {[...draft.history].reverse().map((item, i) => <details key={i}><summary>
          {item.decision === "accept" ? "Accepted" : "Rejected"} · Section {item.section + 1} · {item.instruction}
        </summary><Changes proposal={item} /></details>)}</details>}
      <footer><a href={`/api/v1${path}/export?format=md`} download>Export Markdown</a>
        <a href={`/api/v1${path}/export?format=pdf`} download>Export PDF</a></footer>
    </>}
  </section>;
}

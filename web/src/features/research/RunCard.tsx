// A Deep mode run in the conversation: its plan, which you confirm or reject, then each step's progress while the
// worker runs it. It polls the run until it ends, then asks the chat to reload so the answer appears under it.
import { useCallback, useEffect, useRef, useState } from "react";
import { EmailPreview, PlanInfo, PlanStepInfo, RunInfo, RunStatus, api, json } from "../../lib/api";
import { RunEvent, timelineLines } from "./timeline";

const FINISHED: RunStatus[] = ["COMPLETED", "PLANNING_FAILED", "EXECUTION_FAILED", "REJECTED", "ABORTED"];
const HAS_PLAN: RunStatus[] = ["PLAN_READY", "EXECUTING", "AWAITING_APPROVAL", "COMPLETED", "EXECUTION_FAILED",
  "REJECTED", "ABORTED"];
const POLL_MS = 2000;

const TOOLS: Record<string, string> = {
  "assistant.search": "Search", "assistant.docs": "Docs", "assistant.code": "Code", "assistant.write": "Write",
  "assistant.pdf": "PDF",
  "agent.research": "Research", "agent.price": "Prices", "agent.specs": "Specs", "agent.review": "Reviews",
  "agent.critic": "Critic", "agent.decision": "Decision", "notify.email": "Email",
};

function headline(run: RunInfo, plan: PlanInfo | null) {
  const steps = plan?.steps ?? [];
  const current = steps.findIndex((s) => s.status === "PENDING" || s.status === "AWAITING_APPROVAL") + 1;
  return {
    CREATED: "Making a plan", PLANNING: "Making a plan", PLAN_READY: "Review the plan",
    EXECUTING: current ? `Running step ${current} of ${steps.length}` : "Finishing",
    AWAITING_APPROVAL: "Waiting for your approval", COMPLETED: "Done", PLANNING_FAILED: "Couldn't make a plan",
    EXECUTION_FAILED: "A step failed", REJECTED: "Rejected", ABORTED: "Stopped",
  }[run.status];
}

/** The run's audit trail: every decision, step attempt and failure, with times. Loaded when opened, and again
 * whenever the run changes while it's open. */
function Timeline({ runId, version, steps }: { runId: string; version: number; steps: PlanStepInfo[] }) {
  const [open, setOpen] = useState(false);
  const [events, setEvents] = useState<RunEvent[] | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!open) return;
    let live = true;
    api<RunEvent[]>(`/runs/${runId}/events`)
      .then((next) => { if (live) { setEvents(next); setFailed(false); } })
      .catch(() => live && setFailed(true));
    return () => { live = false; };
  }, [open, runId, version]);
  const lines = events ? timelineLines(events, steps, (t) => TOOLS[t] ?? t) : [];
  return (
    <details className="run-details" onToggle={(e) => setOpen(e.currentTarget.open)}>
      <summary>Timeline</summary>
      {failed ? <p className="run-note failed">Couldn't load the timeline.</p>
        : !events ? <p className="run-note">Loading…</p>
        : <ol className="run-timeline">{lines.map((l) => (
            <li key={l.sequence} className={l.failed ? "failed" : undefined}><time>{l.time}</time>{l.text}</li>))}</ol>}
    </details>
  );
}

/** A completed step's result in a sentence or two, when it has prose to show. */
function preview(step: PlanStepInfo) {
  const answer = step.result?.answer;
  if (typeof answer !== "string") return "";
  const plain = answer.replace(/\(\s*https?:[^)]*\)/g, "").replace(/[#*_`>[\]【】]/g, "").replace(/\s+/g, " ").trim();
  return plain.length > 180 ? `${plain.slice(0, 180).replace(/\s\S*$/, "")}…` : plain;
}

export default function RunCard({ runId, waiting, onFinished }: {
  runId: string; waiting: boolean; onFinished: () => void;
}) {
  const [run, setRun] = useState<RunInfo | null>(null);
  const [plan, setPlan] = useState<PlanInfo | null>(null);
  const [email, setEmail] = useState<EmailPreview | null>(null);
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState(false);
  const [instruction, setInstruction] = useState("");
  const finished = useRef(!waiting);  // a run that had already ended when the chat opened needs no reload
  const loadSequence = useRef(0);

  const load = useCallback(async () => {
    const sequence = ++loadSequence.current;
    const next = await api<RunInfo>(`/runs/${runId}`);
    const nextPlan = HAS_PLAN.includes(next.status) ? await api<PlanInfo>(`/runs/${runId}/plan`) : null;
    const nextEmail = next.status === "AWAITING_APPROVAL"
      ? await api<EmailPreview>(`/runs/${runId}/email-preview`).catch(() => null) : null;
    if (sequence !== loadSequence.current) return next;
    setPlan(nextPlan);
    setEmail(nextEmail);
    setRun(next);
    if (FINISHED.includes(next.status) && !finished.current) {
      finished.current = true;
      onFinished();  // the answer (or why it stopped) is in the message now
    }
    return next;
  }, [runId, onFinished]);

  useEffect(() => {
    let timer: number | undefined;
    let live = true;
    const tick = async () => {
      try {
        const next = await load();
        if (!live) return;
        setProblem("");
        if (FINISHED.includes(next.status)) return;
      } catch {
        if (live) setProblem("Can't reach the run right now. Retrying…");
      }
      if (live) timer = window.setTimeout(tick, POLL_MS);
    };
    tick();
    return () => { live = false; window.clearTimeout(timer); };
  }, [load]);

  async function decide(decision: "confirm" | "approve" | "reject") {
    if (!run) return;
    setBusy(true);
    try {
      await api(`/runs/${runId}/decision`, json("POST", {
        decision, expected_version: run.state_version,
        ...(decision === "approve" && email ? { preview_digest: email.digest } : {}),
      }));
      await load();
    } catch (e) {
      setProblem(e instanceof Error ? e.message : "That didn't work. Try again.");
    } finally {
      setBusy(false);
    }
  }

  async function revise() {
    if (!run || !instruction.trim()) return;
    setBusy(true);
    try {
      await api(`/runs/${runId}/plan/changes`, json("POST", {
        expected_version: run.state_version, instruction,
      }));
      setEditing(false);
      setInstruction("");
      await load();
    } catch (e) {
      setProblem(e instanceof Error ? e.message : "Couldn't revise the plan.");
    } finally {
      setBusy(false);
    }
  }

  if (!run) return <section className="run-card"><p className="run-note">Loading the plan…</p></section>;
  const done = FINISHED.includes(run.status);
  const steps = plan?.steps ?? [];
  const current = run.status === "EXECUTING" ? steps.find((s) => s.status === "PENDING")?.id : undefined;
  const list = (
    <ol className="run-steps">
      {steps.map((step) => {
        const state = step.id === current ? "running" : step.status.toLowerCase();
        return (
          <li key={step.id} className={`run-step ${state}`}>
            <span className="run-step-mark" aria-hidden="true">
              {{ completed: "✓", failed: "✕", rejected: "✕", running: "", awaiting_approval: "!", pending: "" }[state]}
            </span>
            <div>
              <p className="run-step-line">
                <span className="run-step-tool">{TOOLS[step.tool] ?? step.tool}</span> {step.summary}
              </p>
              {step.status === "COMPLETED" && preview(step) && <p className="run-step-result">{preview(step)}</p>}
              {step.error && step.status === "FAILED" && <p className="run-step-error">{step.error}</p>}
            </div>
          </li>
        );
      })}
    </ol>
  );
  return (
    <section className={`run-card ${run.status.toLowerCase()}`} aria-label="Plan" aria-busy={!done}>
      <header className="run-head">
        {!done && <span className="run-pulse" aria-hidden="true" />}
        <h3>{headline(run, plan)}</h3>
      </header>
      {plan?.summary && <p className="run-summary">{plan.summary}</p>}
      {steps.length > 0 && (done
        ? <details className="run-details"><summary>Show the {steps.length} steps</summary>{list}</details>
        : list)}
      {run.status === "PLAN_READY" && (
        <div className="run-actions">
          {editing ? <form className="plan-feedback" onSubmit={(e) => { e.preventDefault(); void revise(); }}>
            <label>What should change?<textarea autoFocus maxLength={2000} value={instruction}
              onChange={(e) => setInstruction(e.target.value)} /></label>
            <button className="primary" disabled={busy || !instruction.trim()}>Revise plan</button>
            <button type="button" disabled={busy} onClick={() => setEditing(false)}>Cancel</button>
          </form> : <>
          <button className="primary" disabled={busy} onClick={() => decide("confirm")}>Run this plan</button>
          <button disabled={busy} onClick={() => setEditing(true)}>Request changes</button>
          <button disabled={busy} onClick={() => decide("reject")}>Reject</button>
          </>}
        </div>
      )}
      {run.status === "AWAITING_APPROVAL" && (
        <div className="run-approval">
          {email ? (
            <>
              <p className="run-note">The next step sends this email to <strong>{email.to}</strong>:</p>
              <p className="run-email-subject">{email.subject}</p>
              <pre className="run-email-body">{email.body}</pre>
            </>
          ) : <p className="run-note">The next step needs your approval.</p>}
          <div className="run-actions">
            <button className="primary" disabled={busy || !email} onClick={() => decide("approve")}>Send it</button>
            <button disabled={busy} onClick={() => decide("reject")}>Don't send</button>
          </div>
        </div>
      )}
      {(run.status === "EXECUTING" || run.status === "PLANNING" || run.status === "CREATED") && (
        <p className="run-note">This runs in the background, so you can leave the chat and come back.</p>
      )}
      {problem && <p className="run-note failed" role="alert">{problem}</p>}
      <Timeline runId={run.id} version={run.state_version} steps={steps} />
    </section>
  );
}

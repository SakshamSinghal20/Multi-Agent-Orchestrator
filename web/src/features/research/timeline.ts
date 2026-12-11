// A run's audit trail (GET /runs/{id}/events) as lines a person can read: what happened, when, and who did it.
import { PlanStepInfo } from "../../lib/api";

export type RunEvent = { sequence: number; event_type: string; actor: string; payload: Record<string, any>; occurred_at: string };
export type TimelineLine = { sequence: number; time: string; text: string; failed: boolean };

type Operation = { calls: number; seconds: number; errors?: number };

function metrics(payload: Record<string, any>) {
  const operations: Record<string, Operation> = payload.metrics?.operations ?? {};
  const parts = Object.entries(operations).map(([name, o]) =>
    `${name} ${o.calls}× ${o.seconds.toFixed(1)}s${o.errors ? `, ${o.errors} failed` : ""}`);
  const wall = typeof payload.wall_seconds === "number" ? ` in ${payload.wall_seconds.toFixed(1)}s` : "";
  return `Worker finished a turn${wall}${parts.length ? `: ${parts.join(" · ")}` : ""}`;
}

export function timelineLines(events: RunEvent[], steps: PlanStepInfo[], tool: (name: string) => string): TimelineLine[] {
  const step = (id: string) => {
    const s = steps.find((x) => x.id === id);
    return s ? `Step ${s.position} (${tool(s.tool)})` : "A step";  // position counts from 1
  };
  return events.map((e) => {
    const p = e.payload ?? {};
    const by = e.actor === "operator" ? "You" : "The worker";
    const text: Record<string, string> = {
      RUN_CREATED: "Run created",
      PLANNING_STARTED: `Planning started${p.model ? ` with ${p.model}` : ""}`,
      PLAN_SAVED: `Plan ready with ${p.plan?.steps?.length ?? "its"} steps`,
      PLANNING_FAILED: `Couldn't make a plan${p.errors?.length ? `: ${p.errors.join("; ")}` : ""}`,
      PLAN_CONFIRMED: `${by} confirmed the plan`,
      PLAN_REJECTED: `${by} rejected the plan`,
      PLAN_CHANGES_REQUESTED: `${by} asked for changes to the plan`,
      STEP_COMPLETED: `${step(p.step_id)} done`,
      STEP_FAILED: `${step(p.step_id)} failed${p.attempt ? ` (attempt ${p.attempt})` : ""}: ${p.error ?? "no reason recorded"}`,
      APPROVAL_REQUESTED: `Waiting for approval to run ${tool(p.tool ?? "the next step")}`,
      STEP_APPROVED: `${by} approved the step`,
      STEP_REJECTED: `${by} rejected the step`,
      RUN_COMPLETED: "Run finished",
      EXECUTION_FAILED: "Run stopped because a step failed",
      RUN_CANCELLED: `${by} stopped the run`,
      WORKER_METRICS: metrics(p),
    };
    const fallback = e.event_type.charAt(0) + e.event_type.slice(1).toLowerCase().replaceAll("_", " ");
    return { sequence: e.sequence, time: new Date(e.occurred_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }),
             text: text[e.event_type] ?? fallback, failed: /FAILED$/.test(e.event_type) };
  });
}

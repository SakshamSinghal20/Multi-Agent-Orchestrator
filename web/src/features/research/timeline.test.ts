import { describe, expect, it } from "vitest";
import { PlanStepInfo } from "../../lib/api";
import { RunEvent, timelineLines } from "./timeline";

const step = { id: "u1", position: 2, step_key: "s2", summary: "", tool: "agent.price", status: "FAILED", result: null, error: null } as PlanStepInfo;
const at = (sequence: number, event_type: string, payload: Record<string, unknown>, actor = "worker"): RunEvent =>
  ({ sequence, event_type, actor, payload, occurred_at: "2026-12-12T10:00:00Z" });

describe("timelineLines", () => {
  it("names the failed step, its attempt and the reason", () => {
    const [line] = timelineLines([at(4, "STEP_FAILED", { step_id: "u1", attempt: 2, error: "RuntimeError: no stock" })], [step], () => "Prices");
    expect(line).toMatchObject({ sequence: 4, failed: true, text: "Step 2 (Prices) failed (attempt 2): RuntimeError: no stock" });
  });

  it("sums up the worker's model and search calls", () => {
    const [line] = timelineLines([at(9, "WORKER_METRICS", { wall_seconds: 12.34,
      metrics: { operations: { llm: { calls: 3, seconds: 4.21, errors: 0 }, search: { calls: 2, seconds: 1.1, errors: 1 } } } })], [], (t) => t);
    expect(line.text).toBe("Worker finished a turn in 12.3s: llm 3× 4.2s · search 2× 1.1s, 1 failed");
    expect(line.failed).toBe(false);
  });

  it("says who decided, and reads unknown events", () => {
    const lines = timelineLines([at(1, "PLAN_CONFIRMED", {}, "operator"), at(2, "SOMETHING_NEW", {})], [], (t) => t);
    expect(lines.map((l) => l.text)).toEqual(["You confirmed the plan", "Something new"]);
  });
});

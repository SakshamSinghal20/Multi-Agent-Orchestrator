import { CSSProperties } from "react";

// Each agent is a little ghost in its own colours, so a reply shows at a glance which agent wrote it. The colour
// swirls slowly inside it and its eyes blink and glance around; while the agent is working (`busy`) it looks around
// faster. The outline is one SVG clip path (GhostShape, rendered once at the root) that scales to any size.

type Palette = [highlight: string, middle: string, deep: string];
const PALETTES: Record<string, Palette> = {
  chat: ["#b7efd9", "#5fbfa8", "#1f7d6e"],
  search: ["#cdd8ff", "#819be6", "#3a5cc4"],
  code: ["#ffe2ad", "#e3a64c", "#a5621a"],
  docs: ["#f5c8e6", "#c98bc0", "#7a3e6b"],
  analyst: ["#c9f0f7", "#7fc4d8", "#2b7f97"],
  deep: ["#e4a8cd", "#9a88ab", "#5b8dd9"],  // the colours of the original ghost
};
const UNKNOWN: Palette = ["#dfe5e1", "#9aa8a1", "#5b6862"];
const ORDER = Object.keys(PALETTES);

/** The name an agent is shown by; most are their id, capitalised. */
export function agentName(agent: string) {
  return { analyst: "Data" }[agent] ?? agent[0].toUpperCase() + agent.slice(1);
}

export function AgentMark({ agent, busy = false }: { agent: string | null; busy?: boolean }) {
  const [highlight, middle, deep] = (agent && PALETTES[agent]) || UNKNOWN;
  const position = Math.max(0, ORDER.indexOf(agent ?? ""));
  const style = {
    "--ghost-1": highlight, "--ghost-2": middle, "--ghost-3": deep,
    "--ghost-delay": `${-position * 1.7}s`,  // so the ghosts on screen don't all blink at once
  } as CSSProperties;
  return (
    <span className={`agent-mark ghost${busy ? " busy" : ""}`} style={style} aria-hidden="true">
      <span className="ghost-body">
        <span className="ghost-swirl" />
        <span className="ghost-eyes"><i /><i /></span>
      </span>
    </span>
  );
}

/** The ghost's outline, in units of the box it fills: a dome, straight sides, and three rounded lobes at the foot. */
export function GhostShape() {
  return (
    <svg width="0" height="0" style={{ position: "absolute" }} aria-hidden="true" focusable="false">
      <clipPath id="ghost-shape" clipPathUnits="objectBoundingBox">
        <path d="M0.11,0.43 A0.39,0.39 0 0 1 0.89,0.43 L0.89,0.86 Q0.89,0.985 0.76,0.985
                 C0.70,0.985 0.68,0.905 0.63,0.905 C0.58,0.905 0.56,0.985 0.5,0.985
                 C0.44,0.985 0.42,0.905 0.37,0.905 C0.32,0.905 0.30,0.985 0.24,0.985 Q0.11,0.985 0.11,0.86 Z" />
      </clipPath>
    </svg>
  );
}

export function Logo() {
  return (
    <span className="logo">
      <svg width="26" height="26" viewBox="0 0 32 32" aria-hidden="true">
        <rect width="32" height="32" rx="8" fill="var(--accent)" />
        <circle cx="11" cy="16" r="4" fill="var(--bg)" />
        <circle cx="21" cy="10" r="3" fill="var(--bg)" />
        <circle cx="21" cy="22" r="3" fill="var(--bg)" />
        <path d="M14.5 14.5 18.5 11.5M14.5 17.5l4 3" stroke="var(--bg)" strokeWidth="1.6" />
      </svg>
      Orchestrator
    </span>
  );
}

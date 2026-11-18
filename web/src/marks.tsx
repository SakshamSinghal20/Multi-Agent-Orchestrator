// Each agent gets a colour and a letter, so a reply shows at a glance which agent wrote it.
const AGENTS: Record<string, { color: string; letter: string }> = {
  chat: { color: "var(--agent-chat)", letter: "C" },
  search: { color: "var(--agent-search)", letter: "S" },
  code: { color: "var(--agent-code)", letter: "</" },
  docs: { color: "var(--agent-docs)", letter: "D" },
  deep: { color: "var(--agent-deep)", letter: "Δ" },
};

export function AgentMark({ agent }: { agent: string }) {
  const style = AGENTS[agent] ?? { color: "var(--muted)", letter: agent.slice(0, 1).toUpperCase() };
  return (
    <span className="agent-mark" style={{ background: style.color }} aria-hidden="true">
      {style.letter}
    </span>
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

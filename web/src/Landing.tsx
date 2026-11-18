// What a signed-out visitor sees: what the assistant does, a demo of the message box that plays by itself (typing a
// request, then lighting up the agent the router would hand it to), and the way in. Nothing here takes input.
import { useEffect, useState } from "react";
import { AgentMark, Logo } from "./marks";
import { ThemeToggle } from "./theme";
import WaveBars from "./WaveBars";

const AGENTS = [
  { id: "chat", label: "Chat" }, { id: "search", label: "Search" }, { id: "code", label: "Code" },
  { id: "docs", label: "Docs" }, { id: "deep", label: "Deep" },
];

const DEMOS = [
  { agent: "search", text: "What's the RBI repo rate right now, with sources?", note: "Search answers from the web and cites every fact" },
  { agent: "code", text: "Build a to-do list app and run its tests", note: "Code writes it, runs it in a sandbox and fixes what fails" },
  { agent: "docs", text: "What does the warranty in this manual leave out?", note: "Docs reads your PDFs and cites the page" },
  { agent: "deep", text: "Compare Notion and Obsidian for students and give me a PDF report", note: "Deep plans the steps, runs them once you approve, and writes the report" },
  { agent: "chat", text: "Draft a short email moving our meeting to Friday", note: "Chat writes, explains and brainstorms" },
];

const TYPE_MS = 45, DELETE_MS = 18, ROUTE_PAUSE_MS = 450, HOLD_MS = 2600, NEXT_PAUSE_MS = 350;

/** The demo's state: which request, how much of it is typed, and whether the router has picked its agent yet. */
function useDemo() {
  const [index, setIndex] = useState(0);
  const [typed, setTyped] = useState(0);
  const [routed, setRouted] = useState(false);
  const reduced = typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches;

  useEffect(() => {
    const text = DEMOS[index].text;
    if (reduced) {  // no typing: each request appears whole, already routed
      setTyped(text.length);
      setRouted(true);
      const next = window.setTimeout(() => setIndex((index + 1) % DEMOS.length), HOLD_MS + 1500);
      return () => window.clearTimeout(next);
    }
    let timer = 0, chars = 0;
    const deleteBack = () => {
      chars -= 1;
      setTyped(chars);
      if (chars > 0) timer = window.setTimeout(deleteBack, DELETE_MS);
      else timer = window.setTimeout(() => setIndex((index + 1) % DEMOS.length), NEXT_PAUSE_MS);
    };
    const typeOn = () => {
      chars += 1;
      setTyped(chars);
      if (chars < text.length) timer = window.setTimeout(typeOn, TYPE_MS);
      else timer = window.setTimeout(() => {
        setRouted(true);
        timer = window.setTimeout(() => {
          setRouted(false);
          deleteBack();
        }, HOLD_MS);
      }, ROUTE_PAUSE_MS);
    };
    setTyped(0);
    setRouted(false);
    timer = window.setTimeout(typeOn, NEXT_PAUSE_MS);
    return () => window.clearTimeout(timer);
  }, [index, reduced]);

  return { demo: DEMOS[index], typed, routed };
}

function Demo() {
  const { demo, typed, routed } = useDemo();
  const picked = AGENTS.find((a) => a.id === demo.agent)!;
  return (
    <figure className="demo" aria-label="A demo of the message box: each request goes to the agent best able to handle it.">
      <div className="demo-box" aria-hidden="true">
        <div className="demo-agents">
          <span className={`demo-chip${routed ? "" : " on"}`}>Auto</span>
          {AGENTS.map((a) => (
            <span key={a.id} className={`demo-chip${routed && a.id === demo.agent ? " on" : ""}`}>
              <AgentMark agent={a.id} />{a.label}
            </span>
          ))}
        </div>
        <p className="demo-text">
          {demo.text.slice(0, typed)}<span className="demo-caret" />
        </p>
      </div>
      <figcaption className={`demo-note${routed ? " shown" : ""}`} aria-live="off">
        <AgentMark agent={picked.id} /> {demo.note}
      </figcaption>
    </figure>
  );
}

export default function Landing({ onStart }: { onStart: (mode: "signin" | "signup") => void }) {
  return (
    <div className="landing">
      <WaveBars className="landing-waves" />
      <header className="landing-nav">
        <Logo />
        <nav>
          <ThemeToggle />
          <button className="link-button" onClick={() => onStart("signin")}>Sign in</button>
          <button className="primary small" onClick={() => onStart("signup")}>Create account</button>
        </nav>
      </header>
      <main className="landing-hero">
        <h1><span className="line">One conversation,</span> <span className="line">a team of agents behind it.</span></h1>
        <p className="landing-lede">
          Ask a question, search the web with sources, write and run code, read your PDFs, or hand over a bigger goal
          and approve the plan before it runs.
        </p>
        <Demo />
        <div className="landing-cta">
          <button className="primary" onClick={() => onStart("signup")}>Create an account</button>
          <button className="link-button" onClick={() => onStart("signin")}>I already have one</button>
        </div>
      </main>
    </div>
  );
}

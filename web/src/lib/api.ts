// The backend API. Same origin in production (FastAPI serves the build) and in dev (Vite proxies /api).

export type Account = { username: string; name: string | null; mode: "accounts" | "local" };
export type AuthConfig = { mode: "accounts" | "local"; google: boolean };
export type AgentInfo = { id: string; label: string; description: string };
/** What a reply cites as [n]: a web page, or a page of an attached document (`detail` says which page). */
export type Source = { title: string; url: string; detail?: string };
/** A PDF attached to a chat for the Docs agent. */
export type DocumentInfo = { id: string; filename: string; pages: number; size: number; created_at: string };
/** One tool call by the Code agent. */
export type Step = { tool: string; target: string; ok: boolean; detail: string; exit?: number };
export type FileEntry = { path: string; size: number };
export type FileContent = FileEntry & { content: string | null };
export type Project = { id: string; name: string; instructions: string };
export type ChatSummary = { project_id?: string | null; id: string; title: string; created_at: string; updated_at: string };
export type Message = {
  id: string;
  role: "user" | "assistant";
  content: string;
  agent: string | null;
  model: string | null;
  status: "complete" | "partial" | "failed" | "running";
  sources: Source[] | null;
  activity: Step[] | null;
  run_id: string | null;  // a Deep mode run; its answer replaces the content when it ends
  report: { title: string; pages: number } | null;  // a Deep mode answer that came with a PDF report
  error?: string | null;  // why a failed or broken reply stopped
  created_at: string;
};
export type ChatDetail = ChatSummary & { messages: Message[] };

// --- Deep mode: a run of the planner, from the run API the research page also uses ---

export type RunStatus = "CREATED" | "PLANNING" | "PLAN_READY" | "EXECUTING" | "AWAITING_APPROVAL" | "COMPLETED"
  | "PLANNING_FAILED" | "EXECUTION_FAILED" | "REJECTED" | "ABORTED";
export type RunInfo = { id: string; goal: string; status: RunStatus; state_version: number; error: string | null };
export type PlanStepInfo = {
  id: string; position: number; step_key: string; summary: string; tool: string;
  status: "PENDING" | "AWAITING_APPROVAL" | "COMPLETED" | "FAILED" | "REJECTED";
  result: Record<string, unknown> | null; error: string | null;
};
export type PlanInfo = { summary: string; steps: PlanStepInfo[] };
export type EmailPreview = { to: string; subject: string; body: string; digest: string };

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

async function failure(response: Response) {
  const body = await response.json().catch(() => null);
  return new ApiError(response.status, body?.error?.message ?? `Request failed (${response.status})`);
}

export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(`/api/v1${path}`, {
    ...init,
    credentials: "same-origin",
    // A string body is JSON; FormData (an upload) sets its own multipart Content-Type.
    headers: typeof init.body === "string" ? { "Content-Type": "application/json", ...init.headers } : init.headers,
  });
  if (!response.ok) throw await failure(response);
  return (response.status === 204 ? undefined : await response.json()) as T;
}

/** Attaches a PDF to a chat; it is read and indexed before this resolves. */
export function attachDocument(chatId: string, file: File) {
  const form = new FormData();
  form.append("file", file);
  return api<DocumentInfo>(`/chats/${chatId}/documents`, { method: "POST", body: form });
}

/** Uploads a CSV or XLSX (its first worksheet) as a table for the Data agent; returns the saved table's name. */
export function attachTable(chatId: string, file: File) {
  const query = new URLSearchParams({ filename: file.name });
  return api<{ name: string }>(`/chats/${chatId}/datasets?${query}`, { method: "POST", body: file });
}

/** A reply printed as a PDF report: shown in the browser, or saved when `download`. */
export function replyPdfUrl(chatId: string, messageId: string, download = false) {
  return `/api/v1/chats/${chatId}/messages/${messageId}/pdf${download ? "?download=true" : ""}`;
}

/** A workspace file's API path, each segment encoded. */
export function filePath(chatId: string, path: string) {
  return `/chats/${chatId}/files/${path.split("/").map(encodeURIComponent).join("/")}`;
}

export const json = (method: string, body?: unknown): RequestInit => ({
  method,
  body: body === undefined ? undefined : JSON.stringify(body),
});

// --- streamed replies: Server-Sent Events over the POST that sends the message ---

export type StreamEvent =
  | { event: "start"; data: { agent: string; user_message: Message } }
  | { event: "status"; data: { text: string } }
  | { event: "sources"; data: { sources: Source[] } }
  | { event: "activity"; data: Step }
  | { event: "run"; data: { run_id: string } }
  | { event: "token"; data: { text: string } }
  | { event: "done" | "error"; data: { message: Message; error: string | null } };

/** Splits complete `event:`/`data:` blocks off the buffer; returns them and the unfinished remainder. */
export function parseEvents(buffer: string): { events: StreamEvent[]; rest: string } {
  const blocks = buffer.replace(/\r\n/g, "\n").split("\n\n");
  const rest = blocks.pop() ?? "";
  const events = blocks.flatMap((block) => {
    let event = "message";
    const data: string[] = [];
    for (const line of block.split("\n")) {
      if (line.startsWith("event:")) event = line.slice(6).trim();
      else if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
    }
    return data.length ? [{ event, data: JSON.parse(data.join("\n")) } as StreamEvent] : [];
  });
  return { events, rest };
}

export async function sendMessage(
  chatId: string,
  content: string,
  agent: string,
  onEvent: (event: StreamEvent) => void,
  signal: AbortSignal,
) {
  const response = await fetch(`/api/v1/chats/${chatId}/messages`, {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ content, agent }),
    signal,
  });
  if (!response.ok || !response.body) throw await failure(response);
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    const parsed = parseEvents(buffer + value);
    buffer = parsed.rest;
    parsed.events.forEach(onEvent);
  }
}

import DataAnalyst from "../data/DataAnalyst";
import WarpGradient from "../../components/ui/warp-gradient";
// The signed-in screen: the chat list, the open conversation, and the Code agent's files beside it. It owns the state
// and sending a message; Transcript shows the messages and Composer takes the next one.
import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router";
import {
  Account, AgentInfo, ApiError, ChatDetail, ChatSummary, DocumentInfo, FileEntry, Message, Project, Source, Step, api,
  attachDocument, attachTable, json, sendMessage,
} from "../../lib/api";
import Attachments from "./Attachments";
import Composer from "./Composer";
import FilesPanel from "../workspace/FilesPanel";
import Sidebar from "./Sidebar";
import ProjectPicker from "../projects/ProjectPicker";
import Transcript, { Live } from "./Transcript";

const CHAT_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export default function ChatScreen({ me, onSignedOut }: { me: Account; onSignedOut: (explicitly?: boolean) => void }) {
  // The open chat is the one in the address (/chat/<id>); /chat alone is a new chat.
  const { chatId } = useParams();
  const navigate = useNavigate();
  const [projects, setProjects] = useState<Project[]>([]);
  const [projectId, setProjectId] = useState("");
  const [chats, setChats] = useState<ChatSummary[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [agents, setAgents] = useState<AgentInfo[]>([]);
  const [agent, setAgent] = useState("auto");
  const [draft, setDraft] = useState("");
  const [live, setLive] = useState<Live | null>(null);
  const [notice, setNotice] = useState("");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [desktopCollapsed, setDesktopCollapsed] = useState(false);
  const menuButton = useRef<HTMLButtonElement>(null);
  function closeSidebar() {
    if (!window.matchMedia("(max-width: 860px)").matches) setDesktopCollapsed(true);
    setSidebarOpen(false);
    requestAnimationFrame(() => menuButton.current?.focus());
  }
  function openSidebar() {
    if (window.matchMedia("(max-width: 860px)").matches) setSidebarOpen(true);
    else setDesktopCollapsed(false);
    requestAnimationFrame(() => document.querySelector<HTMLButtonElement>("#chat-sidebar .sidebar-brand button")?.focus());
  }
  const [files, setFiles] = useState<FileEntry[]>([]);
  const [analystChat, setAnalystChat] = useState<string | null>(null);
  const [analystTable, setAnalystTable] = useState<string | undefined>(undefined);
  const [tables, setTables] = useState<string[]>([]);
  const [filesOpen, setFilesOpen] = useState(false);
  const [documents, setDocuments] = useState<DocumentInfo[]>([]);
  const [uploading, setUploading] = useState<string | null>(null);
  const active = useRef<string | null>(null);
  const abort = useRef<AbortController | null>(null);
  const liveText = useRef("");
  const liveSources = useRef<Source[] | null>(null);
  const liveActivity = useRef<Step[]>([]);

  const fail = useCallback((e: unknown) => {
    if (e instanceof ApiError && e.status === 401) onSignedOut();
    else setNotice(e instanceof Error ? e.message : "Something went wrong. Try again.");
  }, [onSignedOut]);

  const refreshChats = useCallback(() => api<ChatSummary[]>("/chats").then(setChats).catch(fail), [fail]);
  const refreshFiles = useCallback((id: string) => {
    api<FileEntry[]>(`/chats/${id}/files`).then((list) => active.current === id && setFiles(list)).catch(fail);
  }, [fail]);
  /** The open chat's messages again: a Deep mode run that just ended has written its answer into one. */
  const reloadMessages = useCallback(() => {
    const id = active.current;
    if (id) api<ChatDetail>(`/chats/${id}`).then((chat) => active.current === id && setMessages(chat.messages)).catch(fail);
  }, [fail]);
  const refreshTables = useCallback((id: string) => {
    api<string[]>(`/chats/${id}/datasets`).then((list) => active.current === id && setTables(list)).catch(fail);
  }, [fail]);
  const refreshDocuments = useCallback((id: string) => {
    api<DocumentInfo[]>(`/chats/${id}/documents`).then((list) => active.current === id && setDocuments(list)).catch(fail);
  }, [fail]);

  useEffect(() => {
    refreshChats();
    api<Project[]>("/projects").then(setProjects).catch(fail);
    api<AgentInfo[]>("/agents").then(setAgents).catch(fail);
  }, [refreshChats, fail]);

  useEffect(() => {
    if (!sidebarOpen) return;
    const close = (e: globalThis.KeyboardEvent) => e.key === "Escape" && closeSidebar();
    addEventListener("keydown", close);
    return () => removeEventListener("keydown", close);
  }, [sidebarOpen]);

  /** Opens a chat by moving to its address; the effect below then loads it. */
  function openChat(id: string | null) {
    if (id === null && !chatId) loadChat(null);
    navigate(id ? `/chat/${id}` : "/chat");
  }

  useEffect(() => {
    // Only a chat id goes into API paths. The address is decoded, so a crafted link like /chat/..%2F..%2Fx could
    // otherwise point the app's signed-in requests at another API route; anything else counts as a missing chat.
    if (chatId && !CHAT_ID.test(chatId)) {
      active.current = null;
      setActiveId(null);
      navigate("/chat", { replace: true });
      setNotice("That chat doesn't exist, or it isn't yours.");
      return;
    }
    const id = chatId ?? null;
    if (id !== active.current) loadChat(id);  // a new chat already open under its new address isn't reloaded
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chatId]);

  async function loadChat(id: string | null) {
    abort.current?.abort();
    abort.current = null;
    setLive(null);
    setAgent("auto");
    setDraft("");
    active.current = id;
    setActiveId(id);
    setMessages([]);
    setNotice("");
    setSidebarOpen(false);
    setFiles([]);
    setFilesOpen(false);
    setDocuments([]);
    setTables([]);
    if (!id) return;
    refreshFiles(id);
    refreshDocuments(id);
    refreshTables(id);
    try {
      const chat = await api<ChatDetail>(`/chats/${id}`);
      if (active.current !== id) return;
      setMessages(chat.messages);
      setProjectId(chat.project_id || "");  // a linked chat opens with its project's list beside it
    } catch (e) {
      if (e instanceof ApiError && e.status === 404 && active.current === id) {
        // Not a chat, or not yours: back to a new chat, saying why (the address change doesn't reload anything).
        active.current = null;
        setActiveId(null);
        navigate("/chat", { replace: true });
        setNotice("That chat doesn't exist, or it isn't yours.");
      } else fail(e);
    }
  }

  /** The open chat's id, creating the chat first when this is a new one. */
  async function ensureChat(signal?: AbortSignal) {
    if (active.current) return active.current;
    const chat = await api<ChatSummary>("/chats", json("POST", { project_id: projectId || null }));
    signal?.throwIfAborted();
    active.current = chat.id;
    setActiveId(chat.id);
    setChats((list) => [chat, ...list]);
    navigate(`/chat/${chat.id}`, { replace: true });  // the new chat gets its own address, keeping the reply going
    if (projectId) { refreshFiles(chat.id); refreshDocuments(chat.id); refreshTables(chat.id); }
    return chat.id;
  }

  async function attach(file: File) {
    if (uploading) return;
    setNotice("");
    setUploading(file.name);
    try {
      const id = await ensureChat();
      if (/\.(csv|xlsx)$/i.test(file.name)) {  // a table for the Data agent
        const { name } = await attachTable(id, file);
        if (active.current === id) setTables((list) => list.includes(name) ? list : [...list, name]);
        refreshFiles(id);
        return;
      }
      const added = await attachDocument(id, file);
      // The same PDF attached again comes back as the existing document, so it isn't listed twice.
      if (active.current === id) setDocuments((list) => list.some((d) => d.id === added.id) ? list : [...list, added]);
    } catch (e) {
      fail(e);
    } finally {
      setUploading(null);
    }
  }

  async function removeDocument(documentId: string) {
    const id = active.current;
    if (!id) return;
    try {
      await api(`/chats/${id}/documents/${documentId}`, { method: "DELETE" });
      setDocuments((list) => list.filter((d) => d.id !== documentId));
    } catch (e) {
      fail(e);
    }
  }

  async function send(text: string) {
    text = text.trim();
    if (!text || live) return;
    setNotice("");
    setDraft("");
    const controller = new AbortController();
    abort.current = controller;
    liveText.current = "";
    liveSources.current = null;
    liveActivity.current = [];
    setLive({ agent: null, text: "", question: text });
    let started = false;
    try {
      const chatId = await ensureChat(controller.signal);
      await sendMessage(chatId, text, agent, (event) => {
        if (abort.current !== controller) return;
        if (event.event === "start") {
          started = true;
          setMessages((list) => [...list, event.data.user_message]);
          setLive((l) => l && { ...l, agent: event.data.agent, question: "" });
        } else if (event.event === "status") {
          setLive((l) => l && { ...l, status: event.data.text });
        } else if (event.event === "sources") {
          liveSources.current = event.data.sources;
          setLive((l) => l && { ...l, sources: event.data.sources });
        } else if (event.event === "activity") {
          liveActivity.current = [...liveActivity.current, event.data];
          setLive((l) => l && { ...l, activity: liveActivity.current });
          if (["write_file", "edit_file", "delete_file", "run_command"].includes(event.data.tool)) refreshFiles(chatId);
        } else if (event.event === "token") {
          liveText.current += event.data.text;
          setLive((l) => l && { ...l, text: liveText.current });
        } else if (event.event === "done" || event.event === "error") {  // "run" needs nothing: the saved message shows it
          const { message, error } = event.data;
          setMessages((list) => [...list, message]);
          if (error) setErrors((all) => ({ ...all, [message.id]: error }));
        }
      }, controller.signal);
    } catch (e) {
      if (abort.current !== controller) return;
      if (controller.signal.aborted) {
        // Stopped: the server saves what arrived; show the same until the chat is next loaded.
        if (started && active.current) {
          setMessages((list) => [...list, { id: `stopped-${Date.now()}`, role: "assistant", content: liveText.current,
            agent: null, model: null, status: liveText.current ? "partial" : "failed", sources: liveSources.current,
            activity: liveActivity.current, run_id: null, report: null, created_at: "" }]);
        }
      } else {
        if (!started) setDraft(text);  // nothing was saved, so the question goes back into the box
        fail(e);
      }
    } finally {
      if (abort.current === controller) {
        setLive(null);
        abort.current = null;
        refreshChats();
        if (active.current) refreshFiles(active.current);
      }
    }
  }

  const title = chats.find((c) => c.id === activeId)?.title ?? "New chat";
  return (
    <div className={`chat-screen${desktopCollapsed ? " sidebar-collapsed" : ""}${sidebarOpen ? " sidebar-open" : ""}${filesOpen && activeId ? " files-open" : ""}`}>
      <Sidebar
        onClose={closeSidebar}
        me={me}
        chats={chats.filter((chat) => (chat.project_id || "") === projectId)}
        projectPicker={<ProjectPicker projects={projects} selected={projectId} onError={fail}
          onSelect={(id) => { setProjectId(id); openChat(null); setDraft(""); }}
          onSave={(project) => {
            setProjects((all) => [...all.filter((p) => p.id !== project.id), project]);
            if (projectId !== project.id) { setProjectId(project.id); openChat(null); setDraft(""); }
          }} />}
        activeId={activeId}
        onOpen={openChat}
        onChanged={refreshChats}
        onDeleted={(id) => { if (id === activeId) openChat(null); refreshChats(); }}
        onError={fail}
        onSignedOut={() => onSignedOut(true)}
      />
      <button className="scrim" aria-label="Close the chat list" onClick={closeSidebar} tabIndex={-1} />
      <main className="chat">
        <WarpGradient />
        <header className="chat-head">
          <button className="icon-button menu-button" ref={menuButton} aria-label="Open sidebar" title="Open sidebar" aria-controls="chat-sidebar" onClick={openSidebar}>
            <svg width="20" height="20" viewBox="0 0 20 20" aria-hidden="true"><path d="M3 5h14M3 10h14M3 15h14" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" /></svg>
          </button>
          <h1>{projectId && <small>{projects.find((p) => p.id === projectId)?.name} / </small>}{title}</h1>
          {files.length > 0 && (
            <button className="files-button" aria-expanded={filesOpen} onClick={() => setFilesOpen((open) => !open)}>
              <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true"><path d="M2 3.5h4l1.5 1.5H14v8H2z" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinejoin="round" /></svg>
              Files <span className="count">{files.length}</span>
            </button>
          )}
        </header>
        <Transcript chatId={activeId} agent={agent} messages={messages} live={live} errors={errors} onPick={send} onRunFinished={reloadMessages} />
        <div className="composer-wrap">
          {notice && <p className="notice" role="alert">{notice}</p>}
          <Attachments documents={documents} tables={tables} uploading={uploading} onRemove={removeDocument}
                       onOpenTable={(name) => { setAnalystTable(name); setAnalystChat(activeId); }} />
          <Composer
            agents={agents}
            agent={agent}
            showAgentPicker={!live && messages.length === 0}
            onAgent={setAgent}
            draft={draft}
            onDraft={setDraft}
            busy={!!live}
            onSend={() => send(draft)}
            onStop={() => abort.current?.abort()}
            onAttach={attach}
          />
        </div>
      </main>
      {analystChat && analystChat === activeId && <DataAnalyst key={`${analystChat}-${analystTable}`} chatId={analystChat} initial={analystTable}
        onClose={() => setAnalystChat(null)} onUpload={() => { refreshFiles(analystChat); refreshTables(analystChat); }} />}
      {filesOpen && activeId && files.length > 0 && (
        <FilesPanel chatId={activeId} title={title} files={files} onClose={() => setFilesOpen(false)} onError={fail} />
      )}
    </div>
  );
}

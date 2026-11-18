import { FormEvent, ReactNode, useState } from "react";
import { Account, ChatSummary, api, json } from "./api";
import { Logo } from "./marks";

function group(chats: ChatSummary[]) {
  const today = new Date().setHours(0, 0, 0, 0);
  const week = today - 6 * 86_400_000;
  const groups: [string, ChatSummary[]][] = [["Today", []], ["Previous 7 days", []], ["Older", []]];
  for (const chat of chats) {
    const at = new Date(chat.updated_at).getTime();
    groups[at >= today ? 0 : at >= week ? 1 : 2][1].push(chat);
  }
  return groups.filter(([, list]) => list.length);
}

type Props = {
  onClose: () => void;
  me: Account;
  projectPicker?: ReactNode;
  chats: ChatSummary[];
  activeId: string | null;
  onOpen: (id: string | null) => void;
  onChanged: () => void;
  onDeleted: (id: string) => void;
  onError: (e: unknown) => void;
  onSignedOut: () => void;
};

export default function Sidebar({ onClose, projectPicker, me, chats, activeId, onOpen, onChanged, onDeleted, onError, onSignedOut }: Props) {
  const [renaming, setRenaming] = useState<string | null>(null);
  const [confirming, setConfirming] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const visibleChats = chats.filter((chat) => chat.title.toLowerCase().includes(query.trim().toLowerCase()));

  async function rename(event: FormEvent<HTMLFormElement>, id: string) {
    event.preventDefault();
    const title = String(new FormData(event.currentTarget).get("title")).trim();
    setRenaming(null);
    if (!title) return;
    try {
      await api(`/chats/${id}`, json("PATCH", { title }));
      onChanged();
    } catch (e) {
      onError(e);
    }
  }

  async function remove(id: string) {
    setConfirming(null);
    try {
      await api(`/chats/${id}`, { method: "DELETE" });
      onDeleted(id);
    } catch (e) {
      onError(e);
    }
  }

  async function signOut() {
    await api("/auth/logout", json("POST")).catch(() => undefined);
    onSignedOut();
  }

  const who = me.name || me.username;
  return (
    <aside id="chat-sidebar" className="sidebar">
      <div className="sidebar-top">
        <div className="sidebar-brand">
          <Logo />
          <button type="button" className="icon-button" aria-label="Close sidebar" title="Close sidebar" onClick={onClose}>
            <svg width="20" height="20" viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
              <rect x="2.5" y="3" width="15" height="14" rx="2" /><path d="M7 3v14m6-10-3 3 3 3" />
            </svg>
          </button>
        </div>
        {projectPicker}
        <button className="new-chat" onClick={() => onOpen(null)}>
          <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true"><path d="M8 3v10M3 8h10" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" /></svg>
          New chat
        </button>
        <a className="research-link" href="/research">
          <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" aria-hidden="true"><path d="M3 12h10M5 10V7m3 3V4m3 6V6" strokeLinecap="round" /></svg>
          Research runs
          <svg className="research-arrow" width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" aria-hidden="true"><path d="M4 12 12 4M5 4h7v7" strokeLinecap="round" strokeLinejoin="round" /></svg>
        </a>
      </div>
      <div className="sidebar-history">
        <h2>Chat history</h2>
        <label className="sidebar-search">
          <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" aria-hidden="true"><circle cx="7" cy="7" r="4" /><path d="m10 10 3 3" strokeLinecap="round" /></svg>
          <input type="search" aria-label="Search chats" placeholder="Search chats" value={query}
                 onChange={(event) => setQuery(event.target.value)} />
        </label>
      </div>
      <nav className="chat-list" aria-label="Chats">
        {!chats.length && <p className="list-empty">Your chats will appear here.</p>}
        {!!chats.length && !visibleChats.length && <p className="list-empty">No matching chats.</p>}
        {group(visibleChats).map(([label, list]) => (
          <section key={label}>
            <h2>{label}</h2>
            <ul>
              {list.map((chat) => (
                <li key={chat.id} className={chat.id === activeId ? "active" : ""}>
                  {renaming === chat.id ? (
                    <form onSubmit={(e) => rename(e, chat.id)}>
                      <input name="title" defaultValue={chat.title} maxLength={200} autoFocus aria-label="Chat name"
                             onBlur={(e) => e.currentTarget.form?.requestSubmit()}
                             onKeyDown={(e) => e.key === "Escape" && setRenaming(null)} />
                    </form>
                  ) : confirming === chat.id ? (
                    <div className="confirm">
                      <span>Delete this chat?</span>
                      <button className="danger" onClick={() => remove(chat.id)}>Delete</button>
                      <button onClick={() => setConfirming(null)}>Keep</button>
                    </div>
                  ) : (
                    <>
                      <button className="chat-link" aria-current={chat.id === activeId ? "page" : undefined}
                              onClick={() => onOpen(chat.id)}>
                        <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" aria-hidden="true"><path d="M3 3h10v7H7l-3 3v-3H3z" strokeLinejoin="round" /></svg>
                        <span>{chat.title}</span>
                      </button>
                      <span className="chat-actions">
                        <button className="icon-button" aria-label={`Rename ${chat.title}`} title="Rename" onClick={() => setRenaming(chat.id)}>
                          <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><path d="M10.5 2.5l3 3L6 13H3v-3z" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinejoin="round" /></svg>
                        </button>
                        <button className="icon-button" aria-label={`Delete ${chat.title}`} title="Delete" onClick={() => setConfirming(chat.id)}>
                          <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><path d="M3 4.5h10M6.5 4.5V3h3v1.5M4.5 4.5l.7 8.5h5.6l.7-8.5" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinejoin="round" /></svg>
                        </button>
                      </span>
                    </>
                  )}
                </li>
              ))}
            </ul>
          </section>
        ))}
      </nav>
      <div className="sidebar-foot">
        <div className="account">
          <span className="avatar" aria-hidden="true">{who.slice(0, 1).toUpperCase()}</span>
          <span className="who">
            <span className="who-name">{me.mode === "local" ? "Local workspace" : who}</span>
            {me.name && <span className="who-email">{me.username}</span>}
          </span>
          {me.mode === "accounts" && <button className="sign-out" onClick={signOut}>Sign out</button>}
        </div>
      </div>
    </aside>
  );
}

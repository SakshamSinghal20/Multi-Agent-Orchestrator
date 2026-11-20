import { Suspense, lazy, useEffect, useState } from "react";
import { FileContent, FileEntry, api, filePath } from "../../lib/api";
import Markdown from "../../components/Markdown";
import { canPreview } from "./previewSetup";

const Preview = lazy(() => import("./Preview"));

const LANGUAGES: Record<string, string> = {
  py: "python", js: "javascript", mjs: "javascript", jsx: "javascript", ts: "typescript", tsx: "typescript",
  html: "xml", xml: "xml", svg: "xml", css: "css", json: "json", go: "go", java: "java", c: "c", h: "c",
  cpp: "cpp", hpp: "cpp", cc: "cpp", rs: "rust", sh: "bash", sql: "sql", yml: "yaml", yaml: "yaml", toml: "ini",
};

function size(bytes: number) {
  return bytes < 1024 ? `${bytes} B` : bytes < 1048576 ? `${(bytes / 1024).toFixed(1)} KB` : `${(bytes / 1048576).toFixed(1)} MB`;
}

/** Shows a file as Markdown when it is Markdown, else as a highlighted code block. */
function asMarkdown(path: string, text: string) {
  const extension = path.split(".").pop()?.toLowerCase() ?? "";
  if (extension === "md") return text;
  const fence = "`".repeat(Math.max(3, ...[...text.matchAll(/`+/g)].map((m) => m[0].length + 1)));
  return `${fence}${LANGUAGES[extension] ?? ""}\n${text}\n${fence}`;
}

type Props = { chatId: string; title: string; files: FileEntry[]; onClose: () => void; onError: (e: unknown) => void };

export default function FilesPanel({ chatId, title, files, onClose, onError }: Props) {
  const [selected, setSelected] = useState<string | null>(null);
  const [file, setFile] = useState<FileContent | null>(null);
  const [previewing, setPreviewing] = useState(false);
  const entry = files.find((f) => f.path === selected);

  useEffect(() => {
    if (!entry) return setFile(null);
    let current = true;
    api<FileContent>(filePath(chatId, entry.path)).then((f) => current && setFile(f)).catch(onError);
    return () => { current = false; };
  }, [chatId, entry?.path, entry?.size, onError]);  // size: reload when the agent changes the open file

  useEffect(() => {
    const close = (e: KeyboardEvent) => e.key === "Escape" && (previewing ? setPreviewing(false) : onClose());
    addEventListener("keydown", close);
    return () => removeEventListener("keydown", close);
  }, [previewing, onClose]);

  return (
    <aside className="files-panel" aria-label="Files">
      <header className="files-head">
        <h2>Files</h2>
        {canPreview(files.map((f) => f.path)) && (
          <button className="panel-action primary" onClick={() => setPreviewing(true)}>Preview</button>
        )}
        <a className="panel-action" href={`/api/v1/chats/${chatId}/workspace.zip`} download>Download</a>
        <button className="icon-button" aria-label="Close files" onClick={onClose}>
          <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true"><path d="M4 4l8 8M12 4l-8 8" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" /></svg>
        </button>
      </header>
      <ul className="file-list">
        {files.map((f) => {
          const slash = f.path.lastIndexOf("/");
          return (
            <li key={f.path}>
              <button aria-current={f.path === selected} onClick={() => setSelected(f.path === selected ? null : f.path)}>
                <span className="file-name">
                  {slash >= 0 && <span className="file-dir">{f.path.slice(0, slash + 1)}</span>}
                  {f.path.slice(slash + 1)}
                </span>
                <span className="file-size">{size(f.size)}</span>
              </button>
            </li>
          );
        })}
      </ul>
      {entry && (
        <section className="file-view" aria-label={entry.path}>
          {!file || file.path !== entry.path
            ? <p className="preview-note">Loading…</p>
            : file.content === null
              ? <p className="preview-note">This is a binary file. Download the workspace to get it.</p>
              : <Markdown text={asMarkdown(file.path, file.content.slice(0, 200_000))} />}
        </section>
      )}
      {previewing && (
        <div className="preview-overlay" role="dialog" aria-modal="true" aria-label={`Preview of ${title}`}>
          <header className="preview-head">
            <h2>Preview</h2>
            <span className="preview-hint">Runs in CodeSandbox's in-browser bundler</span>
            <button className="icon-button" aria-label="Close the preview" onClick={() => setPreviewing(false)}>
              <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true"><path d="M4 4l8 8M12 4l-8 8" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" /></svg>
            </button>
          </header>
          <div className="preview-body">
            <Suspense fallback={<p className="preview-note">Loading the preview…</p>}>
              <Preview chatId={chatId} files={files} />
            </Suspense>
          </div>
        </div>
      )}
    </aside>
  );
}

// The PDFs attached to the open chat, shown above the message box, with the one being read while it uploads.
import { DocumentInfo } from "./api";

export default function Attachments({ documents, uploading, onRemove }: {
  documents: DocumentInfo[]; uploading: string | null; onRemove: (id: string) => void;
}) {
  if (!documents.length && !uploading) return null;
  return (
    <ul className="attachments" aria-label="Attached documents">
      {documents.map((d) => (
        <li key={d.id}>
          <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><path d="M4 1.5h5.5L13 5v9.5H4z M9.5 1.5V5H13" fill="none" stroke="currentColor" strokeWidth="1.3" strokeLinejoin="round" /></svg>
          <span className="attachment-name" title={d.filename}>{d.filename}</span>
          <span className="attachment-pages">{d.pages} {d.pages === 1 ? "page" : "pages"}</span>
          <button type="button" className="icon-button" aria-label={`Remove ${d.filename}`} onClick={() => onRemove(d.id)}>
            <svg width="12" height="12" viewBox="0 0 16 16" aria-hidden="true"><path d="M4 4l8 8M12 4l-8 8" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" /></svg>
          </button>
        </li>
      ))}
      {uploading && (
        <li className="uploading" aria-live="polite">
          <span className="attachment-name">Reading {uploading}…</span>
        </li>
      )}
    </ul>
  );
}

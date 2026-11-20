// What's attached to the open chat, above the message box: PDFs for the Docs agent (removable) and tables for the
// Data agent (opening one shows the spreadsheet analyst), with the file being read while it uploads.
import { DocumentInfo } from "../../lib/api";

/** A saved table's name without the fingerprint the server adds: "sales-3f2a9c1b7d4e.csv" -> "sales.csv". */
export function tableLabel(name: string) {
  return name.replace(/-[0-9a-f]{12}\.csv$/, ".csv");
}

export default function Attachments({ documents, tables, uploading, onRemove, onOpenTable }: {
  documents: DocumentInfo[]; tables: string[]; uploading: string | null; onRemove: (id: string) => void;
  onOpenTable: (name: string) => void;
}) {
  if (!documents.length && !tables.length && !uploading) return null;
  return (
    <ul className="attachments" aria-label="Attached files">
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
      {tables.map((name) => (
        <li key={name} className="table-chip">
          <button type="button" onClick={() => onOpenTable(name)} title="Preview, calculate, chart or export this table">
            <svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true"><path d="M2 3h12v10H2z M2 6.5h12 M2 10h12 M6.5 3v10" fill="none" stroke="currentColor" strokeWidth="1.3" strokeLinejoin="round" /></svg>
            <span className="attachment-name">{tableLabel(name)}</span>
            <span className="attachment-pages">table</span>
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

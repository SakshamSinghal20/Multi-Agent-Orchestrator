import { useEffect, useRef, useState } from "react";
import { api, json } from "../../lib/api";
import "./data-analyst.css";

type Data = { name: string; columns: string[]; preview: string[][]; row_count: number };
type Result = { spec: { operation: string; group: string | null; column: string | null }; skipped: number;
  values: { label: string; value: number }[] };

function download(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function csvCell(value: string) {
  const safe = /^[=+@\-\t\r]/.test(value) ? "'" + value : value;
  return '"' + safe.replaceAll('"', '""') + '"';
}

function Chart({ result }: { result: Result }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const title = [result.spec.operation, result.spec.column, result.spec.group && "by " + result.spec.group].filter(Boolean).join(" ");
  useEffect(() => {
    const el = canvas.current;
    if (!el) return;
    const rows = result.values.slice(0, 12);
    el.width = 800;
    el.height = 70 + rows.length * 35;
    const ctx = el.getContext("2d");
    if (!ctx) return;
    ctx.fillStyle = "#11141a";
    ctx.fillRect(0, 0, el.width, el.height);
    ctx.fillStyle = "#edf0f5";
    ctx.font = "bold 18px sans-serif";
    ctx.fillText(title, 14, 29, 760);
    const low = Math.min(0, ...rows.map(r => r.value));
    const high = Math.max(0, ...rows.map(r => r.value));
    const scale = (n: number) => 205 + ((n - low) / (high - low || 1)) * 440;
    ctx.font = "15px sans-serif";
    rows.forEach((r, i) => {
      const y = 48 + 35 * i;
      ctx.fillStyle = "#d1d6df";
      ctx.fillText(r.label || "(blank)", 14, y + 15, 180);
      ctx.fillRect(Math.min(scale(0), scale(r.value)), y, Math.max(1, Math.abs(scale(r.value) - scale(0))), 20);
      ctx.fillText(String(r.value), 665, y + 15, 125);
    });
  }, [result, title]);
  function exportRows() {
    const header = [result.spec.group || "Group", title].map(csvCell).join(",");
    const records = result.values.map(r => csvCell(r.label) + "," + r.value);
    download(new Blob([[header, ...records].join("\r\n")], { type: "text/csv;charset=utf-8" }), "summary.csv");
  }
  return <section aria-label="Calculated results"><h3>{title}</h3>
    <p>{result.values.length} groups · {result.skipped} nonnumeric rows skipped. Chart shows the first {Math.min(12, result.values.length)} groups.</p>
    <canvas ref={canvas} aria-label={title} role="img" />
    <details><summary>View calculated values</summary><div className="dataset-scroll"><table><tbody>
      {result.values.map(r => <tr key={r.label}><th>{r.label || "(blank)"}</th><td>{r.value}</td></tr>)}
    </tbody></table></div></details>
    <button type="button" onClick={exportRows}>Download grouped CSV</button>
    <button type="button" onClick={() => canvas.current?.toBlob(blob => blob && download(blob, "chart.png"))}>Download chart</button>
  </section>;
}

export default function DataAnalyst({ chatId, initial, onClose, onUpload }: {
  chatId: string; initial?: string; onClose: () => void; onUpload: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [names, setNames] = useState<string[]>([]);
  const [data, setData] = useState<Data | null>(null);
  const [sheet, setSheet] = useState("");
  const [operation, setOperation] = useState("count");
  const [group, setGroup] = useState("");
  const [column, setColumn] = useState("");
  const [question, setQuestion] = useState("");
  const [result, setResult] = useState<Result | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(true);
  const base = "/chats/" + chatId + "/datasets";
  useEffect(() => {
    dialog.current?.showModal();
    const controller = new AbortController();
    (async () => {
      const list = await api<string[]>(base, {signal: controller.signal});
      setNames(list);
      const first = initial && list.includes(initial) ? initial : list[0];
      if (first) select(await api<Data>(base + "/" + encodeURIComponent(first), {signal: controller.signal}));
    })().catch(e => { if (!controller.signal.aborted) setError(String(e.message)); })
      .finally(() => { if (!controller.signal.aborted) setBusy(false); });
    return () => controller.abort();
  }, [base, initial]);
  function select(next: Data) {
    setData(next); setGroup(""); setColumn(next.columns[0]); setResult(null);
  }
  async function perform(action: () => Promise<void>) {
    setBusy(true); setError("");
    try { await action(); } catch (e) { setError(e instanceof Error ? e.message : "Request failed."); }
    finally { setBusy(false); }
  }
  async function upload(file: File) {
    const query = new URLSearchParams({filename: file.name, sheet});
    const next = await api<Data>(base + "?" + query, {method: "POST", body: file});
    select(next); setNames(list => Array.from(new Set([...list, next.name]))); onUpload();
  }
  function calculate(useQuestion: boolean) {
    if (!data) return;
    void perform(async () => {
      setResult(null);
      const args = useQuestion ? {question} : {operation, group: group || null, column: operation === "count" ? null : column};
      setResult(await api<Result>(base + "/" + encodeURIComponent(data.name) + (useQuestion ? "/ask" : "/summary"), json("POST", args)));
    });
  }
  return <dialog className="data-analyst" ref={dialog} onCancel={onClose} aria-labelledby="data-title">
    <header><h2 id="data-title">Spreadsheet analyst</h2><button onClick={onClose} aria-label="Close spreadsheet analyst">Close</button></header>
    <fieldset disabled={busy}>
      <label>Excel worksheet (optional)<input value={sheet} onChange={e => setSheet(e.target.value)} placeholder="First worksheet by default" /></label>
      <label>Upload CSV or Excel<input type="file" accept=".csv,.xlsx" onChange={e => { const file = e.target.files?.[0]; e.target.value = ""; if (file) void perform(() => upload(file)); }} /></label>
      {names.length > 0 && <label>Dataset<select aria-label="Dataset" value={data?.name || ""} onChange={e => {const name = e.target.value; void perform(async () => select(await api<Data>(base + "/" + encodeURIComponent(name))));}}>
        {names.map(name => <option key={name}>{name}</option>)}</select></label>}
      {data && <><p>{data.row_count} rows · preview of the first {data.preview.length}</p>
        <div className="dataset-scroll"><table><thead><tr>{data.columns.map(c => <th key={c}>{c}</th>)}</tr></thead><tbody>
          {data.preview.map((r, i) => <tr key={i}>{r.map((v, j) => <td key={j}>{v}</td>)}</tr>)}</tbody></table></div>
        <form onSubmit={e => {e.preventDefault(); calculate(true);}}><label>Ask about this data<input value={question} onChange={e => setQuestion(e.target.value)} placeholder="Which branch has the highest median package?" /></label>
        <button disabled={!question.trim()}>Analyze question</button></form>
        <div className="dataset-fields"><label>Calculation<select aria-label="Calculation" value={operation} onChange={e => setOperation(e.target.value)}>
          {["count","median","mean","sum","min","max"].map(v => <option key={v}>{v}</option>)}</select></label>
        {operation !== "count" && <label>Value<select aria-label="Value" value={column} onChange={e => setColumn(e.target.value)}>{data.columns.map(c => <option key={c}>{c}</option>)}</select></label>}
        <label>Group by<select aria-label="Group by" value={group} onChange={e => setGroup(e.target.value)}><option value="">All rows</option>{data.columns.map(c => <option key={c}>{c}</option>)}</select></label></div>
        <button onClick={() => calculate(false)}>Calculate</button>
      </>}
    </fieldset>
    {busy && <p role="status">Working…</p>}{error && <p role="alert">{error}</p>}{result && <Chart result={result} />}
  </dialog>;
}

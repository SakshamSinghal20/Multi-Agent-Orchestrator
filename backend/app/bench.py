"""Benchmarks each assistant agent on a fixed test set and writes one JSON line per item to docs/benchmarks/results/.

    python -m app.bench --agent router            # run (resumes: items already saved are skipped)
    python -m app.bench --agent code --limit 3    # a quick trial
    python -m app.bench --report                  # summary.json + a Markdown table, from saved results only

Agents run in-process through their own reply() (the code the API calls), so each item's tokens come from LangChain's
usage callback. Deep goes through the real API and worker (--base-url, signing in as BENCH_EMAIL / BENCH_PASSWORD).
Shopping uses app.evaluate. Items are paced to
stay under the free tier's tokens-per-minute; a daily-limit error stops the run (exit 3) so a new key can be set.
"""
import argparse
import csv
import hashlib
import io
import json
import math
import re
import statistics
import sys
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Literal

from langchain_core.callbacks import get_usage_metadata_callback
from langchain_core.messages import AIMessage, HumanMessage
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parents[2]
EVALS = ROOT / "backend" / "evals" / "agents"
OUT = ROOT / "docs" / "benchmarks" / "results"
TPM = 6_500  # tokens per rolling minute for the one Groq model, under its 8k free-tier limit
CITE = re.compile(r"\[(\d{1,2})\]|【(\d{1,2})(?:†[^】]*)?】")


class QuotaExhausted(Exception):
    pass


# --- scoring helpers (tested in tests/test_bench.py) ---

def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float] | None:
    """95% confidence interval for a proportion k/n."""
    if not n:
        return None
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return round(max(0.0, centre - half), 4), round(min(1.0, centre + half), 4)


def percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    values = sorted(values)
    k = (len(values) - 1) * q
    lo, hi = math.floor(k), math.ceil(k)
    return round(values[lo] + (values[hi] - values[lo]) * (k - lo), 3)


def close(a: float, b: float, rel: float = 1e-5) -> bool:
    return math.isclose(a, b, rel_tol=rel, abs_tol=1e-9)


def mmlu_letter(text: str) -> str | None:
    """The chosen option letter, from MMLU-Pro's 'the answer is (X)' convention or a bolded/standalone letter."""
    for pattern in (r"answer(?: is)?[\s:*]*\(?([A-J])\b", r"\*\*\(?([A-J])\)?[.)]?\*\*", r"^\(?([A-J])\)?[.)]?\s*$"):
        found = re.findall(pattern, text, re.I | re.M)
        if found:
            return found[-1].upper()
    return None


def table_values(markdown: str) -> dict[str, float]:
    """The label -> value rows of the Data agent's Markdown table."""
    values = {}
    for label, value in re.findall(r"^\|\s*(.+?)\s*\|\s*(-?[\d.e+]+)\s*\|\s*$", markdown, re.M):
        try:
            values[label.replace(r"\|", "|")] = float(value)
        except ValueError:
            pass
    return values


def error_kind(text: str) -> str:
    t = text.lower()
    if "per day" in t or "tpd" in t or "rpd" in t:
        return "quota"
    if "413" in t or "too large" in t:
        return "too_large"
    if "429" in t or "rate limit" in t or "rate-limit" in t or "model is unavailable" in t:
        return "rate_limit"
    return "other"


# --- running an item ---

tokens_log: deque = deque()


def pace():
    while sum(n for t, n in tokens_log if t > time.time() - 60) > TPM:
        time.sleep(2)


def collect(reply):
    """Runs an agent reply to the end: text, sources, tool steps and seconds to the first token."""
    from app.assistant.base import Event
    started, first, text, sources, steps = time.time(), None, [], [], []
    for item in reply:
        if isinstance(item, Event):
            if item.name == "sources":
                sources = item.data["sources"]
            elif item.name == "activity":
                steps.append(item.data)
        else:
            first = first or time.time() - started
            text.append(item[1])
    return "".join(text), sources, steps, first


def measured(fn):
    """fn() with its seconds, token usage per model and any error, retried twice after a per-minute rate limit."""
    for attempt in range(3):
        pace()
        started = time.time()
        with get_usage_metadata_callback() as usage:
            try:
                result, error = fn(), None
            except Exception as exc:
                # llm.RateLimited wraps Groq's error; its cause says whether the limit is per minute or per day.
                cause = f" (cause: {str(exc.__cause__)[:300]})" if exc.__cause__ else ""
                result, error = None, f"{type(exc).__name__}: {str(exc)[:300]}{cause}"
        seconds = round(time.time() - started, 2)
        total = sum(u.get("total_tokens", 0) for u in usage.usage_metadata.values())
        tokens_log.append((time.time(), total))
        if error and error_kind(error) == "quota":
            raise QuotaExhausted(error)
        if not (error and error_kind(error) == "rate_limit") or attempt == 2:
            return result, {"seconds": seconds, "attempts": attempt + 1, "error": error,
                            "error_kind": error_kind(error) if error else None,
                            "usage": usage.usage_metadata, "tokens": total}
        time.sleep(60)


class Grade(BaseModel):
    grade: Literal["A", "B", "C"]


def judge(question: str, target: str, predicted: str) -> str:
    """SimpleQA's official grader prompt: CORRECT / INCORRECT / NOT_ATTEMPTED."""
    from app.llm import ask_llm
    prompt = (EVALS / "simpleqa_grader.txt").read_text()
    filled = prompt.replace("{question}", question).replace("{target}", target).replace("{predicted_answer}", predicted[:6000])
    grade = ask_llm(Grade, "You are a strict grader. Follow the instructions exactly.", filled).grade
    return {"A": "correct", "B": "incorrect", "C": "not_attempted"}[grade]


def cited(text: str, sources: list[dict]) -> list[dict]:
    numbers = {int(a or b) for a, b in CITE.findall(text)}
    return [sources[n - 1] for n in sorted(numbers) if 1 <= n <= len(sources)]


# --- fixtures: chats with the benchmark PDFs and tables attached ---

def state() -> dict:
    path = OUT / "state.json"
    return json.loads(path.read_text()) if path.exists() else {}


def save_state(data: dict):
    (OUT / "state.json").write_text(json.dumps(data, indent=2))


def new_chat(title: str) -> uuid.UUID:
    from app.db import Chat, SessionLocal
    with SessionLocal() as db:
        chat = Chat(owner="local", title=title)
        db.add(chat)
        db.commit()
        return chat.id


def fixture(name: str) -> uuid.UUID:
    data = state()
    if name in data:
        return uuid.UUID(data[name])
    chat_id = new_chat(f"benchmark {name}")
    if name == "docs":
        from app.assistant import documents
        for pdf in sorted((EVALS / "docs").glob("*.pdf")):
            documents.add(chat_id, pdf.name, pdf.read_bytes())
    elif name == "tables":
        from app.assistant import datasets
        from app.assistant.workspace import Workspace
        for path in sorted((EVALS / "data").glob("*.csv")):
            rows = datasets.read_upload(path.name, path.read_bytes(), "")
            out = io.StringIO(newline="")
            csv.writer(out).writerows(rows)
            content = out.getvalue()
            Workspace(chat_id).write(f"datasets/{path.stem}-{hashlib.sha256(content.encode()).hexdigest()[:12]}.csv", content)
    data[name] = str(chat_id)
    save_state(data)
    return chat_id


# --- one function per agent: item -> saved fields ---

def run_router(item):
    from app.assistant import registry
    chat_id = {"docs": fixture("docs"), "tables": fixture("tables")}.get(item["context"])
    history = [HumanMessage(t) if r == "human" else AIMessage(t) for r, t in item.get("history", [])]
    got, m = measured(lambda: registry.route(item["message"], "auto", history, item.get("previous"), chat_id))
    # route() swallows a failed model call and answers "chat"; no tokens used means that happened.
    router_failed = not m["usage"]
    return {**m, "got": got, "label": item["label"], "correct": got == item["label"], "router_failed": router_failed}


def run_chat(item):
    from app.assistant import chat_agent
    letters = "ABCDEFGHIJ"
    options = "\n".join(f"{letters[i]}. {o}" for i, o in enumerate(item["options"]))
    prompt = (f"The following is a multiple choice question about {item['category']}. Think step by step and then "
              f"finish your answer with \"the answer is (X)\" where X is the correct letter choice.\n\n"
              f"Question: {item['question']}\nOptions:\n{options}")
    out, m = measured(lambda: collect(chat_agent.reply([], prompt)))
    text, _, _, ttft = out or ("", [], [], None)
    got = mmlu_letter(text)
    return {**m, "ttft": ttft, "answer": text[-1500:], "got": got, "gold": item["answer"], "correct": got == item["answer"]}


def run_search(item):
    from app.assistant import search_agent
    out, m = measured(lambda: collect(search_agent.reply([], item["question"])))
    text, sources, _, ttft = out or ("", [], [], None)
    grade, gm = (None, {})
    if text:
        grade, gm = measured(lambda: judge(item["question"], item["answer"], text))
    numbers = {int(a or b) for a, b in CITE.findall(text)}
    return {**m, "ttft": ttft, "answer": text[:3000], "gold": item["answer"], "grade": grade,
            "judge_tokens": gm.get("tokens"), "judge_model": list(gm.get("usage") or {}), "sources": len(sources), "citations": sorted(numbers),
            "citations_out_of_range": [n for n in numbers if not 1 <= n <= len(sources)],
            "correct": grade == "correct"}


def run_docs(item):
    from app.assistant import document_agent
    chat_id = fixture("docs")
    found = document_agent.find_passages([], item["question"], chat_id)
    retrieved = [(d.filename, c.page) for d, c in found]
    hit = any(f == item["doc"] and p in item["pages"] for f, p in retrieved)
    out, m = measured(lambda: collect(document_agent.reply([], item["question"], chat_id)))
    text, sources, _, ttft = out or ("", [], [], None)
    grade, gm = (None, {})
    if text:
        grade, gm = measured(lambda: judge(item["question"], item["answer"], text))
    pages = [(s["title"], int(s["detail"].split()[-1])) for s in cited(text, sources)]
    return {**m, "ttft": ttft, "answer": text[:2000], "gold": item["answer"], "grade": grade,
            "judge_tokens": gm.get("tokens"), "judge_model": list(gm.get("usage") or {}), "retrieved": retrieved, "retrieval_hit": hit,
            "cited_pages": pages, "citation_correct": any(f == item["doc"] and p in item["pages"] for f, p in pages),
            "correct": grade == "correct"}


def run_data(item):
    from app.assistant import datasets
    from app.assistant.base import ReplyError
    chat_id = fixture("tables")

    def go():
        try:
            return collect(datasets.reply([], item["question"], chat_id)), None
        except ReplyError as exc:
            return ("", [], [], None), str(exc)
    out, m = measured(go)
    (text, _, _, ttft), declined = out or (("", [], [], None), None)
    if declined and "model is unavailable" in declined:
        m.update(error=declined, error_kind="rate_limit")
        declined = None
    values = table_values(text)
    row = {**m, "answer": text[:2000], "declined": declined, "values": values}
    if item["expect"] == "decline":
        row["correct"] = bool(declined) and not values
        return row
    truth = item["truth"]
    exact = set(values) == set(truth) and all(close(values[k], truth[k]) for k in truth)
    rounded = exact and any(not close(values[k], truth[k], 1e-12) for k in truth)
    return {**row, "truth": truth, "correct": exact, "display_rounded": rounded,
            "asked_which_table": "Which table should I use" in text}


GRADER = r'''
import copy, json, math, sys
sys.setrecursionlimit(100000)
ns = {}
exec(open("_ref.py").read(), ns)
ref = ns[ENTRY]
import solution
cand = getattr(solution, ENTRY)
def same(a, b):
    if isinstance(a, float) or isinstance(b, float):
        try:
            return math.isclose(float(a), float(b), rel_tol=1e-6, abs_tol=max(ATOL, 1e-9))
        except (TypeError, ValueError):
            return False
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    return a == b
passed, failure = 0, None
inputs = json.load(open("_inputs.json"))
for args in inputs:
    try:
        expected = ref(*copy.deepcopy(args))
        got = cand(*copy.deepcopy(args))
        ok = same(got, expected)
    except Exception as e:
        ok, got = False, repr(e)
    passed += ok
    if not ok and failure is None:
        failure = repr(args)[:200] + " -> " + repr(got)[:200]
print(json.dumps({"passed": passed, "total": len(inputs), "failure": failure}))
'''


def run_code(item):
    from app.assistant import code_agent
    from app.assistant.workspace import Workspace
    chat_id = new_chat(f"benchmark {item['id']}")
    prompt = ("Write this Python function in solution.py, keeping the exact name and signature. Make it correct for "
              f"every input the docstring allows, then test it with a few examples.\n\n```python\n{item['prompt']}```")
    out, m = measured(lambda: collect(code_agent.reply([], prompt, chat_id)))
    text, _, steps, ttft = out or ("", [], [], None)
    workspace = Workspace(chat_id)
    graded = {"passed": 0, "total": len(item["inputs"]), "failure": "no solution.py"}
    if any(f["path"] == "solution.py" for f in workspace.files()):
        workspace.write("_ref.py", item["prompt"] + item["canonical_solution"])
        workspace.write("_inputs.json", json.dumps(item["inputs"]))
        workspace.write("_grade.py", f"ENTRY = {item['entry_point']!r}\nATOL = {float(item['atol'] or 0)!r}\n" + GRADER)
        code, output = workspace.run("python3 _grade.py")
        try:
            graded = json.loads(output.strip().splitlines()[-1])
        except (ValueError, IndexError):
            graded = {"passed": 0, "total": len(item["inputs"]), "failure": f"grader exit {code}: {output[-300:]}"}
    runs = [s for s in steps if s["tool"] == "run_command"]
    last_ok = bool(runs) and runs[-1]["ok"]
    workspace.delete()
    correct = graded["total"] > 0 and graded["passed"] == graded["total"]
    return {**m, "ttft": ttft, "answer": text[:1500], "tool_calls": len(steps), "runs": len(runs),
            "last_run_ok": last_ok, "claimed_but_failed": last_ok and not correct, **graded, "correct": correct}


def run_deep(item, base_url):
    """FRAMES through the API and worker: create, confirm the plan, wait, grade the posted answer."""
    import os
    import httpx
    http = httpx.Client(base_url=base_url, headers={"Origin": base_url}, timeout=60)
    login = {"username": os.environ["BENCH_EMAIL"], "password": os.environ["BENCH_PASSWORD"]}  # an account on base_url
    assert http.post("/api/v1/auth/login", json=login).status_code == 200
    chat = http.post("/api/v1/chats", json={}).json()["id"]
    started = time.time()
    with http.stream("POST", f"/api/v1/chats/{chat}/messages", json={"content": item["question"], "agent": "deep"}) as r:
        lines = [l for l in r.iter_lines() if l.startswith("data: ")]
    run_id = json.loads(lines[-1][6:])["message"].get("run_id")
    status, plan, confirmed = None, None, False
    while time.time() - started < 1500:
        run = http.get(f"/api/v1/runs/{run_id}").json()
        status = run["status"]
        if status == "PLAN_READY" and not confirmed:
            plan = http.get(f"/api/v1/runs/{run_id}/plan").json()
            http.post(f"/api/v1/runs/{run_id}/decision", json={"decision": "confirm", "expected_version": run["state_version"]})
            confirmed = True
        if status in {"COMPLETED", "EXECUTION_FAILED", "PLANNING_FAILED", "REJECTED", "ABORTED", "AWAITING_APPROVAL"}:
            break
        time.sleep(4)
    seconds = round(time.time() - started, 1)
    message = next(m for m in http.get(f"/api/v1/chats/{chat}").json()["messages"] if m.get("run_id") == run_id)
    error = run.get("error")
    if error and error_kind(error) == "quota":
        raise QuotaExhausted(error)
    metrics = http.get(f"/api/v1/runs/{run_id}/metrics").json()
    grade, gm = (None, {})
    if status == "COMPLETED" and message["content"]:
        grade, gm = measured(lambda: judge(item["question"], item["answer"], message["content"]))
    steps = [s["tool"] for s in (plan or {}).get("steps", [])]
    return {"seconds": seconds, "status": status, "error": error, "error_kind": error_kind(error) if error else None,
            "run_id": run_id, "plan_steps": steps, "answer": message["content"][:3000], "gold": item["answer"],
            "grade": grade, "judge_tokens": gm.get("tokens"), "judge_model": list(gm.get("usage") or {}), "llm_calls": metrics.get("operations", {}).get("llm", {}).get("calls"),
            "model_calls": {k: v for k, v in metrics.get("operations", {}).items() if k.startswith("model.")},
            "correct": grade == "correct"}


AGENTS = {"router": ("router.jsonl", run_router), "chat": ("mmlu_pro.jsonl", run_chat),
          "search": ("simpleqa.jsonl", run_search), "docs": ("docs.jsonl", run_docs),
          "data": ("data.jsonl", run_data), "code": ("humaneval_plus.jsonl", run_code),
          "deep": ("frames.jsonl", run_deep)}


def run(agent: str, limit: int | None, base_url: str):
    dataset, fn = AGENTS[agent]
    items = [json.loads(l) for l in (EVALS / dataset).read_text().splitlines() if l.strip()][:limit]
    path = OUT / f"{agent}.jsonl"
    done = {json.loads(l)["id"] for l in path.read_text().splitlines()} if path.exists() else set()
    for index, item in enumerate(items, 1):
        if item["id"] in done:
            continue
        try:
            row = fn(item, base_url) if agent == "deep" else fn(item)
        except QuotaExhausted as exc:
            print(f"\nDAILY LIMIT REACHED at {item['id']}: {exc}\nSet a new GROQ_API_KEY and run the same command again.")
            sys.exit(3)
        row = {"id": item["id"], **row}
        with path.open("a") as f:
            f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
        print(f"[{agent} {index}/{len(items)}] {item['id']} correct={row.get('correct')} {row.get('seconds')}s "
              f"tokens={row.get('tokens')} err={row.get('error_kind')}", flush=True)


# --- the summary the reports quote ---

def summarize(agent: str, rows: list[dict]) -> dict:
    scored = [r for r in rows if r.get("error_kind") not in ("quota",)]
    infra = [r for r in scored if r.get("error_kind") in ("rate_limit", "too_large", "other") and not r.get("correct")]
    k = sum(bool(r.get("correct")) for r in scored)
    def share(key, pool=scored):
        hits = sum(bool(r.get(key)) for r in pool)
        return {"k": hits, "n": len(pool), "rate": round(hits / len(pool), 4) if pool else None, "ci95": wilson(hits, len(pool))}
    models = {}
    for r in scored:
        for name in (r.get("usage") or {}):
            models[name] = models.get(name, 0) + 1
    tok = [r["tokens"] for r in scored if r.get("tokens")]
    out = {"agent": agent, "n": len(scored), "accuracy": share("correct"),
           "accuracy_excluding_infra_failures": share("correct", [r for r in scored if r not in infra]),
           "infra_failures": {"n": len(infra), "by_kind": {kind: sum(r.get("error_kind") == kind for r in infra)
                                                            for kind in ("rate_limit", "too_large", "other")}},
           "latency_s": {"p50": percentile([r["seconds"] for r in scored if r.get("seconds")], .5),
                         "p95": percentile([r["seconds"] for r in scored if r.get("seconds")], .95)},
           "ttft_s": {"p50": percentile([r["ttft"] for r in scored if r.get("ttft")], .5),
                      "p95": percentile([r["ttft"] for r in scored if r.get("ttft")], .95)},
           "tokens_per_item": {"mean": round(statistics.mean(tok)) if tok else None, "p95": percentile(tok, .95)},
           "items_by_model": models,
           "retried_after_rate_limit": sum(r.get("attempts", 1) > 1 for r in scored)}
    if agent in ("chat", "search", "docs", "code", "deep"):
        out["empty_answer"] = share("empty", [{**r, "empty": not (r.get("answer") or "").strip()} for r in scored])
    if agent == "router":
        out["router_call_failed"] = share("router_failed")
        confusion = {}
        for r in scored:
            confusion.setdefault(r["label"], {}).setdefault(r["got"], 0)
            confusion[r["label"]][r["got"]] += 1
        out["confusion"] = confusion
    if agent == "search":
        out["grades"] = {g: sum(r.get("grade") == g for r in scored) for g in ("correct", "incorrect", "not_attempted", None)}
        attempted = [r for r in scored if r.get("grade") in ("correct", "incorrect")]
        out["correct_given_attempted"] = share("correct", attempted)
        out["citation_out_of_range"] = share("citations_out_of_range")
        out["no_citation"] = {"n": sum(not r.get("citations") for r in scored if r.get("answer"))}
    if agent == "docs":
        out["retrieval_recall_at_6"] = share("retrieval_hit")
        out["citation_correct"] = share("citation_correct")
        out["grades"] = {g: sum(r.get("grade") == g for r in scored) for g in ("correct", "incorrect", "not_attempted", None)}
    if agent == "data":
        answer = [r for r in scored if "truth" in r]
        decline = [r for r in scored if "truth" not in r]
        out["answerable_accuracy"] = share("correct", answer)
        out["decline_accuracy"] = share("correct", decline)
        out["display_rounded"] = share("display_rounded", answer)
        out["asked_which_table"] = share("asked_which_table", answer)
    if agent == "code":
        out["claimed_but_failed"] = share("claimed_but_failed")
        out["test_pass_rate"] = round(sum(r.get("passed", 0) for r in scored) / max(1, sum(r.get("total", 0) for r in scored)), 4)
        out["tool_calls_mean"] = round(statistics.mean([r["tool_calls"] for r in scored if "tool_calls" in r]), 2) if scored else None
    if agent == "chat":
        out["unparsed_answer"] = {"n": sum(r.get("got") is None for r in scored)}
    if agent == "deep":
        out["status"] = {s: sum(r.get("status") == s for r in scored) for s in {r.get("status") for r in scored}}
        out["grades"] = {g: sum(r.get("grade") == g for r in scored) for g in ("correct", "incorrect", "not_attempted", None)}
        out["plan_steps_mean"] = round(statistics.mean([len(r["plan_steps"]) for r in scored if r.get("plan_steps")]), 2) if scored else None
    return out


def report():
    summary = {}
    for agent in AGENTS:
        path = OUT / f"{agent}.jsonl"
        if path.exists():
            summary[agent] = summarize(agent, [json.loads(l) for l in path.read_text().splitlines() if l.strip()])
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2))
    print("| Agent | n | Accuracy | 95% CI | p50 s | p95 s | Tokens/item | Infra failures |\n|---|---|---|---|---|---|---|---|")
    for a, s in summary.items():
        acc = s["accuracy"]
        print(f"| {a} | {s['n']} | {acc['rate']:.1%} | {acc['ci95']} | {s['latency_s']['p50']} | {s['latency_s']['p95']} | "
              f"{s['tokens_per_item']['mean']} | {s['infra_failures']['n']} |")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--agent", choices=AGENTS)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--report", action="store_true")
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    if args.report:
        report()
    elif args.agent:
        run(args.agent, args.limit, args.base_url)
    else:
        parser.error("give --agent or --report")


if __name__ == "__main__":
    main()

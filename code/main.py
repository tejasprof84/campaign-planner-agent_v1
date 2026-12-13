"""Entry point.

  python code/main.py                 # model-as-planner (Gemini) + deterministic verifier; needs GEMINI_API_KEY
  python code/main.py --mode det      # deterministic planner only (no model calls)
  python code/main.py --limit 20      # smoke test on the first 20 requests

Writes output.csv (repo root), per-case traces in code/traces/, per-case checkpoints in
code/runs/checkpoints/ (completed cases are skipped on restart) and code/runs/run_summary.json.
If a model call fails after retries the deterministic plan is used and the case is marked fallback.
"""
import argparse, csv, json, os, sys, time, threading
from concurrent.futures import ThreadPoolExecutor, as_completed
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from agent.data import Data, load_requests, DATASET, ROOT
from agent.planner import plan

HERE = os.path.dirname(os.path.abspath(__file__))
COLS = ["case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
        "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale"]
DUMP = dict(ensure_ascii=False, default=lambda o: sorted(o) if isinstance(o, set) else str(o))


def write_csv(rows, out_path):
    with open(out_path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(COLS)
        for row in rows:
            w.writerow([json.dumps(row[c], ensure_ascii=False, separators=(",", ":")) if c.endswith("_json") else row[c] for c in COLS])


def run_model_case(data, r, ckdir):
    from agent.llm_planner import plan_with_model
    from agent.llm import QuotaExhausted
    t0 = time.time()
    try:
        row, ctx, out, meta, repairs = plan_with_model(data, r)
        rec = {"case_id": r["case_id"], "mode": "model", "row": row, "model_output": out, "meta": meta,
               "repairs": repairs, "multimodal": ctx.get("multimodal"), "steps": ctx["trace"].steps}
    except Exception as e:  # never let one case kill the run
        row, tr = plan(data, r)
        rec = {"case_id": r["case_id"], "mode": "fallback", "row": row, "error": f"{type(e).__name__}: {str(e)[:300]}",
               "quota": isinstance(e, QuotaExhausted), "repairs": [], "steps": tr.steps}
    rec["seconds"] = round(time.time() - t0, 1)
    if rec["mode"] == "model":
        with open(os.path.join(ckdir, f"{r['case_id']}.json"), "w", encoding="utf-8", newline="\n") as f:
            json.dump(rec, f, indent=1, **DUMP)
    return rec


def run(req_path, out_path, trace_dir, mode, limit, workers):
    data = Data()
    reqs = load_requests(req_path)[: limit or None]
    os.makedirs(trace_dir, exist_ok=True)
    ckdir = os.path.join(HERE, "runs", "checkpoints")
    os.makedirs(ckdir, exist_ok=True)
    recs, t0, lock = {}, time.time(), threading.Lock()
    if mode == "det":
        for r in reqs:
            row, tr = plan(data, r)
            recs[r["case_id"]] = {"case_id": r["case_id"], "mode": "det", "row": row, "repairs": [], "steps": tr.steps}
    else:
        todo = []
        for r in reqs:
            p = os.path.join(ckdir, f"{r['case_id']}.json")
            if os.path.exists(p):
                recs[r["case_id"]] = json.load(open(p, encoding="utf-8"))
            else:
                todo.append(r)
        print(f"{len(recs)} checkpointed, {len(todo)} to run with {workers} workers", flush=True)
        done = 0
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = {ex.submit(run_model_case, data, r, ckdir): r for r in todo}
            for fu in as_completed(futs):
                rec = fu.result()
                with lock:
                    recs[rec["case_id"]] = rec
                    done += 1
                    if done % 10 == 0 or rec["mode"] == "fallback":
                        print(f"[{done}/{len(todo)}] {rec['case_id']} {rec['mode']} {rec.get('error', '')[:120]} "
                              f"{time.time()-t0:.0f}s", flush=True)
    rows = [recs[r["case_id"]]["row"] for r in reqs]
    for r in reqs:
        rec = recs[r["case_id"]]
        with open(os.path.join(trace_dir, f"{r['case_id']}.json"), "w", encoding="utf-8", newline="\n") as f:
            json.dump({"case_id": r["case_id"], "request": r, "mode": rec["mode"], "model_meta": rec.get("meta"),
                       "repairs": rec.get("repairs"), "fallback_error": rec.get("error"), "steps": rec.get("steps"),
                       "model_output": rec.get("model_output"), "output": rec["row"]}, f, indent=1, **DUMP)
    write_csv(rows, out_path)
    summary = {"requests": len(reqs), "mode": mode,
               "model_cases": sum(recs[r["case_id"]]["mode"] == "model" for r in reqs),
               "fallback_cases": [r["case_id"] for r in reqs if recs[r["case_id"]]["mode"] == "fallback"],
               "calls": [recs[r["case_id"]].get("meta") for r in reqs if recs[r["case_id"]].get("meta")]
                        + [recs[r["case_id"]]["rewrite_meta"] for r in reqs if recs[r["case_id"]].get("rewrite_meta")],
               "multimodal_calls": [dict(recs[r["case_id"]]["multimodal"]["_meta"], case_id=r["case_id"]) for r in reqs
                                    if isinstance(recs[r["case_id"]].get("multimodal"), dict) and recs[r["case_id"]]["multimodal"].get("_meta")],
               "repairs": {r["case_id"]: recs[r["case_id"]].get("repairs") for r in reqs if recs[r["case_id"]].get("repairs")}}
    if mode != "det":
        with open(os.path.join(HERE, "runs", "run_summary.json"), "w", encoding="utf-8", newline="\n") as f:
            json.dump(summary, f, indent=1, **DUMP)
    print(f"wrote {len(rows)} plans to {out_path} in {time.time()-t0:.1f}s; model={summary['model_cases']} "
          f"fallback={len(summary['fallback_cases'])}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--requests", default=os.path.join(DATASET, "marketing_requests.csv"))
    ap.add_argument("--out", default=os.path.join(ROOT, "output.csv"))
    ap.add_argument("--traces", default=os.path.join(HERE, "traces"))
    ap.add_argument("--mode", choices=["model", "det"], default="model")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=int(os.environ.get("AGENT_CONCURRENCY", "8")))
    a = ap.parse_args()
    run(a.requests, a.out, a.traces, a.mode, a.limit, a.workers)

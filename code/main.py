"""Entry point: python code/main.py [--requests PATH] [--out PATH]

Generates output.csv (repo root) and per-case agent traces in code/traces/.
Fully deterministic: no model calls at run time (see README / usage_report.md).
"""
import argparse, csv, json, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from agent.data import Data, load_requests, DATASET, ROOT
from agent.planner import plan

COLS = ["case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
        "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale"]


def run(req_path, out_path, trace_dir):
    data = Data()
    reqs = load_requests(req_path)
    os.makedirs(trace_dir, exist_ok=True)
    rows, t0 = [], time.time()
    for r in reqs:
        row, tr = plan(data, r)
        rows.append(row)
        with open(os.path.join(trace_dir, f"{r['case_id']}.json"), "w", encoding="utf-8", newline="\n") as f:
            json.dump({"case_id": r["case_id"], "request": r, "steps": tr.steps, "output": row}, f, ensure_ascii=False, indent=1, default=lambda o: sorted(o) if isinstance(o, set) else str(o))
    with open(out_path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(COLS)
        for row in rows:
            w.writerow([json.dumps(row[c], ensure_ascii=False, separators=(",", ":")) if c.endswith("_json") else row[c] for c in COLS])
    print(f"wrote {len(rows)} plans to {out_path} in {time.time()-t0:.1f}s; traces in {trace_dir}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--requests", default=os.path.join(DATASET, "marketing_requests.csv"))
    ap.add_argument("--out", default=os.path.join(ROOT, "output.csv"))
    ap.add_argument("--traces", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "traces"))
    a = ap.parse_args()
    run(a.requests, a.out, a.traces)

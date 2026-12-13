"""Post-pass over checkpoints: for model plans whose booking the verifier changed, ask the model to rewrite the
rationale for the verified booking (one extra call per such case). Idempotent; safe to re-run."""
import json, glob, os, sys
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from agent.data import load_requests, DATASET
from agent.llm_planner import rewrite_rationale, HARD

HERE = os.path.dirname(os.path.abspath(__file__))
reqs = {r["case_id"]: r for r in load_requests(os.path.join(DATASET, "marketing_requests.csv"))}


def fix(p):
    rec = json.load(open(p, encoding="utf-8"))
    if rec.get("rewrite_meta") or not ({r["rule"] for r in rec["repairs"]} & HARD):
        return None
    try:
        rat, meta = rewrite_rationale(reqs[rec["case_id"]], rec["model_output"], rec["row"], rec["repairs"])
    except Exception as e:
        return f"{rec['case_id']} rewrite failed: {str(e)[:100]}"
    funded = [a["ad_variant_id"] for a in rec["row"]["allocations_json"]]
    if any(f not in rat for f in funded):   # keep the verifier note if the rewrite does not name the booking
        return f"{rec['case_id']} rewrite rejected (does not name funded lines)"
    rec["row"]["rationale_before_rewrite"] = rec["row"]["rationale"]
    rec["row"]["rationale"] = rat
    rec["rewrite_meta"] = meta
    rec["steps"].append({"tool": "rewrite_rationale", "args": {"model": meta["model"]}, "result": {"chars": len(rat)}})
    json.dump(rec, open(p, "w", encoding="utf-8", newline="\n"), ensure_ascii=False, indent=1)
    return f"{rec['case_id']} rewritten"


with ThreadPoolExecutor(6) as ex:
    for msg in ex.map(fix, sorted(glob.glob(os.path.join(HERE, "runs", "checkpoints", "*.json")))):
        if msg:
            print(msg, flush=True)

"""Validation harness: compare computed decision metrics with dataset/sample_output.csv."""
import csv, json, os, sys
sys.path.insert(0, os.path.dirname(__file__))
from agent.data import Data, load_requests, DATASET
from agent.metrics import case_metrics

def main(verbose=True):
    data = Data()
    reqs = {r["case_id"]: r for r in load_requests(os.path.join(DATASET, "sample_marketing_requests.csv"))}
    gold = list(csv.DictReader(open(os.path.join(DATASET, "sample_output.csv"), encoding="utf-8")))
    tot = ok = missing = extra = 0
    for g in gold:
        req = reqs[g["case_id"]]
        mine = {(m["ad_id"], m["scope_id"]): m for m in case_metrics(data, req, include_ineligible=True)}
        gk = set()
        for e in json.loads(g["decision_metrics_json"]):
            tot += 1
            k = (e["ad_variant_id"], e["scope"]["scope_id"]); gk.add(k)
            m = mine.get(k)
            if not m:
                missing += 1
                if verbose: print("MISSING", g["case_id"], k, e["primary"], e["secondary"].get("value"))
                continue
            p, s = e["primary"], e["secondary"]
            pv = m["cpo"]
            if req["objective"] != "cost_per_outcome":
                pv = None  # compared separately
            good = (p.get("status") == m["p_status"] and s.get("status") == m["s_status"]
                    and (s.get("value") is None and m["rate"] is None or s.get("value") is not None and m["rate"] is not None and abs(s["value"] - round(m["rate"], 2)) < 0.011)
                    and s.get("meets_limit") == m["meets"])
            if req["objective"] == "cost_per_outcome":
                good = good and (p.get("value") is None and pv is None or p.get("value") is not None and pv is not None and abs(p["value"] - round(pv, 2)) < 0.011)
            if good: ok += 1
            elif verbose:
                print("DIFF", g["case_id"], req["objective"], k, "gold:", p, {kk: s.get(kk) for kk in ("value","status","meets_limit")},
                      "| mine:", m["cpo"], m["p_status"], m["outcomes"], m["spend"], m["rate"], m["s_status"], m["meets"])
        sc = {k for k in mine if k not in gk}
        elig = {(a, s) for (a, s) in sc if data.scopes[s]["eligible"]}
        extra += len(elig)
        if verbose and elig: print("EXTRA(eligible, not in gold)", g["case_id"], sorted(elig))
    print(f"decision metrics matched {ok}/{tot}; missing {missing}; extra eligible pairs {extra}")

if __name__ == "__main__":
    main()

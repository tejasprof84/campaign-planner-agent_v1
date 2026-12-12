import csv, json, os, sys
sys.path.insert(0, os.path.dirname(__file__))
from agent.data import Data, load_requests, DATASET
from agent.metrics import case_metrics
from agent.allocate import allocate
data = Data()
reqs = {r["case_id"]: r for r in load_requests(os.path.join(DATASET, "sample_marketing_requests.csv"))}
gold = list(csv.DictReader(open(os.path.join(DATASET, "sample_output.csv"), encoding="utf-8")))
ok = 0
for g in gold:
    req = reqs[g["case_id"]]
    a, u, _ = allocate(data, req, case_metrics(data, req, include_ineligible=True))
    ga = sorted((x["ad_variant_id"], x["scope"]["scope_id"], x["allocation_usd"]) for x in json.loads(g["allocations_json"]))
    ma = sorted((x["ad_variant_id"], x["scope"]["scope_id"], x["allocation_usd"]) for x in a)
    match = ga == ma and abs(float(g["unallocated_budget_usd"]) - u) < 0.01
    ok += match
    if not match:
        print("====", g["case_id"], req["objective"], req["question"][:300]); print("  gold:", ga, g["unallocated_budget_usd"]); print("  mine:", ma, u)
print("alloc match", ok, "/", len(gold))

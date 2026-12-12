"""Debug tool: print every record relevant to a case."""
import os, sys
sys.path.insert(0, os.path.dirname(__file__))
from agent.data import Data, load_requests, DATASET
from agent.metrics import case_metrics

data = Data()
reqs = {r["case_id"]: r for f in ("marketing_requests.csv", "sample_marketing_requests.csv")
        for r in load_requests(os.path.join(DATASET, f))}
for cid in sys.argv[1:]:
    r = reqs[cid]
    print("=" * 30, cid, {k: v for k, v in r.items() if k != "question"}); print("Q:", r["question"])
    ms = {(m["ad_id"], m["scope_id"]): m for m in case_metrics(data, r, include_ineligible=True)}
    for s in data.scopes_by_case[cid]:
        print(f"SCOPE {s['scope_id']} elig={s['eligible']} cap={s['max_spend_usd']} {s['country']}/{s['region']} | {s['audience']} | {s['platform']}/{s['channel']} {s['device']}/{s['os']} lang={s['language']} age={s['age_band']}")
        for d in sorted(data.deliveries_by_scope[s["scope_id"]], key=lambda d: d["delivery_date"]):
            ad = data.ads[d["ad_id"]]
            print(f"   {d['delivery_id']} {d['ad_id']}({ad['ad_source']},{ad['campaign_id']}) {d['delivery_date']} spend={d['spend_usd']} imp={d['impressions']} clk={d['clicks']} int={d['interactions']} vs={d['video_starts']}")
            for o in data.outcomes_by_delivery[d["delivery_id"]]:
                print(f"      {o['report_id']} {o['event']}({o['stage']}) n={o['count']} rep={o['reported_on']} set={o['settles_on']} def={o['measurement_definition']}")
            for o in data.secondary_by_delivery[d["delivery_id"]]:
                print(f"      {o['report_id']} {o['metric']} {o['numerator']}/{o['denominator']} w={o['window_days']} rep={o['reported_on']} set={o['settles_on']}")
            for a in data.ab_by_delivery[d["delivery_id"]]:
                print(f"      AB {a['comparison_id']} {a['arm_id']} rep={a['reported_on']} | {a['changed_element']} | {a['held_fixed']} | {a['assignment_method']}")
            for g in data.segments_by_delivery[d["delivery_id"]]:
                print(f"      SEG {g['segment_report_id']} {g['segment_start_ms']}-{g['segment_end_ms']} {g['playbacks_at_start']}->{g['playbacks_at_end']} cta={g['cta_clicks']} rep={g['reported_on']}")
        for l in data.limits_by_scope[s["scope_id"]]:
            print(f"   LIMIT {l['limit_id']} {l['ad_id']} max={l['max_spend_usd']} cap={l['remaining_capacity']} eff={l['effective_on']} rep={l['reported_on']} | {l['reason']}")
    for (a, sid), m in sorted(ms.items(), key=lambda kv: kv[0][1]):
        print(f"  M {a}@{sid} spend={m['spend']} outs={m['outcomes']} cpo={m['cpo'] and round(m['cpo'],2)} {m['p_status']} rate={m['rate'] and round(m['rate'],2)} {m['s_status']} meets={m['meets']}")
    camp = [a for a in data.ads.values() if a["campaign_id"] == r["campaign_id"]]
    for a in camp:
        print(f"  AD {a['ad_id']} {a['ad_source']} {a['brand']} cta={a['cta']} media={a['media_path']} | {a['ad_copy']}")

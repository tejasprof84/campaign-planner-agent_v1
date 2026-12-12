"""Turn evidence into one campaign plan (one output.csv row).

Pipeline per request (each step is a "tool" whose calls are logged in the trace):
  1. get_brief            -> campaign brief (by the Campaign ID stated inside it)
  2. get_scopes           -> eligible / ineligible scopes, caps
  3. query_performance    -> per ad x scope metrics under the as_of rule
  4. parse_rules          -> booking rules stated in the question
  5. allocate             -> constrained greedy / single-block booking
  6. analyze_comparisons  -> completed A/B tests visible at as_of
  7. inspect_creative     -> video segments, cached vision reviews, copy, peer ads
  8. propose_test         -> follow-up A/B design with cost / timing feasibility
  9. write                -> metrics, creative recs, comparisons, evidence, rationale
"""
import re
from datetime import date, timedelta

from .allocate import allocate, binding_limits
from .metrics import case_metrics, ad_scope_metrics, latest_report
from .rules import parse_rules
from .testterms import parse_terms, evaluate, parse_date

PRIMARY_LABEL = {
    "cost_per_outcome": "cost per qualifying outcome",
    "net_value": "net contribution",
    "max_confirmed_outcomes": "confirmed qualifying outcomes",
}


def d(s):
    return date.fromisoformat(s)


def money(x):
    if x is None:
        return "n/a"
    x = round(x, 2)
    return f"${int(x)}" if float(x).is_integer() else f"${x:.2f}"


def pct(x):
    if x is None:
        return "pending"
    x = round(x, 2)
    return f"{int(x)}%" if float(x).is_integer() else f"{x}%"


def num(x):
    if x is None:
        return None
    x = round(float(x), 2)
    return int(x) if x.is_integer() else x


def ms_ts(ms):
    s = ms / 1000.0
    m = int(s // 60)
    rest = s - 60 * m
    return f"{m:02d}:{rest:04.1f}" if rest != int(rest) else f"{m:02d}:{int(rest):02d}"


def region(data, scope_id):
    s = data.scopes[scope_id]
    return s["region"] or s["country"]


def scope_label(data, scope_id):
    s = data.scopes[scope_id]
    bits = [s["region"] or s["country"], s["channel"]]
    if s["os"]:
        bits.append(s["os"])
    return " ".join(b for b in bits if b)


class Trace:
    def __init__(self, case_id):
        self.case_id = case_id
        self.steps = []

    def log(self, tool, args, result):
        self.steps.append({"tool": tool, "args": args, "result": result})


# ---------------------------------------------------------------- metrics rows
def metric_entry(req, m):
    obj = req["objective"]
    if obj == "net_value":
        pv = m.get("net_value") if m["p_status"] == "confirmed" else None
        pstat = m["p_status"] if m["p_status"] != "confirmed" or pv is not None else "unavailable"
        primary = {"name": "net_value", "value": num(pv), "unit": "USD", "status": pstat}
        if m.get("unit_value") is not None:
            primary["unit_contribution_usd"] = num(m["unit_value"])
    elif obj == "max_confirmed_outcomes":
        primary = {"name": "max_confirmed_outcomes", "value": m["outcomes"], "unit": "count",
                   "status": m["out_status"] if m["out_status"] != "confirmed" else "confirmed"}
    else:
        primary = {"name": "cost_per_outcome", "value": num(m["cpo"]), "unit": "USD", "status": m["p_status"]}
    sec = {"name": req["secondary_metric"], "value": num(m["rate"]), "unit": "percent", "status": m["s_status"],
           "operator": req["secondary_operator"], "limit": num(float(req["secondary_limit_pct"])), "meets_limit": m["meets"]}
    if m["num"] is not None:
        sec["numerator"] = m["num"]
        sec["denominator"] = m["den"]
    e = {"ad_variant_id": m["ad_id"], "scope": {"scope_id": m["scope_id"]}, "spend_usd": num(m["spend"]),
         "qualifying_outcomes": m["outcomes"], "primary": primary, "secondary": sec}
    if m.get("projected_outcomes") is not None:
        e["projection"] = {"block_price_usd": num(m["block_price"]), "projected_outcomes": m["projected_outcomes"],
                           "method": "floor(block price / historical spend x historical qualifying outcomes)",
                           "status": "projected"}
        if m.get("projected_net") is not None:
            e["projection"]["projected_net_value_usd"] = num(m["projected_net"])
    return e


# ------------------------------------------------------------- comparisons
HELD_RE = re.compile(r"(?:Both arms shared|Same) (.+?)\.(?:\s|$)")


def _split_list(text):
    text = re.sub(r"\band\b", ",", text)
    return [t.strip(" .") for t in text.split(",") if t.strip(" .")]


def _changed(rows):
    txt = rows[-1]["changed_element"]
    m = re.search(r"Arm B contains the change\.\s*(.+)$", txt)
    if m:
        return m.group(1).strip()
    sents = re.split(r"(?<=\.)\s+", txt)
    return sents[-1].strip() if sents else txt


def analyze_comparisons(data, req, case_deliveries, trace):
    as_of = req["as_of"]
    out, pending, used = [], [], []
    cmp_ids = sorted({a["comparison_id"] for dl in case_deliveries for a in data.ab_by_delivery[dl]})
    for cid in cmp_ids:
        rows = [r for r in data.ab_rows if r["comparison_id"] == cid]
        if any(r["reported_on"] > as_of for r in rows):
            pending.append((cid, max(r["reported_on"] for r in rows)))
            continue
        arms = {}
        for r in rows:
            arms.setdefault(r["arm_id"], []).append(r)
        arm_res = []
        for arm_id in sorted(arms):
            dels = [data.deliveries[r["delivery_id"]] for r in arms[arm_id]]
            ad_id = dels[0]["ad_id"]
            m = ad_scope_metrics(data, req, ad_id, dels[0]["scope_id"], dels)
            arm_res.append((arm_id, ad_id, dels, m))
        changed = _changed(rows)
        full_change = " ".join(r["changed_element"] for r in rows)
        if re.search(r"verify the treatment|playback window", changed, re.I):
            wins = []
            for arm_id, ad_id, dels, m in arm_res:
                segs = data.segments_by_delivery[dels[0]["delivery_id"]]
                if segs:
                    wins.append(f"{arm_id} played {ms_ts(segs[0]['segment_start_ms'])}–{ms_ts(segs[-1]['segment_end_ms'])}")
                else:
                    wins.append(f"{arm_id} served {ad_id} ({(data.ads[ad_id]['media_path'] or 'text').rsplit('/', 1)[-1]})")
            changed = "presentation actually served: " + "; ".join(wins)
        hm = HELD_RE.search(rows[0]["held_fixed"])
        held = _split_list(hm.group(1)) if hm else ["audience", "placement", "spend"]
        multi = bool(re.search(r"changed the presentation|several|both the|and the (?:image|copy|caption)|flavor and|also changed", full_change, re.I))
        parts = []
        meets_arms = []
        for arm_id, ad_id, dels, m in arm_res:
            pv = f"{money(m['cpo'])} per qualifying outcome ({m['outcomes']} outcomes on {money(m['spend'])})" if m["cpo"] is not None else f"primary {m['p_status']}"
            sv = f"{req['secondary_metric']} {pct(m['rate'])}" + (f" ({m['num']}/{m['den']})" if m["num"] is not None else "")
            if m["s_status"] != "confirmed":
                sv = f"{req['secondary_metric']} {m['s_status']}"
            parts.append(f"{arm_id} ({ad_id}, {', '.join(x['delivery_id'] for x in dels)}): {pv}; {sv}")
            if m["meets"]:
                meets_arms.append(arm_id)
        best = min([a for a in arm_res if a[3]["cpo"] is not None], key=lambda a: a[3]["cpo"], default=None)
        finding = "; ".join(parts) + ". "
        if best is not None:
            finding += f"Lower cost per outcome: {best[0]}. "
        finding += f"Arms meeting the {req['secondary_operator']}{req['secondary_limit_pct']}% limit: {', '.join(meets_arms) or 'none'}. "
        if multi:
            finding += "More than one element differed, so the result credits the full ad rather than one element."
        else:
            finding += "Assignment was randomized with the other elements held fixed, so the difference can be credited to the changed element."
        entry = {"status": "analyzed", "comparison_id": cid, "arms": sorted(arms), "varied": [changed],
                 "held_fixed": held, "finding": finding.strip(),
                 "arm_results": [{"arm_id": a, "ad_variant_id": ad, "delivery_ids": [x["delivery_id"] for x in dl],
                                  "spend_usd": num(m["spend"]), "qualifying_outcomes": m["outcomes"],
                                  "cost_per_outcome_usd": num(m["cpo"]), "secondary_rate_pct": num(m["rate"]),
                                  "secondary_status": m["s_status"], "meets_limit": m["meets"]} for a, ad, dl, m in arm_res]}
        out.append(entry)
        used.append((cid, arm_res, multi))
        trace.log("analyze_comparison", {"comparison_id": cid}, {"arms": len(arm_res), "multi_element": multi})
    return out, pending, used


# ---------------------------------------------------------------- creative
def segment_insight(data, req, delivery_ids):
    """Best CTA-per-playback segment among the deliveries (visible at as_of)."""
    best = None
    for dl in delivery_ids:
        segs = [s for s in data.segments_by_delivery[dl] if s["reported_on"] <= req["as_of"]]
        if len(segs) < 2:
            continue
        for i, s in enumerate(segs):
            if not s["playbacks_at_start"] or s["cta_clicks"] is None:
                continue
            rate = 100.0 * s["cta_clicks"] / s["playbacks_at_start"]
            if best is None or rate > best["rate"]:
                best = {"seg": s, "rate": rate, "first": segs[0], "is_first": i == 0, "delivery_id": dl}
        if best and best["first"]["cta_clicks"] is not None and best["first"]["playbacks_at_start"]:
            best["first_rate"] = 100.0 * best["first"]["cta_clicks"] / best["first"]["playbacks_at_start"]
    return best


def first_sentence(text):
    t = (text or "").strip().split("\n")[0]
    m = re.match(r"(.+?[.?!])(\s|$)", t)
    return (m.group(1) if m else t)[:160]


# ---------------------------------------------------------------- main
def plan(data, req):
    tr = Trace(req["case_id"])
    budget = float(req["budget_usd"])
    as_of = req["as_of"]
    brief = data.briefs.get(req["campaign_id"])
    tr.log("get_brief", {"campaign_id": req["campaign_id"]}, {"file": brief and brief["file"]})
    scopes = data.scopes_by_case[req["case_id"]]
    tr.log("get_scopes", {"case_id": req["case_id"]},
           [{"scope_id": s["scope_id"], "eligible": s["eligible"], "cap": s["max_spend_usd"]} for s in scopes])
    rules = parse_rules(data, req)
    tr.log("parse_rules", {"question": "..."}, {k: (sorted(v) if isinstance(v, set) else v) for k, v in rules.items()
                                                 if k not in ("excluded_reason", "creative_review")})
    metrics_all = case_metrics(data, req, include_ineligible=True)
    allocs, unalloc, rows = allocate(data, req, metrics_all, rules)
    elig_rows = [m for m in rows if data.scopes[m["scope_id"]]["eligible"]
                 and data.ads.get(m["ad_id"], {}).get("ad_source") == "campaign"]
    tr.log("query_performance", {"as_of": as_of, "success_event": req["success_event"]},
           [{"ad": m["ad_id"], "scope": m["scope_id"], "cpo": num(m["cpo"]), "p": m["p_status"], "rate": num(m["rate"]),
             "s": m["s_status"], "fundable": m["fundable"], "blockers": m["blockers"]} for m in rows])
    tr.log("allocate", {"budget": budget}, {"allocations": allocs, "unallocated": unalloc})

    funded_keys = {(a["ad_variant_id"], a["scope"]["scope_id"]): a["allocation_usd"] for a in allocs}
    funded = [m for m in elig_rows if (m["ad_id"], m["scope_id"]) in funded_keys]
    order = sorted(elig_rows, key=lambda m: ((m["ad_id"], m["scope_id"]) not in funded_keys, m["scope_id"],
                                             -(m["score"] if m.get("score") is not None else -1e9)))
    decision_metrics = [metric_entry(req, m) for m in order]

    # ------------------------------------------------ evidence
    ev, seen = [], set()

    def add(src, detail):
        if src and src not in seen:
            seen.add(src)
            ev.append({"source_id": src, "detail": detail})

    add(req["case_id"], f"Budget {money(budget)}, objective {req['objective']}, qualifying event {req['success_event']}, "
                        f"{req['secondary_metric']} {req['secondary_operator']} {req['secondary_limit_pct']}%, evidence cutoff {as_of}.")
    if brief:
        add(req["campaign_id"], f"Campaign brief {brief['file']} (goal, audience, qualifying outcome, budget).")
    for s in scopes:
        if s["eligible"]:
            add(s["scope_id"], f"Eligible {scope_label(data, s['scope_id'])} ({s['audience']}); scope cap {money(s['max_spend_usd'])}.")
    for m in sorted(elig_rows, key=lambda m: (m["ad_id"], m["scope_id"]) not in funded_keys):
        where = region(data, m["scope_id"])
        for dl in m["deliveries"]:
            add(dl["delivery_id"], f"{m['ad_id']} ran in {where} on {dl['delivery_date']}: spend {money(dl['spend_usd'])}, "
                                   f"{dl['impressions']:,} impressions, {dl['clicks']:,} clicks.")
        for st, rep in m["out_reps"]:
            if rep is None:
                continue
            if st == "confirmed":
                add(rep["report_id"], f"{m['ad_id']} in {where}: {rep['count']} confirmed {req['success_event']} (reported {rep['reported_on']}).")
            else:
                add(rep["report_id"], f"{m['ad_id']} in {where}: qualifying outcome pending (settles {rep.get('settles_on') or rep['reported_on']}); cannot change today's decision.")
        for st, rep in m["sec_reps"]:
            if rep is None:
                continue
            if st == "confirmed":
                add(rep["report_id"], f"{m['ad_id']} in {where}: {rep['numerator']} of {rep['denominator']} = {pct(100.0*rep['numerator']/rep['denominator']) if rep['denominator'] else 'n/a'} {req['secondary_metric']} over {rep['window_days']} days.")
            else:
                add(rep["report_id"], f"{m['ad_id']} in {where}: {req['secondary_metric']} pending until {rep.get('settles_on') or rep['reported_on']}, after the cutoff.")
        for l in m.get("limits", [])[-1:]:
            add(l["limit_id"], f"Binding limit for {m['ad_id']} in {where} (effective {l['effective_on']}): "
                               f"{'max ' + money(l['max_spend_usd']) if l['max_spend_usd'] is not None else ''} {l['reason'][:160]}")
        for l in m.get("limits", [])[:-1]:
            add(l["limit_id"], f"Superseded limit for {m['ad_id']} ({l['effective_on']}): {l['reason'][:120]}")
        for l in m.get("future_limits", []):
            add(l["limit_id"], f"Not binding at {as_of} (reported {l['reported_on']}, effective {l['effective_on']}): {l['reason'][:120]}")

    # ------------------------------------------------ comparisons
    case_dels = [dl["delivery_id"] for s in scopes for dl in data.deliveries_by_scope[s["scope_id"]]]
    comparisons, pending_tests, used_tests = analyze_comparisons(data, req, case_dels, tr)
    for c in comparisons:
        add(c["comparison_id"], f"Completed comparison: {c['varied'][0][:140]}")
    creative_recs = []
    q = req["question"]
    ql = q.lower()

    # creative review (go-live placement requirement)
    rev = rules.get("creative_review")
    if rev:
        a = rev["approved_ad"]
        add(data.ads[a]["ad_id"], f"Cached creative review: {rev['findings'][a]}")
        ref = re.search(r"(\d\d:\d\d(?:\.\d)?(?:–\d\d:\d\d(?:\.\d)?)?)", rev["findings"][a])
        creative_recs.append({"ad_variant_id": a, "element": "served creative for the placement",
                              "proposed_change": "Keep as served; it is the only arm whose played creative meets the binding placement requirement.",
                              "reference": ref.group(1) if ref else rev["findings"][a], "source_id": a,
                              "reason": rev["findings"][a]})
        for other, f in rev["findings"].items():
            if other != a:
                creative_recs.append({"ad_variant_id": other, "element": "served creative for the placement",
                                      "proposed_change": "Do not book in this placement until the creative shows the required element.",
                                      "reference": f, "source_id": other})
    if rules.get("required_creative"):
        winners = [m for m in funded] or [m for m in elig_rows if m["ad_id"] not in rules["excluded_ads"]]
        if winners:
            w = winners[0]
            ad = data.ads[w["ad_id"]]
            creative_recs.append({"ad_variant_id": w["ad_id"], "element": "required placement creative",
                                  "proposed_change": f"Keep the {rules['required_creative']} visible as shipped; do not swap in other variants.",
                                  "reference": first_sentence(ad["ad_copy"]) + (f" | {ad['media_path']}" if ad["media_path"] else ""),
                                  "source_id": w["ad_id"]})
            add(w["ad_id"], f"Creative uses the required {rules['required_creative']}: {first_sentence(ad['ad_copy'])}")

    # video segments for the leading ad
    lead = funded[0] if funded else (min([m for m in elig_rows if m["cpo"]], key=lambda m: m["cpo"], default=None))
    seg = None
    if lead:
        cand_dels = [dl["delivery_id"] for m in elig_rows if m["ad_id"] == lead["ad_id"] for dl in m["deliveries"]]
        seg = segment_insight(data, req, cand_dels)
    if seg and not rev:
        s = seg["seg"]
        refw = f"{ms_ts(s['segment_start_ms'])}–{ms_ts(s['segment_end_ms'])}"
        add(s["segment_report_id"], f"{lead['ad_id']} segment {refw}: {s['cta_clicks']} CTA clicks from {s['playbacks_at_start']} playbacks "
                                    f"({seg['rate']:.2f} per 100) on {seg['delivery_id']}.")
        if not seg["is_first"]:
            fr = seg.get("first_rate")
            creative_recs.append({"ad_variant_id": lead["ad_id"], "element": "video opening", "reference": refw,
                                  "proposed_change": f"Test a cut that opens with the {refw} segment.",
                                  "reason": f"That segment drew {seg['rate']:.2f} CTA clicks per 100 playbacks"
                                            + (f" versus {fr:.2f} in the current opening" if fr is not None else "")
                                            + "; fund the change only if qualifying outcomes confirm it.",
                                  "source_id": s["segment_report_id"]})
            add(seg["first"]["segment_report_id"], f"Opening segment {ms_ts(seg['first']['segment_start_ms'])}–{ms_ts(seg['first']['segment_end_ms'])}: "
                                                  f"{seg['first']['cta_clicks']} CTA clicks from {seg['first']['playbacks_at_start']} playbacks.")
        else:
            creative_recs.append({"ad_variant_id": lead["ad_id"], "element": "video opening", "reference": refw,
                                  "proposed_change": "Keep the current opening; it already has the best CTA rate of the measured segments.",
                                  "source_id": s["segment_report_id"]})

    # reference extract / peer benchmark
    ref_del = rules.get("reference_delivery")
    bench_note = None
    if ref_del and ref_del in data.deliveries:
        rd = data.deliveries[ref_del]
        rad = data.ads[rd["ad_id"]]
        rs = data.scopes[rd["scope_id"]]
        has_outcome = any(o["event"] == req["success_event"] and o["reported_on"] <= as_of for o in data.outcomes_by_delivery[ref_del])
        problems = []
        if rad["ad_source"] == "peer":
            problems.append(f"it is a peer ad ({rad['brand']})")
        if not has_outcome:
            evs = sorted({o["event"] for o in data.outcomes_by_delivery[ref_del]})
            problems.append(f"it reports {', '.join(evs) or 'no outcome'} rather than the client's qualifying {req['success_event']}")
        if rs["case_id"] != req["case_id"] or not rs["eligible"]:
            problems.append(f"it ran in {scope_label(data, rd['scope_id'])}, which is not an eligible scope for this request")
        if rd["delivery_date"] > as_of:
            problems.append("it ran after the cutoff")
        bench_note = ("usable benchmark" if not problems else "not a usable benchmark: " + "; ".join(problems))
        ctr = 100.0 * rd["clicks"] / rd["impressions"] if rd["impressions"] else None
        add(ref_del, f"Reference extract {rad['ad_id']} ({rad['brand']}, {rd['delivery_date']}): {rd['impressions']:,} impressions, "
                     f"{rd['clicks']:,} clicks" + (f" ({ctr:.2f}% CTR)" if ctr else "") + f"; {bench_note}.")
        for o in data.outcomes_by_delivery[ref_del]:
            add(o["report_id"], f"Reference extract reports {o['event']} = {o['count']} ({o['measurement_definition'] or 'no definition'}).")
        if rad["ad_source"] == "peer" or "idea from the peer" in ql:
            add(rad["ad_id"], f"Peer creative: {first_sentence(rad['ad_copy'])} | {rad['media_path']}")
            base = lead["ad_id"] if lead else None
            creative_recs.append({"ad_variant_id": None, "element": "new creative idea from peer",
                                  "proposed_change": f"Brief a {('video' if (rad['media_path'] or '').endswith('.mp4') else 'still')} variant of "
                                                     f"{base or 'the client ad'} that borrows the peer's angle: \"{first_sentence(rad['ad_copy'])}\" "
                                                     f"while keeping the client's offer, CTA and qualifying-outcome destination.",
                                  "reference": first_sentence(rad["ad_copy"]), "source_id": rad["ad_id"],
                                  "reason": "Use the peer engagement only as an idea and an engagement target; judge the variant on the client's qualifying outcomes."})

    # zero settled count rule
    zt = rules.get("zero_test_ad")
    zero_ok = None
    if zt:
        zrows = [m for m in elig_rows if m["ad_id"] == zt]
        zero_ok = any(m["out_status"] == "confirmed" and m["outcomes"] == 0 for m in zrows)
        if zero_ok:
            creative_recs.append({"ad_variant_id": zt, "element": "primary copy and opening",
                                  "proposed_change": "Revise the creative and run a follow-up test before funding it again; its settled cohort has zero qualifying outcomes.",
                                  "source_id": zrows[0]["out_reps"][0][1]["report_id"] if zrows and zrows[0]["out_reps"] and zrows[0]["out_reps"][0][1] else zt})

    # ------------------------------------------------ proposed test
    wants_test = bool(re.search(r"propos|follow-up|a/b|test the|test a|recommend a comparison|comparison|what should happen to the test|"
                                r"how would you test|experiment|isolate|draft creative question|test slot|next creative test|trial|price the|have a result|\btest\b", ql))
    if zt and not zero_ok:
        wants_test = False
    if wants_test and lead:
        base = lead["ad_id"]
        reg = region(data, lead["scope_id"])
        if rules.get("draft_question"):
            dq = rules["draft_question"]
            varied = [dq.rstrip("?")]
            arms = [f"{base} as served", f"{base} with the change: {dq.rstrip('?')}"]
        elif seg and not seg["is_first"]:
            refw = f"{ms_ts(seg['seg']['segment_start_ms'])}–{ms_ts(seg['seg']['segment_end_ms'])}"
            varied, arms = ["opening scene"], [f"{base} current opening", f"{base} opening with the {refw} segment"]
        elif used_tests and used_tests[0][2]:
            varied, arms = ["single creative element isolated from the completed test"], [f"{base} as tested", f"{base} with only that element changed"]
        elif "text-only" in ql:
            varied, arms = ["workspace prompt text"], [f"{base} current prompt text", f"{base} revised prompt text"]
        else:
            varied, arms = ["opening line of copy"], [f"{base} current copy", f"{base} with a clearer first line about the qualifying action"]
        held = [f"{reg} audience", "placement", "offer", "CTA", "destination", "spend per arm", "delivery dates"]
        rule = (f"Switch if the variant improves {PRIMARY_LABEL[req['objective']]} for {req['success_event']} and "
                f"{req['secondary_metric']} stays {req['secondary_operator']} {req['secondary_limit_pct']}% after both arms settle; otherwise keep {base}.")
        prop = {"status": "proposed", "comparison_id": None, "arms": arms, "varied": varied, "held_fixed": held,
                "decision_rule": rule, "affects_today_allocation": False}
        if rules.get("test_min_per_arm") is not None:
            cost = 2 * rules["test_min_per_arm"] + rules.get("test_fee", 0.0)
            prop["estimated_cost_usd"] = num(cost)
            prop["available_for_test_usd"] = num(unalloc)
            prop["fits_budget"] = cost <= unalloc + 1e-9
        terms = None
        for sc in scopes:
            if not sc["eligible"]:
                continue
            for l in sorted(data.limits_by_scope[sc["scope_id"]], key=lambda l: (l["reported_on"], l["effective_on"])):
                if l["reported_on"] <= as_of and l["effective_on"] <= as_of and not re.search(r"Provisional|too late", l["reason"]):
                    t = parse_terms(l["reason"], d(as_of).year)
                    if t:
                        terms, terms_src = t, l["limit_id"]
        if terms:
            mdl = re.search(r"((?:January|February|March|April|May|June|July|August|September|October|November|December) \d{1,2}|\d{4}-\d{2}-\d{2})", q)
            deadline = parse_date(mdl.group(1), d(as_of).year) if mdl else None
            evals = evaluate(terms, unalloc, deadline)
            feas = [e for e in evals if e["feasible"]]
            pick = max(feas, key=lambda e: e.get("required_per_arm", 0)) if feas else min(evals, key=lambda e: e["estimated_cost_usd"])
            prop["estimated_cost_usd"] = num(pick["estimated_cost_usd"])
            prop["available_for_test_usd"] = num(unalloc)
            prop["fits_budget"] = pick["fits_budget"]
            if "fits_deadline" in pick:
                prop["fits_deadline"] = pick["fits_deadline"]
                prop["result_deadline"] = deadline.isoformat()
            for k in ("slot", "required_per_arm", "available_per_arm", "sample_feasible", "start_date", "delivery_days", "review_days", "result_date"):
                if k in pick:
                    prop[k] = pick[k]
            if len(evals) > 1:
                prop["slot_options"] = evals
            prop["feasible"] = pick["feasible"]
            add(terms_src, "Signed experiment quote: " + "; ".join(f"{e['slot']} ${e['estimated_cost_usd']} total" for e in evals)
                + (f"; start {terms['start']}" if terms.get("start") else "") + f"; {terms['review_days']} review days after delivery.")
        lag = _reporting_lag(data, lead)
        if rules.get("test_review_date"):
            ready = d(as_of) + timedelta(days=1 + lag)
            prop["earliest_result_date"] = ready.isoformat()
            prop["fits_deadline"] = ready <= d(rules["test_review_date"])
        prop["timing_note"] = f"One delivery day plus about {lag} days for outcomes and the secondary window to settle."
        comparisons.append(prop)
        tr.log("propose_test", {"base": base}, {k: v for k, v in prop.items() if k != "decision_rule"})

    # ------------------------------------------------ breakdown that matters
    notes = []
    for e in [x for x in scopes if x["eligible"]]:
        for i in [x for x in scopes if not x["eligible"] and (x["region"] or x["country"]) == (e["region"] or e["country"])]:
            diff = [f"{k} {i[k]} vs {e[k]}" for k in ("device", "os", "platform", "channel", "language", "age_band", "audience") if i[k] != e[k]]
            if diff:
                notes.append(f"in {e['region'] or e['country']} only {e['scope_id']} is eligible; {i['scope_id']} differs by " + ", ".join(diff[:2]))
    if notes:
        rules["breakdown_note"] = "; ".join(notes[:2])
    # ------------------------------------------------ rationale
    rationale = _rationale(data, req, rules, allocs, unalloc, funded, elig_rows, rows, pending_tests, comparisons, bench_note, zero_ok)
    tr.log("write", {}, {"rationale_chars": len(rationale)})
    return {
        "case_id": req["case_id"],
        "allocations_json": allocs,
        "unallocated_budget_usd": num(unalloc),
        "decision_metrics_json": decision_metrics,
        "creative_recommendations_json": creative_recs,
        "comparisons_json": comparisons,
        "evidence_refs_json": ev,
        "rationale": rationale,
    }, tr


def _reporting_lag(data, m):
    lags = []
    for dl in m["deliveries"]:
        for st, rep in m["out_reps"] + m["sec_reps"]:
            if rep:
                lags.append((d(rep["reported_on"]) - d(dl["delivery_date"])).days)
    return max(lags) if lags else 7


def _rationale(data, req, rules, allocs, unalloc, funded, elig_rows, rows, pending_tests, comparisons, bench_note, zero_ok):
    obj = req["objective"]
    lim = f"{req['secondary_operator']} {req['secondary_limit_pct']}%"
    parts = []
    if allocs:
        bits = []
        for a in allocs:
            m = next(x for x in funded if x["ad_id"] == a["ad_variant_id"] and x["scope_id"] == a["scope"]["scope_id"])
            if obj == "net_value" and m.get("unit_value") is not None:
                metric = f"{money(m['unit_value'])}/outcome contribution, {m['net_per_dollar']+1:.2f} contribution per $"
            elif obj == "max_confirmed_outcomes":
                metric = f"{m['outcomes']} confirmed outcomes at {money(m['cpo'])} each"
            else:
                metric = f"{money(m['cpo'])} per qualifying outcome"
            proj = f", projected {m['projected_outcomes']} outcomes" if m.get("projected_outcomes") is not None else ""
            bits.append(f"{money(a['allocation_usd'])} to {a['ad_variant_id']} in {region(data, a['scope']['scope_id'])} ({metric}{proj}, "
                        f"{req['secondary_metric']} {pct(m['rate'])})")
        parts.append("Fund " + "; ".join(bits) + ".")
    else:
        parts.append("Fund nothing today: no eligible ad has a confirmed primary result and a settled secondary rate inside the limit"
                     + (" with positive net value" if obj == "net_value" else "") + ".")
    # cheaper / better but blocked
    blocked = [m for m in rows if not m["fundable"] and m.get("cpo") is not None and data.ads.get(m["ad_id"], {}).get("ad_source") == "campaign"]
    if funded:
        best_f = min(x["cpo"] for x in funded if x["cpo"])
        cheaper = sorted([m for m in blocked if m["cpo"] < best_f], key=lambda m: m["cpo"])[:2]
        for m in cheaper:
            parts.append(f"{m['ad_id']} in {region(data, m['scope_id'])} is cheaper at {money(m['cpo'])} but is excluded: {m['blockers'][0]}.")
    pend = [m for m in elig_rows if m["s_status"] == "pending" or m["p_status"] == "pending"]
    if pend:
        names = ", ".join(sorted({f"{m['ad_id']} in {region(data, m['scope_id'])}" for m in pend}))
        parts.append(f"Pending results ({names}) settle after the {req['as_of']} cutoff, so they cannot change today's decision.")
    if pending_tests:
        parts.append("Comparison " + ", ".join(c for c, _ in pending_tests) + " reports after the cutoff and is not used.")
    sc = rules.get("shared_cap")
    if sc:
        parts.append(f"The shared cap for {' and '.join(sorted(sc['ads']))} is {money(sc['cap'])} (effective {sc['effective_on']}), replacing earlier figures.")
    if rules.get("min_outcomes"):
        parts.append(f"Only options with at least {rules['min_outcomes']} confirmed outcomes were eligible for funding.")
    if rules.get("unit_terms_future"):
        parts.append("The stated contribution terms take effect after the cutoff, so they are not applied.")
    if bench_note:
        parts.append(f"The reference extract is {bench_note}.")
    if rules.get("breakdown_note"):
        parts.append("Breakdown that matters: " + rules["breakdown_note"] + ", so the market name alone is not enough to book.")
    if zero_ok is not None:
        parts.append("The follow-up creative test is recommended because the settled cohort has zero qualifying outcomes." if zero_ok
                     else "No follow-up creative test: the current cohort's settled count is not zero.")
    an = [c for c in comparisons if c["status"] == "analyzed"]
    if an:
        parts.append(f"Completed test {an[0]['comparison_id']} informs the choice; see the comparison finding.")
    pr = [c for c in comparisons if c["status"] == "proposed"]
    if pr:
        p = pr[0]
        s = "A follow-up test is proposed for later and does not change today's allocation"
        if "fits_budget" in p:
            s += f"; it needs {money(p['estimated_cost_usd'])} against {money(p['available_for_test_usd'])} left ({'fits' if p['fits_budget'] else 'does not fit'})"
        if "fits_deadline" in p:
            rd = p.get("result_date") or p.get("earliest_result_date")
            s += f"; its result lands {rd} ({'in time' if p['fits_deadline'] else 'too late'} for the {p.get('result_deadline', 'review')} deadline)"
        if p.get("feasible") is False:
            s += "; it is not feasible as quoted, so hold it until the budget, roster or timeline changes"
        parts.append(s + ".")
    if unalloc > 0:
        parts.append(f"{money(unalloc)} stays unallocated because remaining eligible room is capped or unsupported by settled evidence.")
    if allocs:
        parts.append(f"Every funded line keeps {req['secondary_metric']} {lim}.")
    else:
        parts.append(f"Nothing is funded today: no eligible line clears every requirement, so the full {money(float(req['budget_usd']))} is held back.")
    return " ".join(parts)

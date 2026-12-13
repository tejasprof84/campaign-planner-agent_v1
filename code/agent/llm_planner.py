"""Model-as-planner, tools-as-verifier.

Per case:
  1. Tools build an evidence bundle (metrics under the as_of cutoff, binding caps, pending reports,
     completed A/B arms, segments, peer ads, parsed booking rules) - each fact tagged with its source_id.
  2. ONE Gemini call reads the question + brief + bundle and returns the whole plan: allocations,
     creative recommendations, comparison findings / proposed test, the evidence it relied on, rationale.
  3. The deterministic layer verifies the model's plan (eligibility, fundability, caps, budget,
     whole dollars, block rules, cited IDs, objective optimality), repairs violations and records
     every repair by type.
If the model call fails after retries, the deterministic plan is used and the case is marked fallback.
"""
import json, math, re
from .planner import plan as det_plan, region, scope_label, num, money, first_sentence
from .metrics import case_metrics
from .rules import parse_rules
from .allocate import allocate
from .llm import generate_json
from . import creative_mm

SYSTEM = """You are a performance-marketing planning agent. You decide how to spend a client's budget today
using ONLY the evidence bundle you are given. Facts in the bundle were computed by deterministic tools
under the evidence cutoff (as_of): you may not use reports that settle after as_of.

Decide:
- allocations: which (ad_variant_id, scope_id) lines to fund and how many whole dollars each. Respect the
  objective, the budget, scope caps (shared by all ads in a scope), binding ad caps, shared caps and
  booking rules in the bundle. Never fund an ineligible scope, a line whose primary result is not
  confirmed, or a line whose secondary metric is pending or misses the limit. Leave budget unallocated
  when the evidence does not support spending it. For block/reservation bookings fund exactly one
  complete block at its price.
- creative_recommendations: concrete, evidence-based creative actions (cite the source_id; use
  timestamps from video segments where relevant; ad_variant_id null for a brand-new creative).
- comparison_findings: for each completed comparison_id in the bundle, what it shows and whether it is
  a clean single-variable test that should inform today's decision.
- proposed_test: only if the question asks for a test or the bundle's test_request says so.
- evidence_source_ids: the source_ids you actually relied on.
- rationale: 4-8 sentences in your own words, specific to this client: what you fund and why (numbers),
  what you rejected and why, what pending evidence exists and state explicitly that it cannot change
  today's decision when it settles after as_of.
Cite ONLY source_ids that appear in the bundle. Never invent IDs, numbers or dates."""

S, N, B = {"type": "STRING"}, {"type": "NUMBER"}, {"type": "BOOLEAN"}
SCHEMA = {"type": "OBJECT", "properties": {
    "allocations": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
        "ad_variant_id": S, "scope_id": S, "allocation_usd": N, "why": S},
        "required": ["ad_variant_id", "scope_id", "allocation_usd"]}},
    "creative_recommendations": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
        "ad_variant_id": {"type": "STRING", "nullable": True}, "element": S, "proposed_change": S,
        "reference": S, "source_id": S, "reason": S},
        "required": ["ad_variant_id", "element", "proposed_change", "reference", "source_id", "reason"]}},
    "comparison_findings": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
        "comparison_id": S, "finding": S, "clean_single_variable": B, "informs_today": B},
        "required": ["comparison_id", "finding"]}},
    "proposed_test": {"type": "OBJECT", "nullable": True, "properties": {
        "arms": {"type": "ARRAY", "items": S}, "varied": {"type": "ARRAY", "items": S},
        "held_fixed": {"type": "ARRAY", "items": S}, "decision_rule": S},
        "required": ["arms", "varied", "held_fixed", "decision_rule"]},
    "evidence_source_ids": {"type": "ARRAY", "items": S},
    "pending_evidence_changes_today": B,
    "rationale": S},
    "required": ["allocations", "creative_recommendations", "comparison_findings", "evidence_source_ids",
                 "pending_evidence_changes_today", "rationale"]}


# ---------------------------------------------------------------- bundle
def _r(x, k=2):
    return None if x is None else round(float(x), k)


def build_context(data, req):
    det_row, tr = det_plan(data, req)
    rules = parse_rules(data, req)
    metrics = case_metrics(data, req, include_ineligible=True)
    _, _, rows = allocate(data, req, metrics, rules)
    camp = [m for m in rows if data.ads.get(m["ad_id"], {}).get("ad_source") == "campaign"
            and data.ads[m["ad_id"]].get("campaign_id") == req["campaign_id"]]
    placements, allowed = [], {e["source_id"] for e in det_row["evidence_refs_json"]}
    allowed |= {req["case_id"], req["campaign_id"]}
    for m in camp:
        s = data.scopes[m["scope_id"]]
        src = [dl["delivery_id"] for dl in m["deliveries"]]
        src += [rep["report_id"] for _, rep in m["out_reps"] if rep] + [rep["report_id"] for _, rep in m["sec_reps"] if rep]
        src += [l["limit_id"] for l in m.get("limits", [])[-1:]]
        allowed |= set(src) | {m["scope_id"], m["ad_id"]}
        p = {"ad_variant_id": m["ad_id"], "scope_id": m["scope_id"], "scope_eligible": bool(s["eligible"]),
             "scope": scope_label(data, m["scope_id"]), "scope_cap_usd": s["max_spend_usd"],
             "binding_ad_cap_usd": _r(m["ad_cap"]), "spend_usd": _r(m["spend"]),
             "qualifying_outcomes": m["outcomes"], "primary_status": m["p_status"], "cost_per_outcome": _r(m["cpo"]),
             "secondary": {"numerator": m["num"], "denominator": m["den"], "rate_pct": _r(m["rate"]),
                           "status": m["s_status"], "meets_limit": m["meets"]},
             "tool_flags": m["blockers"], "source_ids": src}
        if req["objective"] == "net_value":
            p.update(unit_value_usd=m.get("unit_value"), net_value_usd=_r(m.get("net_value")), net_per_dollar=_r(m.get("net_per_dollar"), 4))
        if m.get("block"):
            p.update(block_price_usd=m["block_price"], projected_outcomes=m.get("projected_outcomes"), projected_net_usd=m.get("projected_net"))
        pend = [{"report_id": rep["report_id"], "settles_on": rep.get("settles_on") or rep["reported_on"]}
                for st, rep in list(m["out_reps"]) + list(m["sec_reps"]) if rep and st != "confirmed"]
        if pend:
            p["pending_reports"] = pend
        fut = [{"limit_id": l["limit_id"], "effective_on": l["effective_on"], "reason": l["reason"][:140]} for l in m.get("future_limits", [])]
        if fut:
            p["limits_not_yet_binding"] = fut
        last = (m.get("limits") or [None])[-1]
        if last:
            p["binding_limit_reason"] = last["reason"][:220]
        placements.append(p)
    ads_seen = sorted({m["ad_id"] for m in camp if data.scopes[m["scope_id"]]["eligible"]})
    peers = sorted({m["ad_id"] for m in rows if data.ads.get(m["ad_id"], {}).get("ad_source") != "campaign"})[:6]
    allowed |= set(peers)
    creatives = [{"ad_variant_id": a, "source": data.ads[a]["ad_source"], "ad_copy": (data.ads[a].get("ad_copy") or "")[:400],
                  "cta": data.ads[a].get("cta"), "media": data.ads[a].get("media_path")} for a in ads_seen + peers]
    comps = [c for c in det_row["comparisons_json"] if c.get("status") == "analyzed"]
    prop = next((c for c in det_row["comparisons_json"] if c.get("status") == "proposed"), None)
    allowed |= {c["comparison_id"] for c in comps if c.get("comparison_id")}
    rule_view = {k: (sorted(v) if isinstance(v, set) else v) for k, v in rules.items()
                 if k not in ("excluded_reason", "creative_review", "required_match") and v not in (None, set(), {}, [])}
    if rule_view.get("shared_cap"):
        rule_view["shared_cap"] = {k: (sorted(v) if isinstance(v, set) else v) for k, v in rules["shared_cap"].items()}
    brief = data.briefs.get(req["campaign_id"]) or {}
    bundle = {
        "request": {k: req[k] for k in ("case_id", "campaign_id", "question", "as_of", "budget_usd", "objective", "success_event",
                                        "secondary_metric", "secondary_operator", "secondary_limit_pct") if k in req},
        "brief": (brief.get("text") or brief.get("body") or "")[:1800],
        "booking_rules_parsed_by_tools": rule_view,
        "placements": placements,
        "creatives": creatives,
        "completed_comparisons": [{k: c.get(k) for k in ("comparison_id", "arms", "varied", "held_fixed", "finding")} for c in comps],
        "tool_notes": [{"source_id": e["source_id"], "fact": e["detail"]} for e in det_row["evidence_refs_json"]],
    }
    if prop:
        bundle["test_request"] = {"asked": True, **{k: prop[k] for k in prop if k in (
            "estimated_cost_usd", "available_for_test_usd", "fits_budget", "fits_deadline", "result_deadline", "result_date",
            "earliest_result_date", "sample_feasible", "required_per_arm", "available_per_arm", "feasible", "timing_note")}}
        bundle["test_request"]["note"] = "cost/sample/date feasibility computed by tools from signed quotes; available_for_test is the deterministic unallocated amount"
    seg_recs = [c for c in det_row["creative_recommendations_json"] if re.search(r"\d\d:\d\d", str(c.get("reference")))]
    if seg_recs:
        bundle["video_segment_observations"] = [{"ad_variant_id": c["ad_variant_id"], "window": c["reference"], "observation": c.get("reason") or c.get("proposed_change")} for c in seg_recs[:3]]
    rev = rules.get("creative_review")
    mm = None
    if rev:
        try:
            mm = creative_mm.review_case(data, req, rev)
            bundle["multimodal_creative_review"] = {k: mm[k] for k in ("requirement", "arms", "approved_ad_variant_id")}
        except Exception as e:  # recorded; cached frame review still applies through the verifier
            mm = {"error": str(e)[:200]}
        bundle["frame_review_reference"] = {"approved_ad": rev["approved_ad"], "findings": rev["findings"]}
    return {"det_row": det_row, "trace": tr, "rules": rules, "rows": rows, "camp": camp, "bundle": bundle,
            "allowed": allowed, "multimodal": mm, "proposal": prop}


# ---------------------------------------------------------------- verifier
def _value(req, rules, rowmap, allocs):
    v = 0.0
    for (ad, sc), amt in allocs.items():
        m = rowmap.get((ad, sc))
        if not m or amt <= 0:
            continue
        if rules.get("single_block") and m.get("block"):
            v += (m.get("projected_net") or 0) if req["objective"] == "net_value" else (m.get("projected_outcomes") or 0)
        elif req["objective"] == "net_value":
            v += amt * (m.get("net_per_dollar") or 0)
        else:
            v += amt / m["cpo"] if m.get("cpo") else 0
    return v


def verify(data, req, ctx, out):
    """Check the model plan against hard constraints; return (allocs dict, repairs list)."""
    budget = float(req["budget_usd"])
    rules, rows = ctx["rules"], ctx["rows"]
    rowmap = {(m["ad_id"], m["scope_id"]): m for m in rows}
    repairs = []
    allocs = {}
    for a in out.get("allocations") or []:
        ad, sc, amt = a.get("ad_variant_id"), a.get("scope_id"), a.get("allocation_usd") or 0
        m = rowmap.get((ad, sc))
        if m is None or data.ads.get(ad, {}).get("campaign_id") != req["campaign_id"]:
            repairs.append({"rule": "unknown_line", "line": f"{ad}@{sc}"}); continue
        if not data.scopes[sc]["eligible"]:
            repairs.append({"rule": "ineligible_scope", "line": f"{ad}@{sc}"}); continue
        if m["s_status"] == "confirmed" and m["meets"] is False:
            repairs.append({"rule": "secondary_limit_fail", "line": f"{ad}@{sc}"}); continue
        if not m["fundable"]:
            repairs.append({"rule": "not_fundable", "line": f"{ad}@{sc}", "why": "; ".join(m["blockers"])}); continue
        if amt != math.floor(amt):
            repairs.append({"rule": "whole_dollars", "line": f"{ad}@{sc}"}); amt = math.floor(amt)
        if amt <= 0:
            continue
        if (ad, sc) in allocs:
            repairs.append({"rule": "duplicate_line", "line": f"{ad}@{sc}"})
        allocs[(ad, sc)] = allocs.get((ad, sc), 0) + amt
    # caps
    for k in list(allocs):
        cap = math.floor(rowmap[k]["ad_cap"] + 1e-9)
        if allocs[k] > cap:
            repairs.append({"rule": "binding_cap", "line": f"{k[0]}@{k[1]}", "from": allocs[k], "to": cap}); allocs[k] = cap
    by_scope = {}
    for k, v in allocs.items():
        by_scope.setdefault(k[1], []).append(k)
    for sc, ks in by_scope.items():
        cap = data.scopes[sc]["max_spend_usd"]
        tot = sum(allocs[k] for k in ks)
        if cap is not None and tot > cap + 1e-9:
            repairs.append({"rule": "scope_cap", "scope": sc, "from": tot, "to": cap})
            over = tot - cap
            for k in sorted(ks, key=lambda k: rowmap[k]["score"] or -1e9):
                cut = min(over, allocs[k]); allocs[k] -= math.ceil(cut); over -= cut
    g = rules.get("shared_cap")
    if g:
        ks = [k for k in allocs if k[0] in g["ads"]]
        tot = sum(allocs[k] for k in ks)
        if tot > g["cap"] + 1e-9:
            repairs.append({"rule": "shared_cap", "from": tot, "to": g["cap"]})
            over = tot - g["cap"]
            for k in sorted(ks, key=lambda k: rowmap[k]["score"] or -1e9):
                cut = min(over, allocs[k]); allocs[k] -= math.ceil(cut); over -= cut
    if rules.get("single_block"):
        bad = [k for k in allocs if not rowmap[k].get("block") or abs(allocs[k] - (rowmap[k]["block_price"] or 0)) > 0.5]
        if bad or len([k for k in allocs if allocs[k] > 0]) > 1:
            repairs.append({"rule": "single_complete_block"})
            allocs = {}
    if sum(allocs.values()) > budget + 1e-9:
        repairs.append({"rule": "over_budget", "from": sum(allocs.values()), "to": budget})
        over = sum(allocs.values()) - budget
        for k in sorted(allocs, key=lambda k: rowmap[k]["score"] or -1e9):
            cut = min(over, allocs[k]); allocs[k] -= math.ceil(cut); over -= cut
    allocs = {k: v for k, v in allocs.items() if v > 0}
    # objective optimality against the deterministic optimum
    det = {(a["ad_variant_id"], a["scope"]["scope_id"]): a["allocation_usd"] for a in ctx["det_row"]["allocations_json"]}
    vm, vd = _value(req, rules, rowmap, allocs), _value(req, rules, rowmap, det)
    if vm + 1e-6 < vd * 0.995 or (rules.get("single_block") and not allocs and det):
        repairs.append({"rule": "objective_suboptimal", "model_value": round(vm, 3), "optimal_value": round(vd, 3),
                        "model_lines": {f"{a}@{s}": v for (a, s), v in allocs.items()}})
        allocs = dict(det)
    return allocs, repairs


# ---------------------------------------------------------------- assemble
def assemble(data, req, ctx, out, allocs, repairs):
    det = ctx["det_row"]
    budget = float(req["budget_usd"])
    det_alloc_fmt = {(a["ad_variant_id"], a["scope"]["scope_id"]): a for a in det["allocations_json"]}
    alloc_json = []
    for (ad, sc), amt in sorted(allocs.items(), key=lambda kv: -kv[1]):
        base = dict(det_alloc_fmt.get((ad, sc)) or {"ad_variant_id": ad, "scope": {"scope_id": sc}})
        base["allocation_usd"] = int(amt) if float(amt).is_integer() else amt
        alloc_json.append(base)
    unalloc = round(budget - sum(a["allocation_usd"] for a in alloc_json), 2)
    allowed = ctx["allowed"]
    ev_by_id = {e["source_id"]: e for e in det["evidence_refs_json"]}
    # evidence: what the model relied on, then anything the funded lines require
    cited = []
    for sid in out.get("evidence_source_ids") or []:
        if sid not in allowed:
            repairs.append({"rule": "invented_source_id", "id": str(sid)[:40]}); continue
        if sid not in cited:
            cited.append(sid)
    required = [req["case_id"]] + ([req["campaign_id"]] if req["campaign_id"] in ev_by_id else [])
    rowmap = {(m["ad_id"], m["scope_id"]): m for m in ctx["rows"]}
    for (ad, sc) in allocs:
        m = rowmap[(ad, sc)]
        required += [sc] + [dl["delivery_id"] for dl in m["deliveries"]] + [rep["report_id"] for _, rep in m["out_reps"] if rep] \
            + [rep["report_id"] for _, rep in m["sec_reps"] if rep] + [l["limit_id"] for l in m.get("limits", [])[-1:]]
    missing = [s for s in required if s not in cited]
    if missing and allocs:
        repairs.append({"rule": "evidence_completed", "added": len(missing)})
    ev = []
    for sid in cited + missing:
        if sid in ev_by_id:
            ev.append(ev_by_id[sid])
        elif sid in data.ads:
            ev.append({"source_id": sid, "detail": f"Creative {sid}: {first_sentence(data.ads[sid].get('ad_copy') or '')}"})
        elif sid in data.scopes:
            ev.append({"source_id": sid, "detail": f"{scope_label(data, sid)} (eligible={bool(data.scopes[sid]['eligible'])})."})
        else:
            ev.append({"source_id": sid, "detail": "Cited by the planner from the evidence bundle."})
    seen = set(); ev = [e for e in ev if not (e["source_id"] in seen or seen.add(e["source_id"]))]
    # creative recommendations
    recs = []
    for c in out.get("creative_recommendations") or []:
        aid = c.get("ad_variant_id")
        if aid and aid not in data.ads:
            repairs.append({"rule": "invented_ad_id", "id": str(aid)[:40]}); aid = None
        src = c.get("source_id")
        if src not in allowed:
            repairs.append({"rule": "invented_source_id", "id": str(src)[:40]}); src = aid or req["campaign_id"]
        recs.append({"ad_variant_id": aid, "element": c.get("element"), "proposed_change": c.get("proposed_change"),
                     "reference": c.get("reference"), "source_id": src, "reason": c.get("reason")})
    rev = ctx["rules"].get("creative_review")
    if rev:
        appr = rev["approved_ad"]
        mm = ctx.get("multimodal") or {}
        if mm.get("approved_ad_variant_id") and mm["approved_ad_variant_id"] != appr:
            repairs.append({"rule": "creative_verdict_disagreement", "model": mm["approved_ad_variant_id"], "frame_review": appr})
        if not any(r["ad_variant_id"] == appr for r in recs):
            repairs.append({"rule": "creative_rec_completed"})
            recs = [r for r in det["creative_recommendations_json"] if r["ad_variant_id"] == appr] + recs
    if not recs and det["creative_recommendations_json"]:
        repairs.append({"rule": "creative_rec_completed"}); recs = det["creative_recommendations_json"]
    # comparisons: tool-computed arm metrics + the model's reading of them
    finds = {f.get("comparison_id"): f for f in out.get("comparison_findings") or []}
    comps = []
    for c in det["comparisons_json"]:
        c = dict(c)
        if c.get("status") == "analyzed":
            f = finds.get(c.get("comparison_id"))
            c["computed"] = c.get("finding")
            if f and f.get("finding"):
                c["finding"] = f["finding"]
                for k in ("clean_single_variable", "informs_today"):
                    if k in f:
                        c[k] = f[k]
            else:
                repairs.append({"rule": "comparison_finding_missing", "id": c.get("comparison_id")})
        elif c.get("status") == "proposed":
            pt = out.get("proposed_test")
            if pt:
                for k in ("arms", "varied", "held_fixed", "decision_rule"):
                    if pt.get(k):
                        c[k] = pt[k]
            else:
                repairs.append({"rule": "requested_test_missing"})
            if "available_for_test_usd" in c:
                c["available_for_test_usd"] = num(unalloc)
                if "estimated_cost_usd" in c:
                    c["fits_budget"] = c["estimated_cost_usd"] <= unalloc + 1e-9
        comps.append(c)
    # rationale
    rat = (out.get("rationale") or "").strip()
    if out.get("pending_evidence_changes_today"):
        repairs.append({"rule": "pending_evidence_claim"})
        rat += " Pending reports settle after the evidence cutoff, so they cannot change today's decision."
    hard = [r for r in repairs if r["rule"] in ("unknown_line", "ineligible_scope", "secondary_limit_fail", "not_fundable", "binding_cap",
                                                 "scope_cap", "shared_cap", "single_complete_block", "over_budget", "objective_suboptimal", "whole_dollars")]
    if hard:
        lines = "; ".join(f"{money(a['allocation_usd'])} to {a['ad_variant_id']} in {a['scope']['scope_id']}" for a in alloc_json) or "nothing"
        why = sorted({r["rule"].replace("_", " ") for r in hard})
        rat += f" Verifier adjustment ({', '.join(why)}): the final booking is {lines}, with {money(unalloc)} unallocated."
    if not rat:
        rat = det["rationale"]
    return {"case_id": req["case_id"], "allocations_json": alloc_json, "unallocated_budget_usd": num(unalloc),
            "decision_metrics_json": det["decision_metrics_json"], "creative_recommendations_json": recs,
            "comparisons_json": comps, "evidence_refs_json": ev, "rationale": rat}


def plan_with_model(data, req):
    ctx = build_context(data, req)
    prompt = ("Evidence bundle (JSON). Plan today's booking for this request.\n" +
              json.dumps(ctx["bundle"], ensure_ascii=False, separators=(",", ":"), default=str))
    out, meta = generate_json([{"text": prompt}], SCHEMA, system=SYSTEM, kind="plan", case_id=req["case_id"])
    allocs, repairs = verify(data, req, ctx, out)
    row = assemble(data, req, ctx, out, allocs, repairs)
    ctx["trace"].log("model_plan", {"model": meta["model"], "input_tokens": meta["input_tokens"]}, out)
    ctx["trace"].log("verify_and_repair", {}, repairs)
    return row, ctx, out, meta, repairs


REWRITE_SCHEMA = {"type": "OBJECT", "properties": {"rationale": S}, "required": ["rationale"]}
HARD = {"unknown_line", "ineligible_scope", "secondary_limit_fail", "not_fundable", "binding_cap", "scope_cap", "shared_cap",
        "single_complete_block", "over_budget", "whole_dollars", "objective_suboptimal"}


def rewrite_rationale(req, model_out, row, repairs):
    """Second model call, only for plans whose booking the verifier changed: explain the booking actually made."""
    final = [{"ad_variant_id": a["ad_variant_id"], "scope_id": a["scope"]["scope_id"], "allocation_usd": a["allocation_usd"]}
             for a in row["allocations_json"]]
    prompt = ("Your earlier plan for this request was checked by a deterministic verifier, which changed the booking.\n"
              f"Request: {json.dumps({k: req[k] for k in ('question', 'as_of', 'budget_usd', 'objective', 'success_event')})}\n"
              f"Your proposed allocations: {json.dumps(model_out.get('allocations'))}\n"
              f"Verifier findings: {json.dumps([r for r in repairs if r['rule'] in HARD], default=str)}\n"
              f"Final verified booking: {json.dumps(final)}; unallocated ${row['unallocated_budget_usd']}\n"
              f"Placement metrics: {json.dumps(row['decision_metrics_json'], default=str)[:6000]}\n"
              f"Your earlier rationale: {model_out.get('rationale')}\n\n"
              "Rewrite the rationale (4-8 sentences, your own words) so it explains the FINAL booking with its numbers, why the "
              "verifier's change was right (e.g. a cheaper qualifying line, a cap, an excluded creative), what was rejected, and "
              "that pending evidence after as_of cannot change today's decision. Use only IDs and numbers shown above.")
    out, meta = generate_json([{"text": prompt}], REWRITE_SCHEMA, kind="rewrite", case_id=req["case_id"], thinking_budget=512)
    return out["rationale"].strip(), meta

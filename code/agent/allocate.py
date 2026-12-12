"""Budget allocation from computed metrics.

The allocator is a constrained greedy over (ad, scope) candidates:
  * a candidate needs a confirmed primary metric and a secondary metric that is
    confirmed and inside the client's limit (pending / unavailable never funds);
  * scope caps are shared by every ad in the scope, ad limits cap one ad, and a
    shared cap stated in the request caps a group of ads together;
  * ranking follows the request objective (cost per outcome, net value per dollar,
    or outcomes per dollar);
  * request-level booking rules (indivisible blocks, full-budget reservations,
    minimum evidence, required creative) are parsed from the question text.
"""
import math
import re

from .rules import parse_rules


def binding_limits(data, req, scope_id, ad_id):
    as_of = req["as_of"]
    out = [l for l in data.limits_by_scope[scope_id]
           if l["ad_id"] == ad_id and l["reported_on"] <= as_of and l["effective_on"] <= as_of]
    return sorted(out, key=lambda l: (l["effective_on"], l["reported_on"], l["limit_id"]))


def future_limits(data, req, scope_id, ad_id):
    as_of = req["as_of"]
    return [l for l in data.limits_by_scope[scope_id]
            if l["ad_id"] == ad_id and not (l["reported_on"] <= as_of and l["effective_on"] <= as_of)]


CONTRIB_RE = re.compile(r"[Cc]ontribution (?:is )?\$([\d.]+)")


def unit_value(req, rules, ad_id, limit):
    """Per-outcome contribution for net_value requests (None if not stated)."""
    v = None
    if ad_id in rules.get("unit_terms", {}):
        v = rules["unit_terms"][ad_id]
    elif limit is not None and CONTRIB_RE.search(limit["reason"] or ""):
        v = float(CONTRIB_RE.search(limit["reason"]).group(1))
    elif req.get("outcome_value_usd"):
        v = float(req["outcome_value_usd"])
    if v is not None and req.get("incentive_cost_usd"):
        v -= float(req["incentive_cost_usd"])
    return v


def candidate_table(data, req, metrics, rules):
    """Annotate every metric row with fundability, caps and the ranking score."""
    budget = float(req["budget_usd"])
    rows = []
    for m in metrics:
        s = data.scopes[m["scope_id"]]
        ad = data.ads.get(m["ad_id"])
        lims = binding_limits(data, req, m["scope_id"], m["ad_id"])
        m["limits"] = lims
        m["future_limits"] = future_limits(data, req, m["scope_id"], m["ad_id"])
        last = lims[-1] if lims else None
        reasons = []
        if not s["eligible"]:
            reasons.append("scope not eligible")
        if not ad or ad["ad_source"] != "campaign" or ad["campaign_id"] != req["campaign_id"]:
            reasons.append("not a campaign ad for this client")
        if m["p_status"] != "confirmed":
            reasons.append(f"primary metric {m['p_status']}")
        if m["s_status"] != "confirmed":
            reasons.append(f"secondary metric {m['s_status']}")
        elif m["meets"] is False:
            reasons.append("secondary metric misses the limit")
        mo = rules.get("min_outcomes")
        if mo is not None and (m["outcomes"] or 0) < mo:
            reasons.append(f"fewer than {mo} confirmed outcomes")
        if m["ad_id"] in rules.get("excluded_ads", set()):
            reasons.append(rules["excluded_reason"].get(m["ad_id"], "creative does not meet the placement requirement"))
        cap = budget
        if last is not None and last["max_spend_usd"] is not None:
            cap = min(cap, last["max_spend_usd"])
            if last["max_spend_usd"] <= 0:
                reasons.append(f"ad limit {last['limit_id']} sets $0")
        m["ad_cap"] = cap
        m["block"] = bool(last is not None and re.search(r"indivisible|No partial|full \$[\d.]+ booking|full-budget", last["reason"] or "", re.I))
        m["block_price"] = last["max_spend_usd"] if m["block"] else None
        # objective score (higher is better)
        uv = unit_value(req, rules, m["ad_id"], last) if req["objective"] == "net_value" else None
        m["unit_value"] = uv
        if m["cpo"]:
            if req["objective"] == "net_value" and uv is not None:
                m["net_value"] = uv * m["outcomes"] - m["spend"]
                m["net_per_dollar"] = uv / m["cpo"] - 1
                m["score"] = m["net_per_dollar"]
                if m["net_per_dollar"] <= 0:
                    reasons.append("non-positive net value per dollar")
            else:
                m["score"] = -m["cpo"]
        else:
            m["score"] = None
        # projections for block / reservation bookings
        if m["block"] and m["block_price"] and m["outcomes"] is not None and m["spend"] > 0:
            proj = math.floor(m["block_price"] / m["spend"] * m["outcomes"] + 1e-9)
            m["projected_outcomes"] = proj
            if req["objective"] == "net_value" and uv is not None:
                m["projected_net"] = round(proj * uv - m["block_price"], 2)
        m["fundable"] = not reasons
        m["blockers"] = reasons
        rows.append(m)
    return rows


def allocate(data, req, metrics, rules=None):
    rules = rules if rules is not None else parse_rules(data, req)
    budget = float(req["budget_usd"])
    rows = candidate_table(data, req, metrics, rules)
    fund = [m for m in rows if m["fundable"] and m["score"] is not None]
    allocs = []
    if rules.get("single_block"):
        blocks = [m for m in fund if m["block"] and m["block_price"] and m["block_price"] <= budget + 1e-9
                  and m["block_price"] <= (data.scopes[m["scope_id"]]["max_spend_usd"] or budget) + 1e-9]
        if req["objective"] == "net_value":
            blocks = [m for m in blocks if m.get("projected_net") is not None and m["projected_net"] > 0]
            blocks.sort(key=lambda m: (-m["projected_net"], -m["score"]))
        else:
            blocks.sort(key=lambda m: (-(m.get("projected_outcomes") or 0), -m["score"]))
        if blocks:
            b = blocks[0]
            allocs.append({"ad_variant_id": b["ad_id"], "scope": {"scope_id": b["scope_id"]},
                           "allocation_usd": _num(b["block_price"])})
        return allocs, round(budget - sum(a["allocation_usd"] for a in allocs), 2), rows
    fund.sort(key=lambda m: (-m["score"], -(m["outcomes"] or 0), m["ad_id"], m["scope_id"]))
    scope_room, left = {}, budget
    group_room = {}
    for m in fund:
        s = data.scopes[m["scope_id"]]
        room = scope_room.setdefault(m["scope_id"], s["max_spend_usd"] if s["max_spend_usd"] is not None else budget)
        cap = m["ad_cap"]
        g = rules.get("shared_cap")
        if g and m["ad_id"] in g["ads"]:
            cap = min(cap, group_room.setdefault("g", g["cap"]))
        amt = math.floor(min(cap, left, room) + 1e-9)
        if amt <= 0:
            continue
        allocs.append({"ad_variant_id": m["ad_id"], "scope": {"scope_id": m["scope_id"]}, "allocation_usd": amt})
        m["allocated"] = amt
        scope_room[m["scope_id"]] = room - amt
        if g and m["ad_id"] in g["ads"]:
            group_room["g"] -= amt
        left -= amt
    return allocs, round(budget - sum(a["allocation_usd"] for a in allocs), 2), rows


def _num(x):
    return int(x) if float(x).is_integer() else round(x, 2)

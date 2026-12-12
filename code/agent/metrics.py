"""Deterministic metric computation under the as_of cutoff rule."""


def visible(rep, as_of):
    return rep["reported_on"] <= as_of


def latest_report(reports, as_of, key_ok):
    """Return (status, report) for the latest snapshot visible at as_of.

    confirmed   -> visible snapshot with a value whose settles_on is null/<= as_of
    pending     -> a snapshot exists but the visible one is unsettled, or all are after as_of
    unavailable -> no record at all
    """
    cands = [r for r in reports if key_ok(r)]
    if not cands:
        return "unavailable", None
    vis = sorted([r for r in cands if visible(r, as_of)], key=lambda r: r["reported_on"])
    if not vis:
        return "pending", sorted(cands, key=lambda r: r["reported_on"])[0]
    r = vis[-1]
    if r.get("settles_on") and r["settles_on"] > as_of:
        return "pending", r
    return "confirmed", r


def r2(x):
    return None if x is None else round(x + 0.0, 2)


def ad_scope_metrics(data, req, ad_id, scope_id, deliveries):
    as_of = req["as_of"]
    event = req["success_event"]
    metric = req["secondary_metric"]
    spend = sum(d["spend_usd"] for d in deliveries)
    out_status, outs, out_reps = "confirmed", 0, []
    sec_status, num, den, sec_reps = "confirmed", 0, 0, []
    for d in deliveries:
        st, rep = latest_report(data.outcomes_by_delivery[d["delivery_id"]], as_of,
                                lambda r: r["event"] == event)
        out_reps.append((st, rep))
        if st == "confirmed" and rep["count"] is not None:
            outs += rep["count"]
        elif st == "pending" and out_status == "confirmed":
            out_status = "pending"
        elif st == "unavailable" or (st == "confirmed" and rep["count"] is None):
            out_status = "unavailable" if out_status != "pending" else out_status
        st2, rep2 = latest_report(data.secondary_by_delivery[d["delivery_id"]], as_of,
                                  lambda r: r["metric"] == metric)
        sec_reps.append((st2, rep2))
        if st2 == "confirmed" and rep2["numerator"] is not None:
            num += rep2["numerator"]
            den += rep2["denominator"] or 0
        elif st2 == "pending" and sec_status == "confirmed":
            sec_status = "pending"
        elif st2 != "pending":
            sec_status = "unavailable" if sec_status != "pending" else sec_status
    # primary
    if out_status != "confirmed":
        cpo = None
        p_status = out_status
    elif outs == 0:
        cpo, p_status = None, "unavailable"
    else:
        cpo, p_status = spend / outs, "confirmed"
    if sec_status == "confirmed" and den == 0:
        sec_status = "unavailable"
    rate = 100.0 * num / den if sec_status == "confirmed" else None
    limit = float(req["secondary_limit_pct"])
    op = req["secondary_operator"]
    meets = None
    if rate is not None:
        meets = rate <= limit + 1e-9 if op == "<=" else rate < limit if op == "<" else \
            rate >= limit if op == ">=" else rate > limit
    return {
        "ad_id": ad_id, "scope_id": scope_id, "spend": spend,
        "outcomes": outs if out_status == "confirmed" else None,
        "out_status": out_status, "cpo": cpo, "p_status": p_status,
        "num": num if sec_status == "confirmed" else None,
        "den": den if sec_status == "confirmed" else (sec_reps[0][1] or {}).get("denominator") if sec_reps else None,
        "rate": rate, "s_status": sec_status, "meets": meets,
        "deliveries": deliveries, "out_reps": out_reps, "sec_reps": sec_reps,
    }


def case_metrics(data, req, include_ineligible=False):
    rows = []
    for s in data.scopes_by_case[req["case_id"]]:
        if not include_ineligible and not s["eligible"]:
            continue
        by_ad = {}
        for d in data.deliveries_by_scope[s["scope_id"]]:
            if d["delivery_date"] > req["as_of"]:
                continue
            by_ad.setdefault(d["ad_id"], []).append(d)
        for ad_id, ds in by_ad.items():
            rows.append(ad_scope_metrics(data, req, ad_id, s["scope_id"], ds))
    return rows

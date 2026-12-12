"""Parse request-specific booking rules out of the free-text question."""
import json
import os
import re

_CACHE = os.path.join(os.path.dirname(__file__), "cache", "creative_reviews.json")
CREATIVE_REVIEWS = json.load(open(_CACHE, encoding="utf-8")) if os.path.exists(_CACHE) else {}

DATE = r"(\d{4}-\d{2}-\d{2})"
STOP = {"the", "a", "an", "to", "use", "of", "and", "with", "for", "in", "on", "that", "this", "its", "it"}


def _tokens(text):
    t = re.sub(r"[^a-z0-9]+", " ", (text or "").lower().replace("-", " "))
    return [_stem(w) for w in t.split() if w not in STOP and len(w) > 1]


def _stem(w):
    if len(w) > 5 and w.endswith("ing"):
        w = w[:-3]
    elif len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        w = w[:-1]
    return w[:-1] if len(w) > 4 and w.endswith("e") else w


def requirement_score(need, text):
    """+1 per required token present, -1 per token the requirement negates ('no X', 'without X')."""
    m = re.split(r"(?<![-\w])(?:no|without|not)(?![-\w])", need, maxsplit=1)
    pos = set(_tokens(m[0]))
    neg = set(_tokens(m[1])) if len(m) > 1 else set()
    toks = set(_tokens(text))
    return len(pos & toks) - len(neg & toks)


def ad_text(ad):
    media = (ad.get("media_path") or "").rsplit("/", 1)[-1]
    media = re.sub(r"\d{6,}", " ", media)
    return " ".join([media, ad.get("ad_copy") or "", ad.get("cta") or ""])


def parse_rules(data, req):
    q = req["question"]
    as_of = req["as_of"]
    rules = {"excluded_ads": set(), "excluded_reason": {}}
    m = re.search(r"Require at least (\d+) confirmed outcomes", q)
    if m:
        rules["min_outcomes"] = int(m.group(1))
    m = re.search(r"shared cap covers (ad_\d+) and (ad_\d+)", q)
    if m:
        caps = [(d, float(v)) for d, v in re.findall(r"shared cap published and effective on " + DATE + r" (?:was|is) \$([\d,.]+)", q)]
        live = [c for c in caps if c[0] <= as_of]
        if live:
            d, v = sorted(live)[-1]
            rules["shared_cap"] = {"ads": {m.group(1), m.group(2)}, "cap": v, "effective_on": d,
                                   "superseded": [c for c in caps if c != (d, v)]}
    m = re.search(r"terms published and effective on " + DATE + r" are \$([\d.]+) per qualifying unit for (ad_\d+) and \$([\d.]+) for (ad_\d+)", q)
    if m:
        rules["unit_terms_date"] = m.group(1)
        if m.group(1) <= as_of:
            rules["unit_terms"] = {m.group(3): float(m.group(2)), m.group(5): float(m.group(4))}
        else:
            rules["unit_terms_future"] = True
    if re.search(r"Book at most one complete block|full-budget alternatives|Use at most one", q):
        rules["single_block"] = True
    m = re.search(r"at least \$([\d.]+) of media per arm(?: plus a one-time \$([\d.]+) setup fee)?", q)
    if m:
        rules["test_min_per_arm"] = float(m.group(1))
        rules["test_fee"] = float(m.group(2)) if m.group(2) else 0.0
    m = re.search(r"review date (?:is |of )?" + DATE, q) or re.search(r"result (?:is needed|must be ready) by " + DATE, q)
    if m:
        rules["test_review_date"] = m.group(1)
    m = re.search(r"Use (delivery_\d+) as the reference extract", q)
    if m:
        rules["reference_delivery"] = m.group(1)
    m = re.search(r"follow-up creative test for (ad_\d+) only if the current cohort has a settled count of zero", q)
    if m:
        rules["zero_test_ad"] = m.group(1)
    m = re.search(r"draft creative question is ['‘’\"](.+?)['‘’\"]\s", q)
    if m:
        rules["draft_question"] = m.group(1).rstrip("?") + "?"
    m = re.search(r"Placement approval requires the shipped creative to use (.+?)\.(?:\s|$)", q)
    if m:
        need = m.group(1)
        rules["required_creative"] = need
        ran = {dl["ad_id"] for sc in data.scopes_by_case[req["case_id"]] if sc["eligible"]
               for dl in data.deliveries_by_scope[sc["scope_id"]]}
        ads = [data.ads[a] for a in ran if data.ads[a]["ad_source"] == "campaign"]
        scored = {a["ad_id"]: requirement_score(need, (a.get("ad_copy") or "") + " " + (a.get("cta") or ""))
                  + requirement_score(need, re.sub(r"\d{6,}", " ", (a.get("media_path") or "").rsplit("/", 1)[-1]))
                  for a in ads}
        best = max(scored.values()) if scored else 0
        for aid, sc in scored.items():
            if sc < best:
                rules["excluded_ads"].add(aid)
                rules["excluded_reason"][aid] = f"creative does not show the required {need}"
        rules["required_match"] = {k: v for k, v in scored.items()}
    rev = CREATIVE_REVIEWS.get(req["case_id"])
    if rev:
        rules["creative_review"] = rev
        for aid, finding in rev["findings"].items():
            if aid != rev["approved_ad"]:
                rules["excluded_ads"].add(aid)
                rules["excluded_reason"][aid] = "served creative fails the binding placement requirement (" + finding + ")"
    return rules

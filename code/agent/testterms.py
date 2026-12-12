"""Parse signed experiment quotes (ad_limits reasons) and check cost, sample and timing."""
import math
import re
from datetime import date, timedelta

WORDS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                      "september", "october", "november", "december"], 1)}


def _n(s):
    s = s.lower()
    return WORDS[s] if s in WORDS else int(s)


def parse_date(text, year):
    m = re.search(r"(\d{4}-\d{2}-\d{2})", text)
    if m:
        return date.fromisoformat(m.group(1))
    m = re.search(r"\b(" + "|".join(MONTHS) + r")\s+(\d{1,2})\b", text, re.I)
    if m:
        return date(year, MONTHS[m.group(1).lower()], int(m.group(2)))
    return None


def _slot(text):
    s = {}
    m = re.search(r"\$([\d.]+) (?:for each arm|per arm)", text) or re.search(r"Media is \$([\d.]+) per arm", text)
    if m:
        s["per_arm"] = float(m.group(1))
    m = re.search(r"costs \$([\d.]+) total", text)
    if m:
        s["total"] = float(m.group(1))
    m = re.search(r"setup is \$([\d.]+) once|\$([\d.]+) setup", text)
    s["fee"] = float(next(g for g in m.groups() if g)) if m else 0.0
    m = re.search(r"(?:must book|takes|needs) (\d+)[^.,]*?(?:per arm|distinct|unique|assigned)", text)
    if m:
        s["required"] = int(m.group(1))
    m = re.search(r"(\d+) (?:available|approved unique users) per arm", text)
    if m:
        s["available"] = int(m.group(1))
    m = re.search(r"(\d+) assigned per arm per day|assign (\d+) per arm each day|deliver(?:s)? (\d+) per arm per day", text)
    if m:
        s["per_day"] = int(next(g for g in m.groups() if g))
    return s


def parse_terms(reason, year):
    if not re.search(r"per arm|each arm", reason):
        return None
    t = {"slots": []}
    m = re.search(r"[Aa]llow (\w+) (?:more )?days? after delivery", reason)
    t["review_days"] = _n(m.group(1)) if m else 0
    m = re.search(r"(?:test slot is|begins|Start) ([A-Z][a-z]+ \d{1,2}|\d{4}-\d{2}-\d{2})", reason)
    t["start"] = parse_date(m.group(1), year) if m else None
    named = re.findall(r"([A-Z][a-z]+) costs \$[\d.]+ total[^.]*\.", reason)
    if named:
        for name in named:
            seg = re.search(name + r" costs .*?\.(?=\s+[A-Z]|$)", reason).group(0)
            s = _slot(seg)
            s["name"] = name
            t["slots"].append(s)
    else:
        s = _slot(reason)
        s["name"] = "signed slot"
        t["slots"].append(s)
    return t


def evaluate(terms, available_usd, deadline):
    out = []
    for s in terms["slots"]:
        cost = s.get("total", 2 * s.get("per_arm", 0) + s.get("fee", 0.0))
        r = {"slot": s["name"], "estimated_cost_usd": round(cost, 2), "fits_budget": cost <= available_usd + 1e-9}
        if "required" in s:
            r["required_per_arm"] = s["required"]
        if "available" in s:
            r["available_per_arm"] = s["available"]
            r["sample_feasible"] = s.get("required", 0) <= s["available"]
        if terms.get("start") and s.get("per_day") and s.get("required"):
            days = math.ceil(s["required"] / s["per_day"])
            res = terms["start"] + timedelta(days=days + terms["review_days"])
            r.update({"start_date": terms["start"].isoformat(), "delivery_days": days, "review_days": terms["review_days"],
                      "result_date": res.isoformat()})
            if deadline:
                r["fits_deadline"] = res <= deadline
        r["feasible"] = r["fits_budget"] and r.get("sample_feasible", True) and r.get("fits_deadline", True)
        out.append(r)
    return out

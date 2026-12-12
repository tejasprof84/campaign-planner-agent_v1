"""Multimodal creative review with Gemini: send the real image / video bytes for each arm.

Used for the "go live today" questions whose answer turns on what the served creative shows.
One call per case (all arms attached), cached on disk per case and ad so each asset is
analysed once. The frame-by-frame cache in creative_reviews.json is the warm start and the
verifier's reference; disagreements are recorded, not hidden.
"""
import json, os, re, threading
from .llm import generate_json, inline_part
from .data import DATASET

CACHE = os.path.join(os.path.dirname(__file__), "cache", "gemini_creative")
_lock = threading.Lock()
MIME = {".mp4": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm", ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp", ".gif": "image/gif"}

SCHEMA = {"type": "OBJECT", "properties": {
    "requirement": {"type": "STRING"},
    "arms": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
        "ad_variant_id": {"type": "STRING"},
        "meets_requirement": {"type": "BOOLEAN"},
        "timestamp": {"type": "STRING", "description": "mm:ss.s or mm:ss.s-mm:ss.s inside the played window, or 'still'"},
        "what_is_visible": {"type": "STRING"},
        "reason": {"type": "STRING"}},
        "required": ["ad_variant_id", "meets_requirement", "timestamp", "what_is_visible", "reason"]}},
    "approved_ad_variant_id": {"type": "STRING", "nullable": True}},
    "required": ["requirement", "arms", "approved_ad_variant_id"]}


def _window(finding):
    m = re.match(r"(\d\d:\d\d(?:\.\d)?)\u2013(\d\d:\d\d(?:\.\d)?)", finding or "")
    return (m.group(1), m.group(2)) if m else None


def review_case(data, req, rev):
    """rev: the cached review for this case (arms + played windows). Returns the Gemini verdict dict."""
    os.makedirs(CACHE, exist_ok=True)
    path = os.path.join(CACHE, f"{req['case_id']}.json")
    if os.path.exists(path):
        return json.load(open(path, encoding="utf-8"))
    parts = [{"text": (
        "You are reviewing ad creatives for a placement approval. The client's question is:\n"
        f"\"{req['question']}\"\n\n"
        "Identify the creative requirement the placement imposes, then judge each arm ONLY on what is "
        "visible or audible inside the window that actually played (given per arm). Cite a timestamp "
        "inside that window. Approve exactly the arm(s) whose played creative meets the requirement; "
        "if none does, set approved_ad_variant_id to null.")}]
    for aid in sorted(rev["findings"]):
        ad = data.ads[aid]
        mp = ad.get("media_path") or ""
        f = os.path.join(DATASET, mp.replace("dataset/", "", 1)) if mp else None
        if f and not os.path.exists(f):
            f = os.path.join(os.path.dirname(DATASET), mp)
        w = _window(rev["findings"][aid])
        parts.append({"text": f"\nArm {aid}. Ad copy: {ad.get('ad_copy')!r}. CTA: {ad.get('cta')!r}. "
                              + (f"Played window: {w[0]} to {w[1]} (judge only this span)." if w else "Asset is a still image.")})
        if f and os.path.exists(f):
            ext = os.path.splitext(f)[1].lower()
            parts.append(inline_part(f, MIME.get(ext, "application/octet-stream")))
    out, meta = generate_json(parts, SCHEMA, kind="creative_multimodal", case_id=req["case_id"], thinking_budget=2048, temperature=0.1,
                            models=["gemini-3.5-flash", "gemini-3.6-flash", "gemini-3-flash-preview", "gemini-3.5-flash-lite"])
    out["_meta"] = meta
    with _lock, open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=1)
    return out

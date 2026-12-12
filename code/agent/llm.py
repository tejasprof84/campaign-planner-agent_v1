"""Minimal Gemini REST client: structured JSON output, retry/backoff, token accounting.

The key is read from the GEMINI_API_KEY environment variable (or, on Windows, the user
environment in the registry, so `setx GEMINI_API_KEY ...` works without restarting the
shell). It is never written, printed or logged.
"""
import base64, json, os, random, threading, time
import requests

API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
MODEL = os.environ.get("MODEL") or os.environ.get("GEMINI_MODEL") or "gemini-3.5-flash-lite"
FALLBACK_MODELS = [m for m in (os.environ.get("GEMINI_FALLBACK_MODELS") or "gemini-3.1-flash-lite,gemma-4-31b-it,gemma-4-26b-a4b-it").split(",") if m]
# USD per 1M tokens (paid-tier list price; free tier costs $0). Used only for the estimate in usage_report.md.
PRICES = {"gemini-3.8-flash": (0.30, 2.50), "gemini-3.5-flash": (0.30, 2.50), "gemini-3.6-flash": (0.30, 2.50), "gemini-3-flash-preview": (0.30, 2.50), "gemini-3.5-flash-lite": (0.10, 0.40), "gemini-3.1-flash-lite": (0.10, 0.40), "gemma-4-31b-it": (0.0, 0.0), "gemma-4-26b-a4b-it": (0.0, 0.0)}  # assumed: same list price as the 2.5 Flash / Flash-Lite tiers


def api_key():
    k = os.environ.get("GEMINI_API_KEY")
    if not k and os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as h:
                k = winreg.QueryValueEx(h, "GEMINI_API_KEY")[0]
        except OSError:
            k = None
    return k


class QuotaExhausted(Exception):
    pass


class Usage:
    def __init__(self):
        self.lock = threading.Lock()
        self.calls = []          # one dict per successful call

    def add(self, **kw):
        with self.lock:
            self.calls.append(kw)

    def summary(self):
        with self.lock:
            calls = list(self.calls)
        by = {}
        for c in calls:
            b = by.setdefault((c["model"], c["kind"]), {"calls": 0, "input_tokens": 0, "output_tokens": 0, "thinking_tokens": 0, "retries": 0})
            b["calls"] += 1
            b["input_tokens"] += c["input_tokens"]
            b["output_tokens"] += c["output_tokens"]
            b["thinking_tokens"] += c["thinking_tokens"]
            b["retries"] += c["retries"]
        return calls, by


USAGE = Usage()
_dead_models = set()
_dead_lock = threading.Lock()


def _post(model, body, timeout=180):
    return requests.post(API.format(model=model), headers={"x-goog-api-key": api_key(), "Content-Type": "application/json"},
                         data=json.dumps(body), timeout=timeout)


def generate_json(parts, schema, *, system=None, kind="plan", case_id=None, max_attempts=5, thinking_budget=1024, temperature=0.4, models=None):
    """Call Gemini and return (parsed_json, meta). Falls through FALLBACK_MODELS when a model's daily quota is gone."""
    if not api_key():
        raise RuntimeError("GEMINI_API_KEY is not set")
    body = {"contents": [{"role": "user", "parts": parts}],
            "generationConfig": {"responseMimeType": "application/json", "responseSchema": schema,
                                 "temperature": temperature, "thinkingConfig": {"thinkingBudget": thinking_budget}}}
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    last = None
    chain = models or ([MODEL] + [m for m in FALLBACK_MODELS if m != MODEL])
    for model in chain:
        if model in _dead_models:
            continue
        b = dict(body)
        if model.startswith("gemma"):  # Gemma: no thinking budget parameter
            b["generationConfig"] = {k: v for k, v in body["generationConfig"].items() if k != "thinkingConfig"}
        retries = 0
        for attempt in range(max_attempts):
            t0 = time.time()
            try:
                r = _post(model, b)
            except requests.RequestException as e:
                last = f"network: {type(e).__name__}"
                retries += 1
                time.sleep(min(60, 2 ** attempt + random.random() * 2))
                continue
            if r.status_code == 200:
                js = r.json()
                um = js.get("usageMetadata", {})
                try:
                    text = "".join(p.get("text", "") for p in js["candidates"][0]["content"]["parts"] if not p.get("thought"))
                    out = json.loads(text)
                except Exception as e:  # malformed / blocked: retry once more like a 5xx
                    last = f"parse: {type(e).__name__}: {str(js.get('candidates', [{}])[0].get('finishReason'))}"
                    retries += 1
                    continue
                meta = {"model": model, "model_version": js.get("modelVersion"), "kind": kind, "case_id": case_id,
                        "input_tokens": um.get("promptTokenCount", 0),
                        "output_tokens": um.get("candidatesTokenCount", 0) + um.get("thoughtsTokenCount", 0),
                        "thinking_tokens": um.get("thoughtsTokenCount", 0),
                        "retries": retries, "latency_s": round(time.time() - t0, 2)}
                USAGE.add(**meta)
                return out, meta
            msg = r.text[:400]
            last = f"http {r.status_code}: {msg[:160]}"
            if r.status_code == 429 and ("PerDay" in msg or "per day" in msg.lower() or "daily" in msg.lower()):
                with _dead_lock:
                    _dead_models.add(model)
                break                      # daily cap: try the next model
            if r.status_code in (429, 500, 502, 503, 504):
                retries += 1
                wait = 2 ** attempt * 2 + random.random() * 3
                try:  # honour server retry hint when present
                    for det in r.json().get("error", {}).get("details", []):
                        if det.get("retryDelay"):
                            wait = max(wait, float(det["retryDelay"].rstrip("s")) + random.random())
                except Exception:
                    pass
                time.sleep(min(wait, 90))
                continue
            break                          # 4xx other than 429: not retryable
    if all(m in _dead_models for m in chain):
        raise QuotaExhausted(last)
    raise RuntimeError(last or "model call failed")


def inline_part(path, mime):
    with open(path, "rb") as f:
        return {"inlineData": {"mimeType": mime, "data": base64.b64encode(f.read()).decode()}}


def cost_usd(model, inp, out):
    pi, po = PRICES.get(model, PRICES["gemini-3.8-flash"])
    return inp / 1e6 * pi + out / 1e6 * po

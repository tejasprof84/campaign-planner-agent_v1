"""Write code/evaluation/usage_report.md from code/runs/run_summary.json (real token counts from usageMetadata)."""
import json, os, sys
from collections import defaultdict
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from agent.llm import cost_usd, PRICES

S = json.load(open(os.path.join(HERE, "..", "runs", "run_summary.json"), encoding="utf-8"))
calls = [dict(c, kind=c.get("kind", "plan")) for c in S["calls"]] + [dict(c, kind="creative_multimodal") for c in S["multimodal_calls"]]
agg = defaultdict(lambda: {"calls": 0, "in": 0, "out": 0, "think": 0, "retries": 0, "lat": 0.0})
for c in calls:
    a = agg[(c["model"], c["kind"])]
    a["calls"] += 1; a["in"] += c["input_tokens"]; a["out"] += c["output_tokens"]
    a["think"] += c.get("thinking_tokens", 0); a["retries"] += c.get("retries", 0); a["lat"] += c.get("latency_s", 0)
n = S["requests"]
tin = sum(a["in"] for a in agg.values()); tout = sum(a["out"] for a in agg.values())
cost = sum(cost_usd(m, a["in"], a["out"]) for (m, _), a in agg.items())
ncalls = sum(a["calls"] for a in agg.values())
L = ["# Usage report", "",
     "Token counts are the `usageMetadata` values Gemini returned on every successful call of the scored run",
     "(`python code/main.py`), accumulated in `code/runs/run_summary.json`. Output tokens include thinking tokens.", "",
     "| provider | model | call type | calls | input tokens | output tokens (of which thinking) | retries | avg latency s | est. cost USD |",
     "|---|---|---|---|---|---|---|---|---|"]
for (m, k), a in sorted(agg.items()):
    L.append(f"| Google Gemini API | {m} | {k} | {a['calls']} | {a['in']:,} | {a['out']:,} ({a['think']:,}) | {a['retries']} | "
             f"{a['lat'] / max(a['calls'], 1):.1f} | ${cost_usd(m, a['in'], a['out']):.4f} |")
L += ["", f"- Requests: {n}; plans written by the model: {S['model_cases']}; deterministic fallback after retries: {len(S['fallback_cases'])}"
      + (f" ({', '.join(S['fallback_cases'])})" if S["fallback_cases"] else ""),
      f"- Total calls: {ncalls}; input tokens {tin:,}; output tokens {tout:,}",
      f"- Average per request (over {n}): {tin / n:,.0f} input, {tout / n:,.0f} output tokens, {ncalls / n:.2f} calls",
      f"- Estimated total cost at paid-tier list prices: ${cost:.4f} (${cost / n:.5f} per request). On the free tier the charge is $0.",
      f"- Prices used (USD per 1M input/output tokens): " + "; ".join(f"{m} {p[0]}/{p[1]}" for m, p in PRICES.items()),
      f"- Model plans repaired by the deterministic verifier: see `evaluation.md` (section *Model planner vs deterministic verifier*).",
      "", "## Development-time model use (not part of the scored run)", "",
      "- Claude (claude-opus-5-5, Claude Code) wrote the code and produced the frame-by-frame creative reviews in",
      "  `code/agent/cache/creative_reviews.json`, which the verifier uses as the reference for the 30 go-live placement cases.",
      "- Gemini multimodal calls on the real image/video files are cached per case in `code/agent/cache/gemini_creative/`;",
      "  a re-run reuses them (cached calls are counted once, in the run that made them)."]
open(os.path.join(HERE, "usage_report.md"), "w", encoding="utf-8", newline="\n").write("\n".join(L) + "\n")
print("\n".join(L[5:5 + len(agg) + 7]))

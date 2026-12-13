# Are the Campaigns Working? — campaign-planning agent

An AI planning agent: **Gemini plans, deterministic tools verify.** For each marketing request the
tools assemble a source-tagged evidence bundle under the `as_of` cutoff; one Gemini call decides the
booking and writes the rationale, creative recommendations and comparison findings; the deterministic
layer then verifies the model's plan against every hard constraint, repairs violations and counts
each repair. An independent evaluator re-derives and checks every plan.

## Setup and run

Requirements: Python 3.10+, `requests`, and a Gemini API key in the environment
(`setx GEMINI_API_KEY ...` on Windows / `export GEMINI_API_KEY=...`; it is never written to disk).
`opencv-python` + `numpy` are needed only for the optional creative contact-sheet tool.

```bash
# from the repository root (dataset/ must be present)
python code/main.py --limit 20           # smoke test
python code/main.py                      # -> output.csv (repo root) + code/traces/<case_id>.json
python code/repair_pass.py && python code/main.py   # rewrite rationales of repaired plans, re-assemble (no new plan calls)
python code/evaluation/usage.py          # -> code/evaluation/usage_report.md (real token counts)
python code/main.py --mode det           # deterministic planner only (no model calls)
python code/evaluation/main.py --calibrate   # -> code/evaluation/evaluation.md
python code/harness.py                   # sample decision-metric check (270/270)
python code/alloc_check.py               # sample allocation check (37/37)
```

`pip install -r code/requirements.txt` installs the optional tool dependencies.

## Model as planner, tools as verifier

| Stage | Module | What happens |
|---|---|---|
| Evidence bundle | `agent/llm_planner.py: build_context` | Every campaign placement with spend, confirmed outcomes, cost per outcome, secondary rate and limit check, binding cap, pending reports with settle dates, limits not yet binding, completed A/B arms, video-segment observations, peer ads, parsed booking rules and test quotes, each tagged with its `source_id`. |
| Multimodal creative review | `agent/creative_mm.py` | For the 30 go-live placement questions, the real video/image bytes of each arm go to Gemini with the played window; verdicts are cached per case. |
| Plan (1 call per case) | `agent/llm_planner.py: plan_with_model` | Gemini (structured JSON output with a response schema) returns allocations, creative recommendations, comparison findings, proposed test, the source_ids it relied on, and the rationale. |
| Verify and repair | `agent/llm_planner.py: verify/assemble` | Unknown/ineligible/unfundable lines dropped, secondary-limit failures dropped, binding/scope/shared caps clamped, whole dollars, single-block rules, budget reconciliation, invented IDs removed, objective optimality checked against the deterministic optimum; each repair recorded by rule. |
| Rewrite (repaired cases only) | `repair_pass.py` | When the booking changed, a second call rewrites the rationale for the verified booking. |
| Resilience | `main.py`, `agent/llm.py` | Thread pool (8), retry with backoff on 429/5xx, model chain when a daily free-tier quota runs out, per-case checkpoints in `code/runs/checkpoints/` (restart skips finished cases), deterministic fallback per case. |

Models: `gemini-3.5-flash-lite` for planning (chain: `gemini-3.1-flash-lite`, `gemma-4-31b-it`); the
first 14 cases were planned with `gemini-3.8-flash` before its 20-request/day free-tier quota ran out;
multimodal review uses `gemini-3.5-flash` (chain: 3.6-flash, 3-flash-preview). The model used for each
case is in its trace. Repair rates are in `evaluation/evaluation.md`, tokens and cost in `evaluation/usage_report.md`.

## How the deterministic tools work

`code/agent/` is a tool pipeline; every call is logged per case in `code/traces/`.

| Step (tool) | Module | What it does |
|---|---|---|
| get_brief | `data.py` | Loads briefs keyed by the Campaign ID written inside each brief (not the filename). |
| get_scopes | `data.py` | Case scopes with eligibility and caps. |
| query_performance | `metrics.py` | Per ad x scope: spend, qualifying outcomes (`success_event`), secondary rate, under the cutoff rule below. |
| parse_rules | `rules.py` | Booking rules stated in the question: shared caps with effective dates, minimum evidence, signed per-unit contribution terms, single complete blocks / full-budget reservations, placement-approval creative requirements, reference extracts, zero-count test triggers, test pricing. |
| allocate | `allocate.py` | Constrained greedy: shared scope caps, ad limits binding at `as_of`, request-level shared caps; ranks by objective. Single-block mode projects floor(price / historical spend x outcomes). |
| analyze_comparisons | `planner.py` | Completed A/B tests visible at `as_of`, per-arm spend, outcomes, CPO, secondary rate, which arms pass, whether the change is isolated. |
| inspect_creative | `planner.py`, `cache/` | Video-segment CTA rates (timestamps), cached vision reviews of played windows, required-creative matching, peer reference extracts. |
| propose_test | `planner.py`, `testterms.py` | Follow-up A/B design, decision rule, and feasibility from signed quotes: cost (2 arms + fees) vs post-rollout balance, sample per arm vs roster, result date (start + delivery days + review days) vs the stated deadline. |

### Cutoff rule (`as_of`)
- **confirmed**: the latest snapshot with `reported_on <= as_of` has a value and `settles_on` is null or `<= as_of`.
- **pending**: a record exists but the visible snapshot is unsettled or all snapshots are later; value `null`, and the rationale says it cannot change today's decision.
- **unavailable**: no record, or a zero denominator / zero outcomes for a cost.
- An ad limit binds only when both `reported_on` and `effective_on` are `<= as_of`; the latest binding limit supersedes earlier ones.

### Objectives
- `cost_per_outcome`: spend / confirmed qualifying outcomes; cheapest passing line first.
- `net_value`: unit contribution (question terms if effective by `as_of`, else signed limit terms, else `outcome_value_usd`) minus per-order incentive; ranked by net contribution per dollar; never funds non-positive value.
- `max_confirmed_outcomes`: outcomes per dollar; block bookings use the projected whole-outcome count.

A line is fundable only with a confirmed primary and a confirmed secondary inside the limit.
Ineligible scopes, peer ads, creatives failing a placement requirement, and options below a minimum-evidence rule are never funded. Leftover budget stays unallocated.

### How comparisons are used
Completed tests are reported arm by arm with the counts behind each metric. An element gets credit only when the test isolates it (randomized, other elements held fixed); otherwise the result credits the full ad. Proposed tests never change today's allocation; their cost is checked against the balance after the rollout (`unallocated_budget_usd` is rollout-only).

### Creative inspection (multimodal)
For "go live today" requests the binding limit names a visual requirement and the A/B arms played different windows of a video, or different stills. `tools/contact_sheet.py` renders the exact played window from `video_segment_metrics`. These sheets were inspected once during development with Claude, and the verdicts with timestamps are cached in `agent/cache/creative_reviews.json` (rebuild with `tools/build_creative_cache.py`). The scored run reads the cache, so it needs no model calls and is fully reproducible.

## Evaluator
`code/evaluation/main.py` does not import the agent's metric or allocation code. It re-reads the sqlite files with its own SQL and checks each case:
- **Evidence**: brief found, cited IDs exist, no post-cutoff report used as confirmed, allocations only in eligible case scopes with campaign ads.
- **Reasoning**: every decision metric recomputed (value, status, meets_limit, net value); analyzed comparisons visible at the cutoff; proposed tests have decision rules, and the cost fields reconcile with the balance.
- **Decision**: budget reconciles; scope caps, binding ad limits and stated shared caps respected; funded lines pass the secondary limit; minimum-evidence rules respected; no strictly better qualifying line left with room.

Calibration: it passes all 37 official worked plans and caught 45/45 seeded faults in a mutation test.

## Reproducibility
There are no model calls, no randomness and no network access in the run. The same inputs give a byte-identical `output.csv`. See `evaluation/usage_report.md`.

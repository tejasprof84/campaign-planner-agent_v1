# Usage report

Token counts are the `usageMetadata` values Gemini returned on every successful call of the scored run
(`python code/main.py`), accumulated in `code/runs/run_summary.json`. Output tokens include thinking tokens.

| provider | model | call type | calls | input tokens | output tokens (of which thinking) | retries | avg latency s | est. cost USD |
|---|---|---|---|---|---|---|---|---|
| Google Gemini API | gemini-3-flash-preview | creative_multimodal | 9 | 27,310 | 2,570 (0) | 0 | 4.0 | $0.0146 |
| Google Gemini API | gemini-3.1-flash-lite | plan | 6 | 14,666 | 6,158 (2,659) | 0 | 4.3 | $0.0039 |
| Google Gemini API | gemini-3.1-flash-lite | rewrite | 35 | 34,626 | 11,713 (4,528) | 0 | 2.2 | $0.0081 |
| Google Gemini API | gemini-3.5-flash | creative_multimodal | 21 | 78,614 | 7,728 (1,424) | 2 | 4.1 | $0.0429 |
| Google Gemini API | gemini-3.5-flash-lite | plan | 480 | 1,112,075 | 1,041,790 (740,576) | 140 | 6.0 | $0.5279 |
| Google Gemini API | gemini-3.5-flash-lite | rewrite | 11 | 10,269 | 2,037 (0) | 0 | 1.6 | $0.0018 |
| Google Gemini API | gemini-3.8-flash | plan | 14 | 29,741 | 10,478 (0) | 7 | 31.9 | $0.0351 |

- Requests: 500; plans written by the model: 500; deterministic fallback after retries: 0
- Total calls: 576; input tokens 1,307,301; output tokens 1,082,474
- Average per request (over 500): 2,615 input, 2,165 output tokens, 1.15 calls
- Estimated total cost at paid-tier list prices: $0.6345 ($0.00127 per request). On the free tier the charge is $0.
- Prices used (USD per 1M input/output tokens): gemini-3.8-flash 0.3/2.5; gemini-3.5-flash 0.3/2.5; gemini-3.6-flash 0.3/2.5; gemini-3-flash-preview 0.3/2.5; gemini-3.5-flash-lite 0.1/0.4; gemini-3.1-flash-lite 0.1/0.4; gemma-4-31b-it 0.0/0.0; gemma-4-26b-a4b-it 0.0/0.0
- Model plans repaired by the deterministic verifier: see `evaluation.md` (section *Model planner vs deterministic verifier*).

## Development-time model use (not part of the scored run)

- Claude (claude-opus-5-5, Claude Code) wrote the code and produced the frame-by-frame creative reviews in
  `code/agent/cache/creative_reviews.json`, which the verifier uses as the reference for the 30 go-live placement cases.
- Gemini multimodal calls on the real image/video files are cached per case in `code/agent/cache/gemini_creative/`;
  a re-run reuses them (cached calls are counted once, in the run that made them).

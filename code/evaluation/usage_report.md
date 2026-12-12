# Token usage and cost report

Run covered: the final full-dataset run that produced the submitted `output.csv`
(`python code/main.py`, 500 scored requests from `dataset/marketing_requests.csv`).

## Model calls in the scored run

| Provider | Model | Model calls | Input tokens | Output tokens | Total tokens | Estimated cost (USD) |
|---|---|---|---|---|---|---|
| — (none) | — | 0 | 0 | 0 | 0 | 0.00 |
| **Total** | | **0** | **0** | **0** | **0** | **0.00** |

- Requests in the run: 500
- Average tokens per request: 0
- Estimated cost per request: $0.00
- Wall-clock time of the full run: about 1 second on a laptop CPU.

## Why the scored run uses no model calls

The agent is a deterministic tool pipeline (brief lookup, scope/eligibility lookup,
cutoff-aware performance queries, rule parsing, constrained allocation, comparison
analysis, creative inspection, test design). Every number in the output is computed
from the dataset, so the run is exactly reproducible and costs nothing per request.

The only multimodal judgement in the system is the creative review for the 30
"go live today" requests (which arm's *played* video window or still satisfies the
placement requirement binding at `as_of`). Those were produced once during
development by rendering contact sheets of the exact played windows
(`code/tools/contact_sheet.py`) and inspecting them with Claude (Anthropic,
`claude-opus-5-5`, the coding agent used to build the solution). The results are
cached in `code/agent/cache/creative_reviews.json` with timestamps and visual details,
and the scored run reads that cache. Those development-time inspections happened in
the coding-agent session (see `chat_transcript.zip`), not in the scored run, and are
therefore not counted above.

No API keys are read or stored by the solution.

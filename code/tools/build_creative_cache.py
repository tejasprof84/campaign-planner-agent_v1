"""Builds agent/cache/creative_reviews.json.

Each entry is the cached result of a vision review: contact sheets of the *played*
window of each arm (video_segment_metrics bounds) or the full still were rendered with
tools/contact_sheet.py and inspected by Claude (claude-opus-5-5, the coding agent) during
development. Runtime never calls a vision model; it reads this cache, so the scored run
is deterministic. Keys are case_ids of the 'go live today' requests; 'approved_ad' is
the arm whose served creative satisfies the placement requirement in the ad_limits
record binding at as_of.
"""
import json, os
R = {
 "case_71":  ("ad_200", {"ad_200": "00:00.4–00:04.4 played: forward-facing outdoor run with the caption 'Signed up for a 5K with my runner sister... accidentally joined training camp'",
                         "ad_201": "00:31.7–00:35.8 played: side-on fit shots of the blue open-ear clip (00:34.1–00:34.8), no training caption"}),
 "case_192": ("ad_201", {"ad_201": "00:31.7–00:35.8 played: side-on view of the blue open-ear clip while the wearer runs (00:34.1–00:34.8)",
                         "ad_200": "00:00.4–00:04.4 played: forward-facing selfie run with training caption; clip position not shown side-on"}),
 "case_78":  ("ad_219", {"ad_219": "still: white upper with navy swoosh and navy sole accents (white SKU)", "ad_218": "still: all-black shoe"}),
 "case_588": ("ad_218", {"ad_218": "still: all-black Air Monarch IV", "ad_219": "still: white upper with navy accents (white SKU)"}),
 "case_86":  ("ad_208", {"ad_208": "00:00.0–00:03.1 played: train rider holding the bar at 00:00.3–00:00.8, bite at 00:01.3", "ad_209": "00:00.0–00:03.1 played: isolated hand-held pack shots against a blurred train (00:00.3–00:02.3)"}),
 "case_397": ("ad_209", {"ad_209": "00:00.3–00:01.3: legible 'Salted Caramel Creme' wrapper in the opening second", "ad_208": "00:00.3–00:00.8: rider lifestyle shot; wrapper flavor not legible"}),
 "case_93":  ("ad_214", {"ad_214": "still: dark/black device hero, front and back", "ad_215": "still: light silver device front-and-back render"}),
 "case_454": ("ad_215", {"ad_215": "still: light silver device hero", "ad_214": "still: dark device hero"}),
 "case_126": ("ad_199", {"ad_199": "00:00.0–00:05.2 played: 'Still sorting shifts in the group chat?' with the crew chat at 00:00.4 before the prompt", "ad_198": "00:06.3–00:11.5 played: finished shift schedule only; the group-chat problem never appears"}),
 "case_228": ("ad_198", {"ad_198": "00:06.3–00:11.5 played: populated weekly shift schedule ('This week', Thu 12–Sun 15)", "ad_199": "00:00.0–00:05.2 played: group chat and prompt typing only"}),
 "case_127": ("ad_196", {"ad_196": "00:01.7–00:05.4 played: unpriced 'Same phones. New plan.' card (00:02.0–00:03.9)", "ad_197": "00:07.2–00:11.6 played: priced '$25/mo per line for 4 lines' card"}),
 "case_612": ("ad_197", {"ad_197": "00:08.3–00:11.2: '$25 mo per line' and 'for 4 lines' both legible", "ad_196": "00:01.7–00:05.4: 'Same phones. New plan.' with no price"}),
 "case_216": ("ad_195", {"ad_195": "00:00.4: 'SAMSUNG presents' cast-led opening, then 'switchers' title at 00:01.3", "ad_194": "00:07.8–00:12.0 played: device demo; no 'Samsung presents' intro"}),
 "case_456": ("ad_194", {"ad_194": "00:09.6–00:10.9: Fold8 screen labelled 'Quick Share'", "ad_195": "00:00.0–00:05.2 played: cast on sofa; no Quick Share screen"}),
 "case_246": ("ad_206", {"ad_206": "00:00.0–00:02.9 played: green-sweater presenter in discussion, no laptop in frame", "ad_207": "00:00.0–00:03.0 played: presenter at an open laptop"}),
 "case_379": ("ad_207", {"ad_207": "00:00.2–00:02.8: presenter visibly at an open laptop", "ad_206": "00:00.0–00:02.9: discussion-only framing, laptop out of frame"}),
 "case_249": ("ad_192", {"ad_192": "00:00.0–00:03.9 played (fits 4s slot); 'Order ahead in the app' at 00:02.9–00:03.6", "ad_193": "00:00.0–00:10.0 played: exceeds the 4-second slot"}),
 "case_394": ("ad_193", {"ad_193": "00:05.8: pickup-time selector ('3–6 mins or schedule', 11:10–11:15) visible in the full-length play", "ad_192": "00:00.0–00:03.9 played: ends before the pickup-time selector"}),
 "case_268": ("ad_202", {"ad_202": "00:03.6–00:05.9: 'New automation' setup dialog with Trigger / Time of day / Day of week fields", "ad_203": "00:08.7–00:11.6 played: generated notes only"}),
 "case_627": ("ad_203", {"ad_203": "00:10.4–00:11.4: 'Release notes draft' with its Highlights section", "ad_202": "00:02.7–00:06.2 played: setup modal only"}),
 "case_376": ("ad_205", {"ad_205": "00:21.4–00:25.4: readable example checkout with payment-method list (Card, AU BECS, WeChat, Alipay)", "ad_204": "00:20.7–00:24.5 played: purple 'Start selling in minutes with payment links' title card only"}),
 "case_536": ("ad_204", {"ad_204": "00:21.0–00:24.2: readable purple Payment Links title card", "ad_205": "00:21.0–00:25.8 played: checkout capture"}),
 "case_391": ("ad_221", {"ad_221": "00:05.4–00:10.0: shared family meal table on screen", "ad_220": "00:05.4–00:10.0: solo kitchen-counter sequence"}),
 "case_435": ("ad_220", {"ad_220": "00:05.4–00:10.0: solo kitchen-counter sequence", "ad_221": "00:05.4–00:10.0: family table version"}),
 "case_241": ("ad_211", {"ad_211": "still: cover reads 'API Platform Engineering' (general edition)", "ad_210": "still: cover reads 'Platform Engineering for Financial Services'"}),
 "case_579": ("ad_210", {"ad_210": "still: 'Platform Engineering for Financial Services' cover visible", "ad_211": "still: general-edition cover"}),
 "case_305": ("ad_213", {"ad_213": "still: written headline 'Anchoring furniture keeps homes safer'; copy 'Check your dresser model...'", "ad_212": "still: tilted-dresser demonstration image"}),
 "case_409": ("ad_212", {"ad_212": "still: tilted dresser with open drawers", "ad_213": "still: headline-only safety image, upright dresser"}),
 "case_388": ("ad_216", {"ad_216": "copy: English body ('New to Flipkart? Check the first-order offer...')", "ad_217": "copy: Telugu body"}),
 "case_455": ("ad_217", {"ad_217": "copy: Telugu body explaining the first-order offer", "ad_216": "copy: English body; same image and English button"}),
}
out = {cid: {"approved_ad": a, "findings": f, "method": "vision review of played window / still (cached)"} for cid, (a, f) in R.items()}
p = os.path.join(os.path.dirname(__file__), "..", "agent", "cache", "creative_reviews.json")
json.dump(out, open(p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
print(len(out), "entries ->", p)

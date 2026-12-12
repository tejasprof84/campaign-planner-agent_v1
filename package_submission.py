"""Build code.zip and chat_transcript.zip at the repo root (run after closing the coding session).

- code.zip: contents of code/ (agent, evaluator, tools, cache, traces, reports, README), no caches.
- chat_transcript.zip: log.txt + agent-trace.zip; agent-trace.zip holds this challenge's Claude Code
  session JSONL files with API-key-like strings redacted.
"""
import glob, os, re, shutil, zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
KEY_PATTERNS = [re.compile(rb"AQ\.[A-Za-z0-9_\-]{20,}"), re.compile(rb"AIza[0-9A-Za-z_\-]{30,}"),
                re.compile(rb"sk-[A-Za-z0-9_\-]{20,}")]
SESSIONS = os.path.join(os.path.expanduser("~"), ".claude", "projects", "D--hackerrank-orchestrate-december26")


def build_code_zip():
    out = os.path.join(ROOT, "code.zip")
    if os.path.exists(out):
        os.replace(out, out + ".old")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for base, dirs, files in os.walk(os.path.join(ROOT, "code")):
            dirs[:] = [d for d in dirs if d not in ("__pycache__", ".venv", "node_modules")]
            for f in files:
                p = os.path.join(base, f)
                z.write(p, os.path.relpath(p, os.path.join(ROOT, "code")).replace(os.sep, "/"))
    return out


def redact(b):
    for p in KEY_PATTERNS:
        b = p.sub(b"[REDACTED-API-KEY]", b)
    return b


def build_transcript_zip():
    stage = os.path.join(ROOT, "agent-trace", "claude-code")
    shutil.rmtree(os.path.join(ROOT, "agent-trace"), ignore_errors=True)
    os.makedirs(stage)
    for f in glob.glob(os.path.join(SESSIONS, "*.jsonl")):
        open(os.path.join(stage, os.path.basename(f)), "wb").write(redact(open(f, "rb").read()))
    for sub in glob.glob(os.path.join(SESSIONS, "*", "subagents", "*.jsonl")):
        dst = os.path.join(stage, os.path.relpath(sub, SESSIONS))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        open(dst, "wb").write(redact(open(sub, "rb").read()))
    at = os.path.join(ROOT, "agent-trace.zip")
    with zipfile.ZipFile(at, "w", zipfile.ZIP_DEFLATED) as z:
        for base, _, files in os.walk(os.path.join(ROOT, "agent-trace")):
            for f in files:
                p = os.path.join(base, f)
                z.write(p, os.path.relpath(p, ROOT).replace(os.sep, "/"))
    ct = os.path.join(ROOT, "chat_transcript.zip")
    with zipfile.ZipFile(ct, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("log.txt", redact(open(os.path.join(ROOT, "log.txt"), "rb").read()))
        z.write(at, "agent-trace.zip")
    return ct


if __name__ == "__main__":
    c = build_code_zip(); t = build_transcript_zip()
    for p in (c, t):
        with zipfile.ZipFile(p) as z:
            bad = z.testzip()
            names = z.namelist()
        print(os.path.basename(p), len(names), "files", "OK" if bad is None else f"BAD {bad}")
    with zipfile.ZipFile(c) as z:
        need = ["README.md", "main.py", "evaluation/evaluation.md", "evaluation/usage_report.md", "evaluation/main.py", "requirements.txt"]
        print("code.zip required files present:", all(n in z.namelist() for n in need))
    with zipfile.ZipFile(t) as z:
        print("chat_transcript.zip root:", z.namelist())
        data = z.read("agent-trace.zip")
    print("raw key strings left in transcript:", any(p.search(data) for p in KEY_PATTERNS))

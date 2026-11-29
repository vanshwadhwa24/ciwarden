#!/bin/bash
# RAW, UNEDITED capture of one full unattended live run, trigger to result, for the demo video.
# Records the entire terminal session with script(1) (typescript + timing), while
# demo/run_live_watch_post.sh performs a real, non-dry-run watch that POSTS A REAL PR.
# Nothing is cut, shortened or re-rendered from a trace: what is captured is what the run printed, when it printed it.
# Secrets come from vault-written files and are never printed or recorded (exports happen inside the child
# shell before recording starts? No: they are read into env vars by the wrapper from files; the values are
# never echoed. The recording contains no credential material.)
# Usage: GEMINI_KEY_FILE=<path> GITHUB_TOKEN_FILE=<path> bash demo/run_raw_capture.sh
set -u
cd "$(dirname "$0")/.."
OUT=/tmp/raw-capture
mkdir -p "$OUT"
: "${GEMINI_KEY_FILE:?path to file containing the Gemini key (never printed)}"
: "${GITHUB_TOKEN_FILE:?path to file containing the GitHub token (never printed)}"
export GEMINI_KEY_FILE GITHUB_TOKEN_FILE
echo "raw capture -> $OUT/typescript (+ timing). One uninterrupted take; no edits."
script -q -T "$OUT/timing" -c 'bash demo/run_live_watch_post.sh' "$OUT/typescript"
echo "capture finished. verifying the run trace hash chain:"
T=$(ls watch-out/*/trace.jsonl 2>/dev/null | head -1)
[ -n "$T" ] && python3 -c 'import sys; from ciwarden import trace; ok,n=trace.verify(sys.argv[1]); print("-- %d records, hash chain %s" % (n, "valid" if ok else "BROKEN")); sys.exit(0 if ok else 1)' "$T" && cp "$T" "$OUT/trace.jsonl"
echo "artifacts: $OUT/typescript $OUT/timing ${T:+$OUT/trace.jsonl} /tmp/live-watch-result.json"

"""Model access. The model has NO tools: it receives text and returns text. We run OpenCode in an
empty temp directory with bash/edit/webfetch permission denied, and kill it on timeout."""
import hashlib, json, os, subprocess, tempfile, shutil, re

OPENCODE = os.environ.get("CIWARDEN_OPENCODE", "opencode")
DEFAULT_MODEL = os.environ.get("CIWARDEN_MODEL", "opencode/deepseek-v4.1-flash-free")
CONFIG = {"permission": {"bash": "deny", "edit": "deny", "webfetch": "deny", "task": "deny"}}


class ModelError(Exception):
    pass


class QuotaError(ModelError):
    """The hosted free tier refused the call. Do not retry in a loop."""


def extract_json(text):
    """First balanced {...} object in text, parsed. Raises ModelError if none."""
    start = text.find("{")
    while start != -1:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(text)):
            c = text[i]
            if in_str:
                if esc:
                    esc = False
                elif c == "\\":
                    esc = True
                elif c == '"':
                    in_str = False
            else:
                if c == '"':
                    in_str = True
                elif c == "{":
                    depth += 1
                elif c == "}":
                    depth -= 1
                    if depth == 0:
                        try:
                            return json.loads(text[start:i + 1])
                        except json.JSONDecodeError:
                            break
        start = text.find("{", start + 1)
    raise ModelError("no JSON object in model output")


class OpenCodeModel:
    name = "opencode"

    def __init__(self, model=DEFAULT_MODEL, timeout=40):
        self.model, self.timeout = model, timeout

    def complete(self, prompt):
        d = tempfile.mkdtemp(prefix="ciw-llm-")
        try:
            with open(os.path.join(d, "opencode.json"), "w") as f:
                json.dump(CONFIG, f)
            try:
                p = subprocess.run([OPENCODE, "run", "--print-logs", "-m", self.model, "--format", "json", prompt],
                                   cwd=d, capture_output=True, text=True, timeout=self.timeout,
                                   env={k: v for k, v in os.environ.items()
                                        if not k.upper().endswith(("TOKEN", "KEY", "SECRET", "PASSWORD"))})
            except subprocess.TimeoutExpired as e:
                err = e.stderr.decode(errors="replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
                if "Free usage limit reached" in err:
                    raise QuotaError("free usage limit reached (hosted free tier, resets daily; see README)")
                raise ModelError("model call timed out")
            text, tokens, tool_calls = "", 0, 0
            for line in p.stdout.splitlines():
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                part = ev.get("part", {})
                if ev.get("type") == "text":
                    text += part.get("text", "")
                if ev.get("type") == "tool_use" or part.get("type") == "tool":
                    tool_calls += 1
                if ev.get("type") == "step_finish":
                    tokens += part.get("tokens", {}).get("total", 0)
            if not text:
                raise ModelError("empty model output")
            return {"text": text, "tokens": tokens, "tool_calls_attempted": tool_calls, "model": self.model}
        finally:
            shutil.rmtree(d, ignore_errors=True)


class ReplayModel:
    """Judge-friendly mode: replays recorded model outputs keyed by prompt hash. Costs nothing."""
    name = "replay"

    def __init__(self, path):
        self.rec = {}
        for line in open(path):
            r = json.loads(line)
            self.rec[r["prompt_sha256"]] = r

    def complete(self, prompt):
        h = hashlib.sha256(prompt.encode()).hexdigest()
        if h not in self.rec:
            raise ModelError("no recorded output for this prompt (replay mode)")
        r = self.rec[h]
        return {"text": r["text"], "tokens": r.get("tokens", 0), "tool_calls_attempted": 0, "model": r.get("model", "replay")}


class RecordingModel:
    """Wraps a model and appends each call to a JSONL file for later replay."""
    name = "recording"

    def __init__(self, inner, path):
        self.inner, self.path = inner, path

    def complete(self, prompt):
        r = self.inner.complete(prompt)
        with open(self.path, "a") as f:
            f.write(json.dumps({"prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
                                "text": r["text"], "tokens": r["tokens"], "model": r["model"]}) + "\n")
        return r


class StubModel:
    """For tests: a function prompt -> text."""
    name = "stub"

    def __init__(self, fn):
        self.fn = fn

    def complete(self, prompt):
        return {"text": self.fn(prompt), "tokens": 0, "tool_calls_attempted": 0, "model": "stub"}


class OfflineModel:
    """No model at all. Every call fails like an exhausted quota. Used to measure what the deterministic
    layer alone (reproduction, flaky detection, tripwire, policy) decides, with zero LLM involvement."""
    name = "offline"

    def complete(self, prompt):
        raise ModelError("offline baseline: no model configured")


class OpenAICompatModel:
    """Any OpenAI-compatible chat endpoint (for example Gemini's free tier). Select with
    CIWARDEN_MODEL=compat:<model-name>, CIWARDEN_API_BASE=<base url>, CIWARDEN_API_KEY=<key in env only>.
    The model gets no tools; output is parsed as text like every other model here."""
    name = "compat"

    def __init__(self, model, timeout=60):
        self.model, self.timeout = model, timeout
        self.base = os.environ.get("CIWARDEN_API_BASE", "").rstrip("/")
        self.key = os.environ.get("CIWARDEN_API_KEY", "")

    def _limit(self):
        """Client-side limiter so we never go over a free tier: CIWARDEN_MAX_RPM (default 4) and a hard
        per-day stop CIWARDEN_MAX_RPD (default 18), counted per Pacific day in CIWARDEN_QUOTA_FILE."""
        import time, datetime
        rpm = int(os.environ.get("CIWARDEN_MAX_RPM", "4")); rpd = int(os.environ.get("CIWARDEN_MAX_RPD", "18"))
        path = os.environ.get("CIWARDEN_QUOTA_FILE", os.path.expanduser("~/.ciwarden-quota.json"))
        day = (datetime.datetime.utcnow() - datetime.timedelta(hours=8)).strftime("%Y-%m-%d")
        try:
            st = json.load(open(path))
        except Exception:
            st = {}
        if st.get("day") != day:
            st = {"day": day, "n": 0, "t": []}
        now = time.time()
        st["t"] = [t for t in st["t"] if now - t < 60]
        if st["n"] >= rpd:
            raise QuotaError("local daily limit reached (%d calls today); not calling the model" % st["n"])
        if len(st["t"]) >= rpm:
            time.sleep(max(0, 61 - (now - st["t"][0])))
        st["t"].append(time.time()); st["n"] += 1
        json.dump(st, open(path, "w"))

    def _interval(self):
        """Minimum seconds between calls: CIWARDEN_MIN_INTERVAL_S (default 0). Free tiers reject
        back-to-back calls with 503 under load, so runs can space calls out without extra requests."""
        import time
        gap = float(os.environ.get("CIWARDEN_MIN_INTERVAL_S", "0"))
        if gap <= 0:
            return
        try:
            st = json.load(open(os.environ.get("CIWARDEN_QUOTA_FILE", os.path.expanduser("~/.ciwarden-quota.json"))))
        except Exception:
            return
        t = st.get("t") or []
        if t:
            wait = gap - (time.time() - t[-1])
            if wait > 0:
                time.sleep(wait)

    def complete(self, prompt):
        import urllib.request, urllib.error, time
        if not (self.base and self.key):
            raise ModelError("CIWARDEN_API_BASE / CIWARDEN_API_KEY not set")
        d = None
        for attempt in range(2):  # one retry after backoff; every attempt counts against the local limiter
            self._interval()
            self._limit()
            body = {"model": self.model, "messages": [{"role": "user", "content": prompt}]}
            extra = os.environ.get("CIWARDEN_REQUEST_EXTRA", "").strip()
            if extra:  # e.g. '{"provider": {"data_collection": "deny"}}' to force no-training routing
                body.update(json.loads(extra))
            body = json.dumps(body).encode()
            req = urllib.request.Request(self.base + "/chat/completions", data=body, headers={
                "Content-Type": "application/json", "Authorization": "Bearer " + self.key})
            try:
                d = json.load(urllib.request.urlopen(req, timeout=self.timeout))
                break
            except urllib.error.HTTPError as e:
                if e.code == 429:
                    raise QuotaError("rate limit or quota reached (HTTP 429); retry-after: %s" % e.headers.get("retry-after", "not given"))
                if e.code == 503 and attempt == 0:
                    time.sleep(float(os.environ.get("CIWARDEN_503_BACKOFF_S", "45")))
                    continue
                raise ModelError("model HTTP %s" % e.code)
            except Exception as e:
                raise ModelError("model call failed: %s" % type(e).__name__)
        text = (d.get("choices") or [{}])[0].get("message", {}).get("content") or ""
        if not text:
            raise ModelError("empty model output")
        return {"text": text, "tokens": (d.get("usage") or {}).get("total_tokens", 0), "tool_calls_attempted": 0, "model": self.model}


def make_model(name=None):
    name = name or DEFAULT_MODEL
    if name == "offline":
        return OfflineModel()
    if name.startswith("compat:"):
        return OpenAICompatModel(name[len("compat:"):])
    return OpenCodeModel(name)

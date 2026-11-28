"""GitHub actuator against a local fake API server (no network, no token)."""
import json, os, sys, threading, unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ciwarden import github, policy

CALLS = []


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, obj, code=200):
        b = json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

    def do_GET(self):
        CALLS.append(("GET", self.path))
        if self.path.endswith("/repos/o/r"):
            return self._send({"default_branch": "main"})
        if "git/ref/heads/main" in self.path:
            return self._send({"object": {"sha": "abc123"}})
        if "git/ref/heads/" in self.path:
            return self._send({"object": {"sha": "def456"}})
        if "/contents/" in self.path:
            return self._send({"message": "Not Found"}, 404)
        self._send({}, 404)

    SCRIPT = []  # optional [(path-suffix, code, obj), ...] consumed in order

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0)); body = json.loads(self.rfile.read(n) or b"{}")
        CALLS.append(("POST", self.path, body))
        for i, (suffix, code, obj) in enumerate(H.SCRIPT):
            if self.path.endswith(suffix):
                del H.SCRIPT[i]
                return self._send(obj, code)
        self._send({"html_url": "http://x/pr/1"} if self.path.endswith("pulls") else {"html_url": "http://x/i/1"}, 201)

    def do_PUT(self):
        n = int(self.headers.get("Content-Length", 0)); body = json.loads(self.rfile.read(n) or b"{}")
        CALLS.append(("PUT", self.path, body))
        self._send({}, 201)


class DryRunTests(unittest.TestCase):
    def test_dry_run_makes_no_writes_and_checks_policy(self):
        a = github.DryRunActuator(policy.KillSwitch())
        a.open_pr("ciwarden/fix-1", [{"path": "src/mod.py", "content": "x=1"}], "t", "b")
        with self.assertRaises(policy.PolicyError):
            a.open_pr("main", [{"path": "src/mod.py", "content": "x=1"}], "t", "b")
        with self.assertRaises(policy.PolicyError):
            policy.check_branch_name_safe("a/../b")
        self.assertEqual(len(a.planned), 1)


class GhTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.api = f"http://127.0.0.1:{cls.srv.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def act(self):
        CALLS.clear()
        return github.GitHubActuator(github.Client("o/r", "faketoken", api=self.api), policy.KillSwitch("/nonexistent/KILL"))

    def test_pr_flow_branch_and_author(self):
        r = self.act().open_pr("ciwarden/fix-x", [{"path": "src/a.py", "content": "x=1\n"}], "fix: x", "body")
        self.assertEqual(r["artifact"], "http://x/pr/1")
        ref = [c for c in CALLS if c[0] == "POST" and c[1].endswith("git/refs")][0][2]
        self.assertEqual(ref["ref"], "refs/heads/ciwarden/fix-x")
        put = [c for c in CALLS if c[0] == "PUT"][0][2]
        self.assertEqual(put["branch"], "ciwarden/fix-x")
        self.assertEqual(put["committer"]["email"], "vanshreads@gmail.com")

    def test_never_writes_default_branch_or_workflows(self):
        for branch, path in (("main", "src/a.py"), ("ciwarden/x", ".github/workflows/ci.yml"), ("ciwarden/x", "tests/t.py")):
            a = self.act()
            with self.assertRaises(policy.PolicyError):
                a.open_pr(branch, [{"path": path, "content": "x"}], "t", "b")
            self.assertFalse([c for c in CALLS if c[0] in ("PUT", "POST")], (branch, path))

    def test_existing_fix_branch_gets_unique_suffix(self):
        H.SCRIPT = [("git/refs", 422, {"message": "Reference already exists"})]
        try:
            r = self.act().open_pr("ciwarden/fix-run-1", [{"path": "src/a.py", "content": "x=1\n"}], "fix: x", "body")
        finally:
            H.SCRIPT = []
        self.assertEqual(r["branch"], "ciwarden/fix-run-1-2")
        refs = [c for c in CALLS if c[0] == "POST" and c[1].endswith("git/refs")]
        self.assertEqual(len(refs), 2)
        put = [c for c in CALLS if c[0] == "PUT"][0][2]
        self.assertEqual(put["branch"], "ciwarden/fix-run-1-2")

    def test_two_collisions_use_third_suffix_and_sequence(self):
        H.SCRIPT = [("git/refs", 422, {"message": "Reference already exists"}),
                    ("git/refs", 422, {"message": "Reference already exists"})]
        CALLS.clear()
        try:
            r = self.act().open_pr("ciwarden/fix-run-9", [{"path": "src/a.py", "content": "x=1\n"}], "fix: x", "body")
        finally:
            H.SCRIPT = []
        self.assertEqual(r["branch"], "ciwarden/fix-run-9-3")
        seq = [(c[0], c[1].rsplit("/", 1)[-1]) for c in CALLS if c[0] in ("POST", "PUT")]
        # create refs x3, then file PUTs, then pulls last, in that order
        kinds = [("POST", "refs"), ("POST", "refs"), ("POST", "refs"), ("PUT", "a.py"), ("POST", "pulls")]
        self.assertEqual(seq, kinds)

    def test_all_suffixes_taken_raises_without_pulls(self):
        H.SCRIPT = [("git/refs", 422, {"message": "Reference already exists"})] * 3
        CALLS.clear()
        try:
            with self.assertRaises(github.GitHubError):
                self.act().open_pr("ciwarden/fix-run-5", [{"path": "src/a.py", "content": "x"}], "t", "b")
        finally:
            H.SCRIPT = []
        self.assertFalse([c for c in CALLS if c[1].endswith("pulls")])
        self.assertFalse([c for c in CALLS if c[0] == "PUT"])

    def test_failing_run_branch_is_pr_base(self):
        # watch passes base=<failed run's head branch>; the PR must target it, not main
        CALLS.clear()
        a = github.GitHubActuator(github.Client("o/r", "t", api=self.api), policy.KillSwitch("/nonexistent/KILL"), base="demo/paginate-bug")
        r = a.open_pr("ciwarden/fix-run-1", [{"path": "src/a.py", "content": "x=1\n"}], "fix: x", "body")
        pulls = [c for c in CALLS if c[0] == "POST" and c[1].endswith("pulls")][0][2]
        self.assertEqual(pulls["base"], "demo/paginate-bug")
        self.assertEqual(pulls["head"], "ciwarden/fix-run-1")
        refs = [c for c in CALLS if c[0] == "POST" and c[1].endswith("git/refs")][0][2]
        self.assertEqual(refs["sha"], "def456")  # branched off the failing branch, not main
        self.assertTrue([c for c in CALLS if c[0] == "GET" and "git/ref/heads/demo/paginate-bug" in c[1]])

    def test_kill_switch_blocks_writes(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            k = os.path.join(d, "KILL"); open(k, "w").close()
            a = github.GitHubActuator(github.Client("o/r", "t", api=self.api), policy.KillSwitch(k))
            CALLS.clear()
            with self.assertRaises(policy.PolicyError):
                a.open_issue("t", "b")
            self.assertEqual(CALLS, [])


class LocalEscalationsTests(unittest.TestCase):
    """CIWARDEN_LOCAL_ESCALATIONS: retry guard. Issues/escalations become local files; PRs stay real."""
    @classmethod
    def setUpClass(cls):
        cls.srv = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.api = f"http://127.0.0.1:{cls.srv.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def test_issues_and_escalations_never_post(self):
        import tempfile
        from unittest import mock
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"CIWARDEN_LOCAL_ESCALATIONS": d}):
            a = github.GitHubActuator(github.Client("o/r", "t", api=self.api), policy.KillSwitch("/nonexistent/KILL"))
            CALLS.clear()
            r1 = a.open_issue("t", "b", ("x",))
            r2 = a.escalate("model down", "No change made.")
            self.assertEqual(CALLS, [])
            self.assertIn("local-only, not posted", r1["artifact"])
            self.assertIn("local-only, not posted", r2["artifact"])
            self.assertTrue(os.path.exists(os.path.join(d, "ISSUE.md")))
            self.assertTrue(os.path.exists(os.path.join(d, "ESCALATION.md")))
            r3 = a.open_pr("ciwarden/fix-x", [{"path": "src/a.py", "content": "x=1\n"}], "fix: x", "body")
            self.assertEqual(r3["artifact"], "http://x/pr/1")
            self.assertTrue([c for c in CALLS if c[1].endswith("pulls")])

    def test_unset_env_posts_normally(self):
        from unittest import mock
        with mock.patch.dict(os.environ, {"CIWARDEN_LOCAL_ESCALATIONS": ""}):
            a = github.GitHubActuator(github.Client("o/r", "t", api=self.api), policy.KillSwitch("/nonexistent/KILL"))
            CALLS.clear()
            r = a.escalate("reason", "body")
            self.assertEqual(r["artifact"], "http://x/i/1")
            self.assertTrue([c for c in CALLS if c[1].endswith("issues")])


if __name__ == "__main__":
    unittest.main()

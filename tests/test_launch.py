"""launcher（scripts/launch.py）を、偽の claude で動かして確かめる。モデルの振る舞いと、実物の CLI の引数の受け方は見ない。"""
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent)); import process_limit  # noqa: E402,F401

ROOT = Path(__file__).resolve().parents[1]
LAUNCH, WORK = ROOT / "scripts" / "launch.py", ROOT / "scripts" / "work.py"
FAKE = '''#!/usr/bin/env python3
import json, os, subprocess, sys, time
args, prompt = sys.argv[1:], sys.stdin.read()
log = os.environ["FAKE_LOG"]
with open(log, "a") as f:
    f.write(json.dumps({"args": args, "prompt": prompt, "cwd": os.getcwd(), "env": dict(os.environ)}) + "\\n")
n = len(open(log).read().splitlines())
model = args[args.index("--model") + 1]
session = args[args.index("--resume" if "--resume" in args else "--session-id") + 1]
report = {"conclusion": "c", "evidence": [{"what": "w", "where": "a.txt:1"}], "unknowns": [], "execution": {"completed": "yes", "commands": [{"command": "t", "exit": 0}]}, "deliver": "yes", "risk": "低"}
exec(os.environ.get("FAKE_DO", ""))
print(json.dumps({"result": "ok\\n```json\\n" + json.dumps(report) + "\\n```", "session_id": session, "is_error": False, "modelUsage": {"claude-" + model + "-x": {}}, "total_cost_usd": 1, "num_turns": 1}))
'''


class TestLaunch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name).resolve()
        self.repo, b = self.t / "repo", self.t / "bin"
        b.mkdir()
        (b / "claude").write_text(FAKE.replace("/usr/bin/env python3", sys.executable))
        (b / "claude").chmod(0o755)
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "BB_WRIT_CHILD"}
        self.env = {**env, "PATH": f"{b}:{os.environ['PATH']}", "BB_WRIT_STATE_DIR": str(self.t / "state"), "FAKE_LOG": str(self.t / "log"),
                    "TMPDIR": str(self.t / "tmp"), "GH_TOKEN": "secret-1", "GITHUB_TOKEN": "secret-2", "SESSION_AUTH_FOR_TEST": "kept",
                    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        (self.t / "tmp").mkdir()
        self.repo.mkdir()
        self.g("init", "-q", "-b", "main")
        self.g("config", "user.name", "t"), self.g("config", "user.email", "t@t")
        (self.repo / "a.txt").write_text("one\n")
        (self.repo / ".gitignore").write_text("deps/\n")
        self.g("add", "-A"), self.g("commit", "-q", "-m", "init"), self.g("switch", "-q", "-c", "claude/x")
        self.g("remote", "add", "origin", "https://github.com/x/y")
        (self.repo / "deps").mkdir()
        (self.repo / "deps" / "lib").write_text("dep")
        self.ask = self.t / "ask.md"
        self.ask.write_text("見て")

    def tearDown(self):
        self.tmp.cleanup()

    def g(self, *a):
        return subprocess.run(["git", *a], cwd=self.repo, env=self.env, check=True, capture_output=True, text=True).stdout.strip()

    def launch(self, *a, do="", out="out", cwd=True):
        self.env["FAKE_DO"] = do
        p = subprocess.run([sys.executable, "-B", str(LAUNCH), *(["--cwd", str(self.repo)] if cwd else []), "--prompt-file", str(self.ask),
                            "--out", str(self.t / out), *a], env=self.env, capture_output=True, text=True, timeout=60)
        return p.returncode, json.loads(p.stdout) if p.stdout.strip() else json.loads((self.t / out / "record.json").read_text())

    def calls(self):
        return [json.loads(x) for x in (self.t / "log").read_text().splitlines()]

    def test_a_read_only_child_works_in_a_throwaway_copy_and_its_record_opens_the_gate(self):
        do = ("import pathlib; assert pathlib.Path('deps/lib').exists(); assert not subprocess.run(['git','remote'],capture_output=True).stdout; "
              "pathlib.Path('a.txt').write_text('broken'); subprocess.run(['git','update-ref','refs/heads/main','HEAD']); subprocess.run(['git','branch','stray'])")
        rc, r = self.launch("--audit", do=do)
        self.assertEqual((rc, r["status"], r["head"], r["deliver"], r["risk"]), (0, "ok", self.g("rev-parse", "HEAD"), "yes", "低"), r)
        self.assertEqual((self.repo / "a.txt").read_text(), "one\n")
        self.assertEqual(self.g("branch", "--list", "stray"), "")
        self.assertEqual(list((self.t / "tmp").iterdir()), [])  # 写しは残さない
        row = json.loads((self.t / "state" / "delegations.jsonl").read_text())
        self.assertEqual((row["audit"], row["head"], row["out"]), (True, r["head"], str(self.t / "out")))

    def test_the_copy_of_a_worktree_does_not_reach_the_original_repository(self):
        self.g("worktree", "add", "-q", "-b", "w", str(self.t / "wt"))
        self.repo, original = self.t / "wt", self.repo
        rc, r = self.launch(do="subprocess.run(['git','commit','-q','--allow-empty','-m','child']); subprocess.run(['git','branch','stray'])")
        self.assertEqual((rc, r["head"]), (0, self.g("rev-parse", "HEAD")), r)
        self.repo = original
        self.assertEqual(self.g("log", "--all", "--format=%s"), "init")

    def test_uncommitted_edits_and_deletions_reach_the_copy_but_the_record_has_no_head(self):
        (self.repo / "a.txt").unlink()
        (self.repo / "b.txt").write_text("new")
        rc, r = self.launch(do="import pathlib; assert not pathlib.Path('a.txt').exists(); assert pathlib.Path('b.txt').exists(); report['evidence'][0]['where'] = 'b.txt:1'")
        self.assertEqual((rc, r["head"]), (0, None), r)

    def test_a_change_of_the_target_while_the_child_runs_costs_the_head(self):
        rc, r = self.launch("--interrogate", do=f"open({str(self.repo / 'a.txt')!r}, 'w').write('x')")
        self.assertEqual((r["status"], r["head"]), ("ok", None))

    def test_a_child_gets_the_session_auth_but_no_github_token_and_is_marked(self):
        self.launch()
        env = self.calls()[0]["env"]
        self.assertEqual((env["SESSION_AUTH_FOR_TEST"], env["BB_WRIT_CHILD"]), ("kept", "1"))
        self.assertFalse({"GH_TOKEN", "GITHUB_TOKEN", "CLAUDE_CODE_SESSION_ID"} & set(env))
        self.assertNotIn("secret-", json.dumps(env))

    def test_only_a_writer_gets_the_editing_tools(self):
        self.launch(out="r")
        self.launch("--write", out="w")
        read, write = (c["args"] for c in self.calls())
        tools = lambda a, k: a[a.index(k) + 1].split(",")
        self.assertIn("Edit", tools(read, "--disallowedTools"))
        self.assertNotIn("Edit", tools(read, "--allowedTools"))
        self.assertIn("Edit", tools(write, "--allowedTools"))
        for a in (read, write):
            self.assertIn("Skill(bb-writ-cloud:bb-writ)", tools(a, "--disallowedTools"))
            self.assertIn("--strict-mcp-config", a)

    def test_a_writer_commits_in_place_under_a_lease_held_by_the_launcher(self):
        do = (f"s = subprocess.run([sys.executable, {str(WORK)!r}, 'claim', '--dir', '.', '--holder', 'other'], capture_output=True).returncode; assert s == 3; "
              "subprocess.run(['git','commit','-q','--allow-empty','-m','child'])")
        rc, r = self.launch("--write", do=do)
        self.assertEqual((rc, r["head"], self.g("log", "-1", "--format=%s")), (0, None, "child"), r)
        s = subprocess.run([sys.executable, str(WORK), "status", "--dir", str(self.repo)], env=self.env, capture_output=True, text=True)
        self.assertIsNone(json.loads(s.stdout)["holder"])

    def test_a_writer_does_not_start_while_the_parent_holds_the_lease(self):
        subprocess.run([sys.executable, str(WORK), "claim", "--dir", str(self.repo), "--holder", "me"], env=self.env, check=True, capture_output=True)
        rc, r = self.launch("--write")
        self.assertEqual((rc, r["status"], (self.t / "log").exists()), (2, "unavailable", False))

    def test_a_writer_that_moves_another_branch_fails(self):
        rc, r = self.launch("--write", do="subprocess.run(['git','commit','-q','--allow-empty','-m','c']); subprocess.run(['git','branch','-f','main'])")
        self.assertEqual((rc, r["status"]), (2, "failed"))
        self.assertIn("refs/heads/main", r["problems"][0])

    def test_a_report_that_fails_the_check_is_fixed_once_in_the_same_session(self):
        rc, r = self.launch(do="report = report if n > 1 else {'conclusion': 'c', 'evidence': [{'what': 'w', 'where': 'gone.txt:1'}]}")
        first, second = self.calls()
        self.assertEqual((rc, r["status"]), (0, "ok"), r)
        self.assertIn(r["session"], second["args"][second["args"].index("--resume") + 1])
        self.assertIn("gone.txt", second["prompt"])
        rc, r = self.launch(out="again", do="report.pop('conclusion')")
        self.assertEqual((rc, r["status"], len(self.calls())), (2, "invalid-report", 4))

    def test_an_auditor_must_judge_delivery_and_risk(self):
        for gone in ("deliver", "risk"):
            with self.subTest(gone):
                self.assertEqual(self.launch("--audit", out=gone, do=f"report.pop('{gone}')")[1]["status"], "invalid-report")

    def test_a_child_that_could_not_run_the_tests_is_not_ok(self):
        r = self.launch(do="report['execution'] = {'completed': 'no', 'commands': []}")[1]
        self.assertEqual((r["status"], r["execution"], bool(r["head"])), ("not-run", "no", True))

    def test_an_unavailable_model_falls_back_once(self):
        do = ("if model == 'fable':\n print(json.dumps({'is_error': True, 'terminal_reason': 'api_error', 'api_error_status': 429, 'result': 'limit', 'total_cost_usd': 0})); sys.exit(1)")
        rc, r = self.launch("--model", "fable", do=do)
        self.assertEqual((rc, r["model_requested"], r["model_fallback"]["from"]), (0, "opus", "fable"), r)

    def test_a_timed_out_child_stops_with_its_descendants_and_continues_in_the_same_session(self):
        pid = self.t / "pid"
        do = f"p = subprocess.Popen(['sleep', '60'], start_new_session=True); open({str(pid)!r}, 'w').write(str(p.pid)); time.sleep(60)"
        rc, r = self.launch("--timeout", "2", do=do)
        self.assertEqual((rc, r["status"], r["resumable"]), (2, "timeout", True), r)
        if sys.platform.startswith("linux"):
            with self.assertRaises(ProcessLookupError):
                os.kill(int(pid.read_text()), 0)
        rc, r2 = self.launch("--resume", str(self.t / "out"), out="next", cwd=False)
        self.assertEqual((rc, r2["session"], r2["head"]), (0, r["session"], r["head"]), r2)

    def test_a_resume_is_refused_when_the_target_moved_on(self):
        self.launch("--timeout", "1", do="time.sleep(60)")
        self.g("commit", "-q", "--allow-empty", "-m", "later")
        rc, r = self.launch("--resume", str(self.t / "out"), out="next", cwd=False)
        self.assertEqual((rc, r["status"]), (2, "rejected"))

    def test_a_signal_to_the_launcher_stops_the_child_and_keeps_the_record(self):
        self.env["FAKE_DO"] = "time.sleep(60)"
        p = subprocess.Popen([sys.executable, "-B", str(LAUNCH), "--write", "--cwd", str(self.repo), "--prompt-file", str(self.ask), "--out", str(self.t / "out")],
                             env=self.env, stdout=subprocess.PIPE, text=True)
        end = time.time() + 20
        while not (self.t / "log").exists() and time.time() < end:
            time.sleep(0.05)
        p.send_signal(signal.SIGTERM)
        r = json.loads(p.communicate(timeout=40)[0])
        self.assertEqual((r["stopped_by_signal"], r["resumable"]), (15, True), r)
        self.assertFalse(list((self.t / "state" / "work").glob("*/lease.json")))  # 担当を返した

    def test_a_refused_launch_writes_a_record_and_the_same_out_can_be_retried(self):
        rc, r = self.launch("--audit", "--write")
        self.assertEqual((rc, r["status"]), (2, "rejected"))
        self.assertEqual(self.launch("--audit")[0], 0)
        rc, r = self.launch("--audit")  # 終わった記録は上書きしない
        self.assertEqual((rc, r["status"]), (2, "ok"))

    def wait(self, *a):
        p = subprocess.run([sys.executable, "-B", str(LAUNCH), "--wait", *map(str, a)], env=self.env, capture_output=True, text=True, timeout=60)
        return p.returncode, json.loads(p.stdout)

    def test_waiting_returns_when_one_ends_and_says_lost_when_the_writer_is_gone(self):
        self.launch()
        rc, r = self.wait(self.t / "out", self.t / "other", "--seconds", "5")
        self.assertEqual((rc, r["status"], r["pending"]), (0, "ok", [str(self.t / "other")]))
        self.assertEqual(self.wait(self.t / "other", "--seconds", "0")[0], 3)
        dead = subprocess.Popen(["true"])
        dead.wait()
        (self.t / "p").write_text(str(dead.pid))
        rc, r = self.wait(self.t / "other", "--pid", self.t / "other", self.t / "p", "--seconds", "20")
        self.assertEqual((rc, r["finished"][0]["status"]), (0, "lost"))


if __name__ == "__main__":
    unittest.main()

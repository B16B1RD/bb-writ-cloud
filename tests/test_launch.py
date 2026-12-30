"""launcher（scripts/launch.py）の始まりと終わりを、子の代わりにテストが動いて確かめる。モデルの振る舞いと、Agent ツールの動きは見ない。"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent)); import process_limit  # noqa: E402,F401
import git_guard  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
LAUNCH, WORK = ROOT / "scripts" / "launch.py", ROOT / "scripts" / "work.py"
REPORT = {"conclusion": "c", "evidence": [{"what": "w", "where": "a.txt:1"}], "unknowns": [],
          "execution": {"completed": "yes", "commands": [{"command": "t", "exit": 0}]}, "deliver": "yes", "risk": "低"}


class TestLaunch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name).resolve()
        self.repo = self.t / "repo"
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env = {**env, "BB_WRIT_STATE_DIR": str(self.t / "state"), "TMPDIR": str(self.t / "tmp"),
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

    def run_(self, *a):
        p = subprocess.run([sys.executable, "-B", str(LAUNCH), *map(str, a)], env=self.env, capture_output=True, text=True, timeout=60)
        return p.returncode, json.loads(p.stdout) if p.stdout.strip() else p.stderr

    def begin(self, *a, out="out"):
        rc, r = self.run_("--cwd", self.repo, "--prompt-file", self.ask, "--out", self.t / out, *a)
        self.assertEqual((rc, r["status"]), (0, "begun"), r)
        return json.loads((self.t / out / "begun.json").read_text())

    def finish(self, report=REPORT, *a, out="out"):
        if report is not None:
            (self.t / out / "report.md").write_text("ok\n```json\n" + json.dumps(report) + "\n```")
        return self.run_("--finish", self.t / out, *a)

    def child(self, where, *a):
        subprocess.run(["git", *a], cwd=where, env=self.env, check=True, capture_output=True)

    def holder(self):
        s = subprocess.run([sys.executable, str(WORK), "status", "--dir", str(self.repo)], env=self.env, capture_output=True, text=True)
        return json.loads(s.stdout)["holder"]

    def test_a_read_only_child_works_in_a_throwaway_copy_and_its_record_opens_the_gate(self):
        w = Path(self.begin("--audit")["where"])
        self.assertTrue((w / "deps" / "lib").exists())
        self.assertEqual(subprocess.run(["git", "remote"], cwd=w, env=self.env, capture_output=True).stdout, b"")
        (w / "a.txt").write_text("broken")
        self.child(w, "update-ref", "refs/heads/main", "HEAD"), self.child(w, "branch", "stray")
        rc, r = self.finish()
        self.assertEqual((rc, r["status"], r["head"], r["deliver"], r["risk"]), (0, "ok", self.g("rev-parse", "HEAD"), "yes", "低"), r)
        self.assertEqual(((self.repo / "a.txt").read_text(), self.g("branch", "--list", "stray")), ("one\n", ""))
        self.assertEqual(list((self.t / "tmp").iterdir()), [])  # 写しは残さない
        row = json.loads((self.t / "state" / "delegations.jsonl").read_text())
        self.assertEqual((row["audit"], row["head"], row["out"], row["write"]), (True, r["head"], str(self.t / "out"), False))

    def test_the_copy_of_a_worktree_does_not_reach_the_original_repository(self):
        self.g("worktree", "add", "-q", "-b", "w", str(self.t / "wt"))
        self.repo, original = self.t / "wt", self.repo
        w = self.begin()["where"]
        self.child(w, "commit", "-q", "--allow-empty", "-m", "child"), self.child(w, "branch", "stray")
        rc, r = self.finish()
        self.assertEqual((rc, r["head"]), (0, self.g("rev-parse", "HEAD")), r)
        self.repo = original
        self.assertEqual(self.g("log", "--all", "--format=%s"), "init")

    def test_uncommitted_edits_and_deletions_reach_the_copy_but_the_record_has_no_head(self):
        (self.repo / "a.txt").unlink()
        (self.repo / "b.txt").write_text("new")
        w = Path(self.begin()["where"])
        self.assertEqual(((w / "a.txt").exists(), (w / "b.txt").exists()), (False, True))
        rc, r = self.finish({**REPORT, "evidence": [{"what": "w", "where": "b.txt:1"}]})
        self.assertEqual((rc, r["head"]), (0, None), r)

    def test_a_file_a_clean_filter_transforms_does_not_cost_the_record_its_head(self):
        """クラウドの git の包みは status で clean フィルタを走らせず、書き換えていないファイルを変更と出す。記録の head が空になり、
        監査を通しても push の関門が数えなかった。"""
        self.g("config", "filter.up.clean", "tr a-z A-Z"), self.g("config", "filter.up.smudge", "tr A-Z a-z")
        (self.repo / ".gitattributes").write_text("*.up filter=up\n")
        (self.repo / "x.up").write_text("hello\n")
        self.g("add", ".gitattributes", "x.up"), self.g("commit", "-q", "-m", "up")
        os.utime(self.repo / "x.up", (1, 1))
        self.env["PATH"] = git_guard.without_filter(self.t / "guard", "up") + os.pathsep + self.env["PATH"]
        self.assertEqual(self.g("status", "--porcelain"), "M x.up")  # 準備の確かめ（先頭の空白は g() が落とす）
        self.begin("--audit", out="same")
        self.assertEqual(self.finish(out="same")[1]["head"], self.g("rev-parse", "HEAD"))
        (self.repo / "x.up").write_text("other\n")
        self.begin("--audit", out="changed")
        self.assertIsNone(self.finish(out="changed")[1]["head"])

    def test_the_prompt_names_the_place_the_contract_and_the_report_and_the_agent_gets_the_model_of_the_role(self):
        for flags, model in ((("--audit",), "opus"), (("--write", "--hardest"), "fable"), (("--model", "fable"), "fable")):
            with self.subTest(flags):
                out = "o" + "".join(flags)
                rc, r = self.run_("--cwd", self.repo, "--prompt-file", self.ask, "--out", self.t / out, *flags)
                self.assertEqual((rc, r["agent"]["model"]), (0, model), r)
                text = (self.t / out / "agent.md").read_text()
                self.assertIn(str(self.t / out / "agent.md"), r["agent"]["prompt"])
                for part in ("見て", json.loads((self.t / out / "begun.json").read_text())["where"], str(self.t / out / "report.md"), '"conclusion"'):
                    self.assertIn(part, text)
                self.assertEqual('\"deliver\"' in text or '"deliver"' in text, "--audit" in flags)
                self.finish(out=out)

    def test_a_writer_commits_in_place_under_a_lease_held_by_the_launcher(self):
        w = self.begin("--write")["where"]
        self.assertEqual((w, self.holder()), (str(self.repo), "launcher out"))
        self.child(w, "commit", "-q", "--allow-empty", "-m", "child")
        rc, r = self.finish()
        self.assertEqual((rc, r["head"], self.g("log", "-1", "--format=%s"), self.holder()), (0, None, "child", None), r)

    def test_a_writer_does_not_start_while_the_parent_holds_the_lease(self):
        subprocess.run([sys.executable, str(WORK), "claim", "--dir", str(self.repo), "--holder", "me"], env=self.env, check=True, capture_output=True)
        ask = ("--cwd", self.repo, "--prompt-file", self.ask, "--out", self.t / "out", "--write")
        rc, r = self.run_(*ask)
        self.assertEqual((rc, r["status"], (self.t / "out").exists(), self.holder()), (2, "unavailable", False, "me"), r)

    def test_a_writer_that_moves_another_branch_fails(self):
        w = self.begin("--write")["where"]
        self.child(w, "commit", "-q", "--allow-empty", "-m", "c"), self.child(w, "branch", "-f", "main")
        rc, r = self.finish()
        self.assertEqual((rc, r["status"]), (2, "failed"))
        self.assertIn("refs/heads/main", r["problems"][0])

    def test_a_report_that_fails_the_check_is_sent_back_once(self):
        bad = {"conclusion": "c", "evidence": [{"what": "w", "where": "gone.txt:1"}]}
        self.begin(out="a"), self.begin(out="b")
        for out, second, end in (("a", REPORT, (0, "ok")), ("b", bad, (2, "invalid-report"))):
            rc, r = self.finish(bad, out=out)
            self.assertEqual((rc, r["status"], (self.t / out / "record.json").exists()), (2, "fix", False))
            self.assertIn("gone.txt", r["send"])
            rc, r = self.finish(None, out=out)  # 直した報告をまだ書いていない
            self.assertEqual((rc, type(r)), (2, str))
            rc, r = self.finish(second, out=out)
            self.assertEqual((rc, r["status"]), end, r)
        self.assertEqual(list((self.t / "tmp").iterdir()), [])

    def test_an_auditor_must_judge_delivery_and_risk(self):
        for gone in ("deliver", "risk"):
            with self.subTest(gone):
                self.begin("--audit", out=gone)
                self.assertEqual(self.finish({k: v for k, v in REPORT.items() if k != gone}, out=gone)[1]["status"], "fix")

    def test_an_auditor_who_wants_only_wording_fixed_tells_the_conductor_how_to_deliver_without_another_audit(self):
        self.begin("--audit")
        r = self.finish({**REPORT, "deliver": "text"})[1]
        self.assertEqual((r["status"], r["deliver"]), ("ok", "text"))
        self.assertIn("--audited " + self.g("rev-parse", "HEAD"), json.dumps(r, ensure_ascii=False))

    def test_a_review_still_counts_when_the_next_change_was_written_while_it_ran(self):
        # 審査の子は始めたときの写しを見ている。途中で元の場所に commit が足されても、見た commit は変わらない
        seen = self.g("rev-parse", "HEAD")
        self.begin("--interrogate")
        self.g("commit", "-q", "--allow-empty", "-m", "next")
        (self.repo / "writing.txt").write_text("途中")
        rc, r = self.finish()
        self.assertEqual((rc, r["status"], r["head"]), (0, "ok", seen), r)
        self.assertIn("変わった", r["target_changed"])

    def test_a_copy_taken_while_the_target_was_being_written_is_not_tied_to_a_commit(self):
        code = ("import sys, launch; copy = launch.snapshot\n"
                "def racing(cwd, place): (cwd / 'half.txt').write_text('x'); return copy(cwd, place)\n"
                "launch.snapshot = racing; sys.exit(launch.main(sys.argv[1:]))")
        subprocess.run([sys.executable, "-B", "-c", code, "--cwd", str(self.repo), "--prompt-file", str(self.ask), "--out", str(self.t / "out"), "--interrogate"],
                       env={**self.env, "PYTHONPATH": str(LAUNCH.parent)}, check=True, capture_output=True)
        self.assertIsNone(self.finish()[1]["head"])

    def test_an_auditor_who_did_not_say_what_was_run_is_not_offered_a_way_through_the_gate(self):
        # 実行の欄の無い監査は --not-run でも数えないのに、届けられると案内した
        for i, verdict in enumerate(("yes", "text")):
            self.begin("--audit", out=f"n{i}")
            r = self.finish({**{k: v for k, v in REPORT.items() if k != "execution"}, "deliver": verdict}, out=f"n{i}")[1]
            self.assertEqual(r["status"], "not-run")
            self.assertNotIn("届けて", r["next"])
            self.assertIn("立て直す", r["next"])

    def test_a_child_that_could_not_run_the_tests_is_not_ok(self):
        self.begin()
        r = self.finish({**REPORT, "execution": {"completed": "no", "commands": []}})[1]
        self.assertEqual((r["status"], r["execution"], bool(r["head"])), ("not-run", "no", True))

    def test_an_abandoned_child_leaves_no_copy_and_no_lease_and_opens_no_gate(self):
        self.begin("--audit", out="r"), self.begin("--write", out="w")
        for out in "rw":
            self.assertEqual(self.finish(None, out=out)[0], 2)  # 報告が無いままでは終えられない
            rc, r = self.finish(None, "--abandoned", "止めた", out=out)
            self.assertEqual((rc, r["status"], "deliver" in r), (2, "failed", False), r)
        self.assertEqual((list((self.t / "tmp").iterdir()), self.holder()), ([], None))

    def test_a_finished_record_is_not_overwritten(self):
        self.begin()
        self.finish()
        self.assertEqual(self.finish()[0], 2)
        self.assertEqual(self.run_("--cwd", self.repo, "--prompt-file", self.ask, "--out", self.t / "out")[0], 2)
        self.assertEqual(len((self.t / "state" / "delegations.jsonl").read_text().splitlines()), 1)

    def test_waiting_returns_when_one_ends_and_says_lost_when_the_writer_is_gone(self):
        done, other = self.t / "done", self.t / "other"
        done.write_text("0")
        os.utime(done, (1, 1))
        rc, r = self.run_("--wait", "--file", done, "--file", other, "--seconds", "5")
        self.assertEqual((rc, r["finished"], r["pending"]), (0, [{"file": str(done)}], [str(other)]))
        self.assertEqual(self.run_("--wait", "--file", other, "--seconds", "0")[0], 3)
        dead = subprocess.Popen(["true"])
        dead.wait()
        (self.t / "p").write_text(str(dead.pid))
        rc, r = self.run_("--wait", "--file", other, "--pid", other, self.t / "p", "--seconds", "20")
        self.assertEqual((rc, r["finished"][0]["status"]), (0, "lost"))


if __name__ == "__main__":
    unittest.main()

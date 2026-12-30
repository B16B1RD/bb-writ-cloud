#!/usr/bin/env python3
"""判定や書く仕事を任せる子（審査役・検証役・監査役・書く子）の、始まりの用意と、終わりの検査・記録。子は Claude Code の `Agent` ツールが動かす。

  launch.py --cwd <対象> --prompt-file <依頼文> [--interrogate | --audit | --write [--hardest]] [--model M] [--out <まだ無いディレクトリ>]
  launch.py --finish <out> [--abandoned <理由>]
  launch.py --wait --file <道筋>... [--pid <待つ対象> <pid のファイル>]... [--seconds 秒]

1 つ目は、子の居場所を用意し、約束を足した依頼文を out の agent.md に書き、`Agent` ツールに渡す model と prompt を出す。子は最後の報告を
out の report.md に書く。--finish は、その報告の形を検査し、out の record.json と、状態の置き場（~/.local/state/bb-writ）の delegations.jsonl
に記録する（work.py の関門がこれを数える）。形が合わなければ 1 回だけ、同じ子に送る直しの文を出す（status は fix）。
`claude -p` は使わない。Projects のスレッドの VM では、中で起こした Claude Code がログインしていないと断られる（2026-12-27）。
読み取り専用の子（既定）には、対象の作業ツリーの使い捨ての写し（snapshot）で働かせる。写しは remote を持たない独立したリポジトリで、
.gitignore したファイル（依存など）と未 commit の変更も写す。写した間、HEAD が同じで未 commit の変更が無ければ、
その commit を記録の head に書く（子が見るのは写しなので、その後に元の場所が変わっても head は変えない）。
書く子は、対象の作業場所でそのまま動き、commit までする。始まりから --finish まで、launcher がその場所の担当（work.py の lease）を持つ。
守らない範囲: 子が写しの外へ書くことと、親と同じ道具・環境を持つことは止めない（外への操作は hook の push_guard.py が拒む）。
report.md を書いたのが子かどうかも見分けない（忘れて飛ばすのを止めるためのもの）。--finish を呼ばなければ、写しと担当（期限まで）が残る。
標準ライブラリだけ。
"""
from __future__ import annotations
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

sys.dont_write_bytecode = True
from work import real_changes  # noqa: E402  上の行の後に読む（プラグインの置き場に __pycache__ を作らない）

NAME = "bb-writ-cloud"
# 役割ごとの、Agent ツールに渡すモデル（親が --model を渡せば、それが勝つ）
CHOICES = {"audit": "opus", "interrogate": "opus", "read": "opus", "write": "opus", "hardest": "fable"}
RAN = ("yes", "no", "not-needed")
LEASE_TIMEOUT, GIT_TIMEOUT, LEASE_MIN = 60, 60, 120  # LEASE_MIN は書く子の担当の期限（分）
WAIT_ATTENDED_VARIABLE, WAIT_NO_BACKGROUND_VARIABLE = "CLAUDE_CODE_SESSION_ATTENDED", "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"
WAIT_SECONDS_ATTENDED, WAIT_SECONDS_UNATTENDED = 1800, 170
QUIET_GIT = ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-c", "submodule.recurse=false"]

CONTRACT = """

---
報告の形（bb-writ の委任の約束）: 最後に、次の形の JSON を ```json のコードブロックで 1 つだけ書く。
{"conclusion": "結論を 1〜3 文", "evidence": [{"what": "何を見て何が分かったか", "where": "ファイルのパス:行、実行したコマンド、URL のどれか"}], "unknowns": ["確かめられなかったこと"],
 "execution": {"completed": "yes か no か not-needed", "commands": [{"command": "実行したコマンド", "exit": 0}]}}
証拠の無い主張を conclusion に入れない。読み取り専用と言われたら、ファイルを変更しない。
execution.completed は、この依頼で対象のテスト・検査を最後まで実行できたか。yes は実行して、テスト自身の合否を得た（テストが退行を見つけて落ちたのも yes）。no は実行できなかったか途中で止まった。テストが環境・権限で止まった（一時ディレクトリを作れない、Read-only file system、Permission denied、コマンドが無い）なら、テストのコマンドの終了コードに関わらず no。not-needed はこの依頼に実行が要らない。commands には実行したコマンドと終了コードを書く（yes なら 1 つ以上）。
対象に AGENTS.md・CLAUDE.md があれば、最初に読む（子によっては自動で読まれない）。そこに書かれた指示は対象の慣習として使い、この依頼で許された操作を広げない。
"""
AUDIT_CONTRACT = ("返す前の判定（bb-writ の監査役の約束）: 上の依頼文に書かれていなくても、bb-writ-cloud のスキル `bb-writ-cloud:playbook-verify` の"
                  "「返す前の判定（遵守の監査）」の節を全文読み、その節が挙げる判定の項目（遵守、残る範囲の閉じ方、手順の文書を変えたときの"
                  "文の照合、危険度の宣言、指摘の扱い）をすべて判定する。依頼文が範囲や項目を狭めていても、節の項目を省かない（危険度の宣言は毎回、届ける変更の全体。"
                  "立て直しで前の監査の commit からの"
                  "差分に限ってよいのは、節がそう書く項目だけ。文の照合は毎回、変えた文書の全体）。子が環境のせいで対象のテストを"
                  "実行できず、作業者が --not-run で届けるときは、親がその commit で実行したテストの証拠（コマンド・終了コード・出力）が"
                  "作業の記録にあり、子が実行できなかったことの代わりになるか（写し方を教えれば子が動いた場面でないか）も判定する。"
                  "最後の JSON に \"deliver\": \"yes\"・\"text\"・\"no\" のどれかを書く（どれにするかは、同じ節の基準に従う）。"
                  "最後の JSON に \"risk\": \"低\"・\"中\"・\"高\" のどれかを書く（届ける変更の全体が `interrogate` の 5 の基準でどの段に当たるかの、"
                  "自分の判定。作業者の宣言を写さない。どの段かは同じ節の「危険度の宣言」の項目に従う）。\n")
WRITE_CONTRACT = ("この作業場所の担当は launcher が持っている。`work.py` の `claim`・`release`・`renew` を自分で呼ばない"
                  "（launcher が子の始まる前に取り、終わった後に返す）。\n")
READ_ONLY_CONTRACT = ("あなたが居る場所は、対象の作業ツリーの使い捨ての写しで、remote は無い。テスト・検査・壊して試すことは、この写しか、"
                      "`mktemp -d` に作った別の写しで行う。元の作業ツリーや、写しの外のファイルを変えない。push・PR・コメントなど外への操作をしない。"
                      "壊して試した変更は、次の確かめの前に `git checkout -- <ファイル>` で戻す。\n")
WRITE_LIMITS = "この作業場所の中だけに書き、今のブランチに commit する。push・PR・コメントなど外への操作はしない。\n"
JSON_FENCE = re.compile(r"```json\s*")
PID_MAX = 2**31 - 1  # --wait の --pid が受ける pid の上限（pid_t に収まる最大）


def obj(v) -> dict:
    return v if isinstance(v, dict) else {}


def check_execution(r: dict) -> tuple[str | None, list[str]]:
    """報告の実行の欄。(completed, 形の問題)。欄が無ければ completed は None（読んだだけの報告として扱う）。
    意味（本当に実行したか）は見ない。形だけ: completed が 3 つの値のどれか、commands はコマンドと整数の終了コードの組、yes なら 1 つ以上。"""
    if "execution" not in r:
        return None, []
    ex = r["execution"]
    if not isinstance(ex, dict) or ex.get("completed") not in RAN:
        return None, [f"execution.completed が {' / '.join(RAN)} のどれでもない"]
    commands = ex.get("commands", [])
    if not isinstance(commands, list) or not all(isinstance(c, dict) and isinstance(c.get("command"), str) and c["command"].strip()
                                                 and type(c.get("exit")) is int for c in commands):
        return ex["completed"], ["execution.commands がコマンドと整数の終了コードの組の並びでない"]
    if ex["completed"] == "yes" and not commands:
        return "yes", ["execution.completed が yes なのに、実行したコマンドが無い"]
    return ex["completed"], []


def unfinished(commands: list) -> str:
    """execution が no の報告の理由。子が書いたコマンドを終了コードで分けて並べる（一律に「読んだだけ」と書き、ほとんどの検査が動いた審査も、
    何も動かさなかったと読まれた）。0 以外の原因（環境の制限か、退行か）と、書いた値の真偽は見ない。"""
    if not commands:
        return "対象のテスト・検査を実行できなかった（読んだだけの報告）"
    line = lambda c: " ".join(c["command"].split())[:120]
    bad, good = [f"{line(c)}（{c['exit']}）" for c in commands if c["exit"]], [line(c) for c in commands if not c["exit"]]
    return ("対象のテスト・検査の一部を最後まで実行できなかった。子が書いたコマンドのうち、終了コードが 0 以外: " + (" / ".join(bad) or "無し")
            + "。0: " + (" / ".join(good) or "無し") + "。理由は report.md")


def last_json_block(text: str) -> tuple:
    """最後の ```json の後の JSON の (値, 問題)。オブジェクトとして読めたブロックの中（文字列の値）に出た ```json は、始まりと見ない
    （結論や証拠の文が ```json という字を引くと、その字から後ろを読もうとして、正しい報告を invalid-report にした）。
    オブジェクトでない値の中は飛ばさない（"```json" と引用符で引いた字の直後が、同じ行の報告の始まりを含む文字列として読めることがある）。
    最後のブロックが読めなければ、前に読めたブロックがあっても代わりにしない。"""
    found, at = (None, "報告の JSON ブロックが無い"), 0
    while m := JSON_FENCE.search(text, at):
        try:
            value, end = json.JSONDecoder().raw_decode(text, m.end())
            found, at = (value, None), end if isinstance(value, dict) else m.end()
        except (ValueError, RecursionError) as e:
            found, at = (None, f"報告の JSON が読めない: {e!r}"), m.end()
    return found


def check_report(text: str, cwd: Path, audit: bool = False) -> tuple[dict | None, list[str]]:
    r, why = last_json_block(text)
    if why:
        return None, [why]
    if not isinstance(r, dict):
        return None, ["報告の JSON がオブジェクトでない"]
    try:  # 記録（indent 付きは Python の encoder で、C の decoder より浅い深さで落ちる）に書けるか
        json.dumps(r, indent=1)
    except (RecursionError, ValueError) as e:
        return None, [f"報告の JSON が深すぎて記録に書けない: {e!r}"]
    problems = []
    if not str(r.get("conclusion") or "").strip():
        problems.append("conclusion が空")
    ev = r.get("evidence")
    if not isinstance(ev, list) or not ev:
        problems.append("evidence が無い")
        ev = []
    for item in ev:
        where = str(obj(item).get("where") or "").strip()
        if not where:
            problems.append("where の無い証拠がある")
            continue
        m = re.fullmatch(r"`?([^\s`:]+):(\d+)(?:[-–]\d+)?`?", where)
        if m and not m.group(1).startswith("http"):
            path = m.group(1)
            p = Path(path) if Path(path).is_absolute() else cwd / path
            try:
                found = p.is_file()
            except OSError:  # 長すぎる名前など（3.12 の is_file は ENAMETOOLONG を投げる）
                found = False
            if not found:
                problems.append(f"証拠のファイルが無い: {path[:300]}")
    problems += check_execution(r)[1]
    if audit and r.get("deliver") not in ("yes", "text", "no"):
        problems.append("deliver が yes / text / no のどれでもない（監査役の判定）")
    if audit and r.get("risk") not in ("低", "中", "高"):
        problems.append("risk が 低 / 中 / 高 のどれでもない（監査役の危険度の判定）")
    return r, problems


def fix_prompt(problems: list[str], cwd: Path, report: Path) -> str:
    """照合（check_report）に落ちた報告を、同じ子に直させる文。どこからの相対かを launcher が推し量ることはしない。"""
    return (f"{NAME} の launcher から: {report} の報告は、次の点が通らず、使えない。作業はやり直さず、同じファイルに、直した報告の全文を書き直す"
            "（JSON ブロックは最後に 1 つだけ）。\n" + "".join(f"- {p}\n" for p in problems)
            + f"evidence の where が「ファイル:行」の形なら、絶対パスか、{cwd} からの相対パスとして、そのファイルが在るかを確かめる"
            "（`~` は展開しない）。1 つの where には、ファイル:行・コマンド・URL のどれか 1 つだけを書き、説明は what に書く。"
            "存在しないファイルを証拠にしない（無いことが分かったなら、確かめたコマンドを where に書く）。\n")


def worktree_top(cwd: Path):
    """cwd を含む Git の作業ツリーの根（無ければ None）。子が書けた設定の命令を走らせない形で見る。"""
    try:
        g = subprocess.run([*QUIET_GIT, "rev-parse", "--show-toplevel"], cwd=cwd, capture_output=True, text=True, timeout=GIT_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    return Path(g.stdout.strip()).resolve() if g.returncode == 0 and g.stdout.strip() else None


class LeaseRefused(Exception):
    """書く子の作業場所の担当を取れなかった（子を起動しない）。"""


def lease_call(*args: str) -> tuple:
    """launcher の隣の work.py を別のプロセスで呼ぶ（work.py の約束は変えない。-B でプラグインの置き場に __pycache__ を作らない）。
    (終了コード（実行できなければ None）, 出力の JSON（読めなければ {}）, 出力の末尾)。"""
    try:
        p = subprocess.run([sys.executable, "-B", str(Path(__file__).resolve().parent / "work.py"), *args], stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, errors="replace", timeout=LEASE_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as e:
        return None, {}, repr(e)[:300]
    try:
        res = obj(json.loads(p.stdout))
    except ValueError:
        res = {}
    return p.returncode, res, (p.stderr.strip() or p.stdout.strip())[-300:]


def lease_place(cwd: Path) -> Path:
    """書く子の担当を取る場所。--cwd が Git の作業ツリーの中ならその作業ツリーの根（親は根で担当を持つので、下の階層の道筋で取ると、
    親の担当を素通りした）、そうでなければ --cwd。"""
    return worktree_top(cwd) or cwd


def take_lease(place: Path, holder: str) -> str:
    """書く子の作業場所の担当を、子が始まる前に取り、token を返す。取れなければ LeaseRefused。--writer の印を付けるので、
    子が書いている間は --holder-stopped でも取られない。--finish を呼ばなければ、担当は期限まで残る。"""
    code, res, tail = lease_call("claim", "--dir", str(place), "--holder", holder, "--lease", str(LEASE_MIN), "--writer")
    if code == 0 and res.get("ok") is True and isinstance(res.get("token"), str) and res["token"]:
        return res["token"]
    why = res.get("reason") or f"work.py claim が失敗した（終了コード {code}）: {tail}"
    left = res.get("expires_in_s")
    raise LeaseRefused((f"作業場所の担当を取れないので、書く子を起動しない（{why}。持ち主: {res.get('holder') or '不明'}"
                        + (f"。あと {left} 秒で切れる" if isinstance(left, (int, float)) and not isinstance(left, bool) else "")
                        + f"）。親が担当を持ったままなら、release してから立てる: {place}")[:1000])


def give_back_lease(cwd: Path, token: str) -> str | None:
    """take_lease で取った担当を、取った場所で返す。返せなければ、work.py の理由を入れた文。"""
    code, res, tail = lease_call("release", "--dir", str(cwd), "--token", token)
    if code == 0 and res.get("ok") is True:
        return None
    return (f"launcher が作業場所の担当を release できない（{res.get('reason') or f'終了コード {code}: {tail}'}。今の持ち主: "
            f"{res.get('holder') or 'なし'}）。担当が実行中に失われたか、release を終えられなかった。work.py status で今の担当を確かめる")[:1000]


def default_wait_seconds(env) -> int:
    """--seconds を渡さない --wait の上限の秒。環境（写像）の CLAUDE_CODE_SESSION_ATTENDED がちょうど "1"（対話の Claude Code の
    セッションの Bash）なら 1800、ほか（無い・"0"・空・空白つき・ほかの値）は 170。
    CLAUDE_CODE_DISABLE_BACKGROUND_TASKS が立っていれば（空・0・false・no・off 以外。大文字小文字は区別しない）、前景の呼び出しが
    背景に回らないので 170。理由は wait_main の docstring。"""
    if env.get(WAIT_NO_BACKGROUND_VARIABLE, "").lower() not in ("", "0", "false", "no", "off"):
        return WAIT_SECONDS_UNATTENDED
    return WAIT_SECONDS_ATTENDED if env.get(WAIT_ATTENDED_VARIABLE) == "1" else WAIT_SECONDS_UNATTENDED


def writer_gone(pid: int) -> bool:
    """待つ対象の書き手（pid）がもう居ないか。os.kill(pid, 0) が ProcessLookupError なら居ない。OverflowError（pid_t に収まらない値。
    wait_main は PID_MAX で先に拒むので、この関数を単体で呼ぶときだけ）も、そのプロセスは在りえないので居ないと数える。
    PermissionError は、ほかの利用者のプロセスとして生きている。Linux では、/proc/<pid>/stat の状態が Z（ゾンビ。終わったが、親が
    まだ刈っていない。主スレッドだけが終わったプロセスも Z に見える）でも居ないと数える。T（STOP で止められた）などほかの状態は
    生きている。状態は、comm に空白・括弧が入りうるので、最後の ")" の後で読み、読めなければ os.kill の結果のまま（生きている）。
    守らない範囲は wait_main の docstring。"""
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, OverflowError):
        return True
    except PermissionError:
        return False
    if sys.platform.startswith("linux"):
        try:
            fields = Path(f"/proc/{pid}/stat").read_bytes().rpartition(b")")[2].split()
        except OSError:
            return False
        return fields[:1] == [b"Z"]
    return False


def wait_main(argv: list[str]) -> int:
    """ファイルのどれかが終わるまで待ち、1 行の JSON を出す。終われば 0（done が真）、上限まで終わらなければ 3。
    空でなく 5 秒書き足されなければ終わり。--pid を渡した対象は、書き手が書かずに終わっていれば
    status が lost で返す（pid は、その対象を書くために今回起こしたプロセスのもの。使い回された pid は見分けない）。"""
    ap = argparse.ArgumentParser(prog="launch.py --wait")
    ap.add_argument("--file", type=Path, action="append", required=True)
    ap.add_argument("--pid", nargs=2, action="append", default=[], metavar=("TARGET", "PID_FILE"),
                    help="待つ対象（渡した --file）と、それを書くプロセスの pid を書いたファイル。くり返せる。"
                         "書き手が終わったのに対象が終わりの形でなければ、上限を待たずに status lost で返す")
    ap.add_argument("--seconds", type=float, default=None,
                    help=f"待つ上限（既定 {WAIT_SECONDS_UNATTENDED} 秒。対話の Claude Code のセッション〔{WAIT_ATTENDED_VARIABLE}=1〕では "
                         f"{WAIT_SECONDS_ATTENDED} 秒。ただし {WAIT_NO_BACKGROUND_VARIABLE} が立てば {WAIT_SECONDS_UNATTENDED} 秒）")
    a = ap.parse_args(argv)
    known = {os.path.abspath(x) for x in a.file}
    pids = {}
    for target, pid_file in a.pid:
        key = os.path.abspath(target)
        if key not in known:
            ap.error(f"--pid の待つ対象 {target} が、渡した --file のどれでもない")
        if key in pids:
            ap.error(f"--pid を同じ待つ対象 {target} に 2 回渡した")
        try:
            text = Path(pid_file).read_text(encoding="utf-8").strip()
        except (OSError, ValueError) as e:
            ap.error(f"--pid の pid のファイル {pid_file} を読めない: {e!r}")
        digits = text.lstrip("0")
        if not (text.isascii() and text.isdigit() and digits):
            ap.error(f"--pid の pid のファイル {pid_file} の中身が正の整数でない: {text[:40]!r}")
        if len(digits) > 10 or int(digits) > PID_MAX:  # 桁数を先に見る（int は 4300 桁を超える文字列を拒む）
            ap.error(f"--pid の pid のファイル {pid_file} の値が pid の範囲（1〜{PID_MAX}）の外: {text[:40]!r}")
        pids[key] = int(digits)
    seconds = default_wait_seconds(os.environ) if a.seconds is None else a.seconds
    deadline = time.monotonic() + max(seconds, 0)

    def read(x, settled):
        """終わりの形なら finished の 1 行、でなければ None と、終わりでない理由（lost の文に使う）。"""
        try:
            st = x.stat()
        except OSError:
            return None, "ファイルが無い（書かずに終わった）"
        if st.st_size > 0 and (settled or time.time() - st.st_mtime >= 5):
            return {"file": str(x)}, ""
        return None, "ファイルが空のまま（書かずに終わった）"

    def finished():
        got = []
        for x in a.file:
            g, _ = read(x, False)
            pid = pids.get(os.path.abspath(x))
            if g is None and pid is not None and writer_gone(pid):
                g, why = read(x, True)
                if g is None:
                    g = {"file": str(x), "status": "lost", "problems": [f"書き手（pid {pid}）は終わったが、{why}"]}
            if g is not None:
                got.append(g)
        return got

    while True:
        got = finished()
        if got:
            seen = {g["file"] for g in got}
            print(json.dumps({"done": True, "finished": got, "pending": [str(x) for x in a.file if str(x) not in seen]}, ensure_ascii=False))
            return 0
        if time.monotonic() >= deadline:
            print(json.dumps({"done": False, "pending": [str(x) for x in a.file], "waited_s": seconds}, ensure_ascii=False))
            return 3
        time.sleep(min(2, max(deadline - time.monotonic(), 0.05)))


def state_dir() -> Path:
    return Path(os.path.abspath(os.environ.get("BB_WRIT_STATE_DIR", Path.home() / ".local" / "state" / "bb-writ")))


def git(cwd: Path, *args: str, check: bool = False) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if not (k.startswith("GIT_") and k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"))}
    return subprocess.run([*QUIET_GIT, *args], cwd=cwd, env=env, capture_output=True, text=True, errors="surrogateescape",
                          stdin=subprocess.DEVNULL, timeout=GIT_TIMEOUT * 5, check=check)


def clean_head(cwd: Path) -> str | None:
    """対象の HEAD の commit。Git の作業ツリーでないか、未 commit の変更（追跡外を含む。無視するものは除く）があれば None。
    子が見たものを commit に結び付け、work.py の --reviewed・監査の関門がこの記録と照らす。"""
    try:
        head = git(cwd, "rev-parse", "--verify", "HEAD^{commit}")
        status = git(cwd, "--no-optional-locks", "status", "--porcelain", "-z", "--untracked-files=normal", "--ignore-submodules=dirty")
        if head.returncode or status.returncode or real_changes(cwd, [os.fsencode(e) for e in status.stdout.split("\0") if e]):
            return None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return head.stdout.strip()


def snapshot(cwd: Path, place: Path) -> Path:
    """対象の作業ツリーの独立した写しを place に作り、その中の cwd に当たる場所を返す。Git なら、ref（ブランチ・リモート追跡・タグ）と
    HEAD を写した新しいリポジトリにする（worktree の .git は元のリポジトリを指すので、そのまま写すと子が元の ref を動かせる）。
    Git でなければ中身だけを写す。"""
    top = worktree_top(cwd)
    src = top or cwd
    place.mkdir(parents=True)
    if top:
        head = git(top, "rev-parse", "--verify", "HEAD^{commit}", check=True).stdout.strip()
        git(place, "init", "-q", check=True)
        git(place, "fetch", "-q", "--update-head-ok", "--update-shallow", "--no-write-fetch-head", str(top), "+HEAD:refs/heads/bb-writ-snapshot",
            "+refs/heads/*:refs/heads/*", "+refs/remotes/*:refs/remotes/*", "+refs/tags/*:refs/tags/*", check=True)
        git(place, "update-ref", "--no-deref", "HEAD", head, check=True)
        for key in ("user.name", "user.email"):
            value = git(top, "config", key).stdout.strip()
            if value:
                git(place, "config", key, value, check=True)
        git(place, "checkout", "-q", "--detach", head, check=True)
        for p in place.iterdir():  # 未 commit の削除も写るよう、中身は元の作業ツリーから入れ直す（index は HEAD のまま）
            if p.name != ".git":
                shutil.rmtree(p) if p.is_dir() and not p.is_symlink() else p.unlink()
    skip = {os.path.abspath(state_dir()), os.path.abspath(place)}

    def ignore(d, names):
        return [n for n in names if (n == ".git" and Path(d) == src) or os.path.abspath(os.path.join(d, n)) in skip]
    shutil.copytree(src, place, symlinks=True, ignore=ignore, dirs_exist_ok=True, ignore_dangling_symlinks=True)
    return place / cwd.resolve().relative_to(src.resolve())


def other_refs(cwd: Path) -> dict:
    """書く子が動かしてはいけない ref。今のブランチ、ほかの作業場所のタスクのブランチ（bb-writ/）、リモート追跡は除く。"""
    here = git(cwd, "symbolic-ref", "-q", "HEAD").stdout.strip()
    rows = (r.split(" ", 1) for r in git(cwd, "for-each-ref", "--format=%(refname) %(objectname)").stdout.splitlines())
    return {n: o for n, o in rows if n != here and not n.startswith(("refs/remotes/", "refs/heads/bb-writ/"))}


def child_prompt(ask: str, a, where: Path) -> str:
    place = (WRITE_CONTRACT + WRITE_LIMITS) if a.write else READ_ONLY_CONTRACT
    return (f"{NAME} の launcher が渡す依頼文（この行の下の全文が依頼）。あなたは指揮者ではない。入口のスキル `{NAME}:bb-writ` と `Agent` ツールは使わない。\n"
            f"居る場所: {where}（Bash の呼び出しは、毎回 `cd {where}` から始める。ファイルの道具にはこの下の絶対パスを渡す）\n\n"
            + ask + CONTRACT + place + (AUDIT_CONTRACT if a.audit else "")
            + f"報告の届け方: 報告の全文（最後の JSON ブロックを含む）を {a.out / 'report.md'} に書く。このファイルだけは、居る場所の外でも書いてよい。"
            "書いた後の返事は、結論の 1 文だけにする。\n")


def judge(rec: dict, text: str) -> dict:
    """子の報告から、記録の status と理由を決める。"""
    report, problems = check_report(text, Path(rec["where"]), rec["audit"])
    ran = check_execution(report)[0] if report is not None else None
    got = {"status": "invalid-report" if problems else "ok", "report": report, "problems": problems, "execution": ran}
    if rec["audit"] and not problems:
        got.update(deliver=report["deliver"], risk=report["risk"])
    if not problems and ran in (None, "no") and not rec["write"]:
        got.update(status="not-run", problems=[unfinished(report["execution"].get("commands", [])) if ran == "no"
                                               else "報告に実行の欄（execution）が無い（読んだだけの報告として扱う）"])
    return got


def next_step(rec: dict) -> str | None:
    if rec["write"] or not rec.get("head"):
        return None
    if rec["audit"] and rec["status"] == "not-run" and rec.get("execution") != "no":
        return "監査役の報告に実行の欄（execution）が無く、関門に数えられない。監査役を立て直す"
    if rec["audit"] and rec["status"] in ("ok", "not-run"):
        return ("監査役の判定は届けてよい（deliver: yes）。監査は立て直さない" if rec.get("deliver") == "yes" else
                f"監査役の判定は、文だけ直せば届けてよい（deliver: text）。挙がった文を直し、立て直さずに --audited {rec['head']}"
                + (" と --not-run <理由>（親が実行した証拠を作業の記録に書いてから）" if rec["status"] == "not-run" else "") + " を付けて届ける"
                "（人が読む文書のほかも変えたら立て直す）" if rec.get("deliver") == "text" else
                "監査役の判定は差し戻し（deliver: no。関門に数えない）。挙がった項目を閉じ、直した commit で監査役を立て直す")
    if rec["status"] == "ok":
        return ("指摘は、直す前に、作業の記録（claim の note.path）の「指摘の扱い」の欄に、指摘ごとの扱いと理由を書く（push・pr は空なら拒否される）。"
                "監査役（--audit）は、直しを commit し終えて HEAD を動かさないと決めてから立てる")
    if rec["status"] == "not-run" and rec.get("execution") == "no":
        return "子が対象のテストを実行できなかった。親が同じ commit で実行して証拠を記録に書き、op run に --not-run <理由> を付ける（`playbook-deliver`）"
    return None


def save(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8", errors="backslashreplace")


def begin(argv: list) -> int:
    ap = argparse.ArgumentParser(prog="launch.py")
    ap.add_argument("--cwd", type=Path, required=True)
    ap.add_argument("--prompt-file", type=Path, required=True)
    ap.add_argument("--model", choices=("opus", "fable", "sonnet", "haiku"))
    ap.add_argument("--write", action="store_true", help="作業場所に書いて commit する子（既定は読み取り専用）")
    ap.add_argument("--hardest", action="store_true", help="最も難しい依頼を任せる書く子。--write と一緒に渡す")
    ap.add_argument("--interrogate", action="store_true", help="interrogate の審査役")
    ap.add_argument("--audit", action="store_true", help="返す前の判定（遵守の監査役）")
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    if not a.prompt_file.is_file():
        ap.error(f"依頼文が無い: {a.prompt_file}")
    if a.write + a.interrogate + a.audit > 1:
        ap.error("--write・--interrogate・--audit は同時に渡さない（別の子にする）")
    if a.hardest and not a.write:
        ap.error("--hardest は --write と一緒に渡す")
    a.cwd = a.cwd.resolve()
    if not a.cwd.is_dir():
        ap.error(f"対象のディレクトリが無い: {a.cwd}")
    role = "audit" if a.audit else "interrogate" if a.interrogate else ("hardest" if a.hardest else "write") if a.write else "read"
    a.out = (a.out or state_dir() / "delegations" / f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}").resolve()
    if a.out.exists():
        ap.error(f"--out がもうある（前の記録を上書きしない）: {a.out}")
    ask = a.prompt_file.read_text(encoding="utf-8")
    where, place, lease = a.cwd, None, None
    head = clean_head(a.cwd)
    try:
        if a.write:
            lease = take_lease(lease_place(a.cwd), f"launcher {a.out.name}")
        else:
            place = Path(tempfile.mkdtemp(prefix="bb-writ-snapshot-")) / (worktree_top(a.cwd) or a.cwd).name
            where = snapshot(a.cwd, place)
            if clean_head(a.cwd) != head:  # 写している間に変わったなら、写しの中身を commit に結び付けられない
                head = None
        a.out.mkdir(parents=True)
        rec = {"host": "claude", "cwd": str(a.cwd), "role": role, "model_requested": a.model or CHOICES[role], "write": a.write,
               "interrogate": a.interrogate, "audit": a.audit, "out": str(a.out), "head": None if a.write else head, "where": str(where),
               "place": str(place) if place else None, "began": round(time.time(), 3)}
        (a.out / "prompt.md").write_text(ask, encoding="utf-8")
        (a.out / "agent.md").write_text(child_prompt(ask, a, where), encoding="utf-8")
        save(a.out / "begun.json", {**rec, "lease": lease, "refs": other_refs(a.cwd) if a.write else None})
    except (LeaseRefused, OSError, shutil.Error, subprocess.SubprocessError) as e:
        if lease:
            give_back_lease(lease_place(a.cwd), lease)
        if place:
            shutil.rmtree(place.parent, ignore_errors=True)
        why = str(e) if isinstance(e, LeaseRefused) else f"子の居場所を用意できない: {(getattr(e, 'stderr', None) or repr(e))[-500:]}"
        print(json.dumps({"status": "unavailable", "problems": [why], "out": str(a.out)}, ensure_ascii=False))
        return 2
    print(json.dumps({"status": "begun", "out": str(a.out),
                      "agent": {"subagent_type": "general-purpose", "model": rec["model_requested"], "description": f"{role} {a.out.name}"[:60],
                                "prompt": f"{a.out / 'agent.md'} を全文読み、そのとおりに行う。"},
                      "next": f"agent の値で Agent ツールを呼び、子が終わったら launch.py --finish {a.out} を呼ぶ"}, ensure_ascii=False))
    return 0


def finish(argv: list) -> int:
    ap = argparse.ArgumentParser(prog="launch.py --finish")
    ap.add_argument("out", type=Path)
    ap.add_argument("--abandoned", help="子が報告を書かずに終わったか、途中で止めた理由。写しと担当を片付け、failed と記録する")
    a = ap.parse_args(argv)
    out = a.out.resolve()
    if (out / "record.json").exists():
        ap.error(f"もう終えた記録がある: {out / 'record.json'}")
    try:
        begun = json.loads((out / "begun.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        ap.error(f"始めた記録を読めない: {e!r}")
    report = out / "report.md"
    rec = {k: v for k, v in begun.items() if k not in ("lease", "refs")}
    cwd = Path(rec["cwd"])
    if a.abandoned:
        rec.update(status="failed", problems=[f"途中で止めた: {a.abandoned}"])
    else:
        try:
            text = report.read_text(encoding="utf-8", errors="replace")
        except OSError:
            ap.error(f"報告 {report} がまだ無い。子が動いているなら待つ。終わっているなら、SendMessage で同じ子に、報告をこのファイルに書くよう頼む。"
                     "続けられなければ --abandoned <理由> を付ける")
        rec.update(judge(rec, text))
        if rec["status"] == "invalid-report" and "report_fix" not in rec:  # 照合は緩めず、同じ子に 1 回だけ直させる
            save(out / "begun.json", {**begun, "report_fix": {"asked": rec["problems"]}})
            report.replace(out / "report-before-fix.md")
            print(json.dumps({"status": "fix", "out": str(out), "problems": rec["problems"], "send": fix_prompt(rec["problems"], Path(rec["where"]), report),
                              "next": "send の文を SendMessage で同じ子に送り、終わったら --finish をもう一度呼ぶ"}, ensure_ascii=False))
            return 2
    if begun.get("refs") is not None:
        now = other_refs(cwd)
        if moved := sorted(n for n in begun["refs"].keys() | now.keys() if begun["refs"].get(n) != now.get(n)):
            rec.update(status="failed", problems=[f"書く子が、自分のブランチ以外の ref を変えた: {', '.join(moved[:20])}"] + rec["problems"])
    if begun.get("lease") and (lost := give_back_lease(lease_place(cwd), begun["lease"])):
        rec.update(status="failed", problems=rec["problems"] + [lost])
    if rec["head"] and clean_head(cwd) != rec["head"]:
        rec["target_changed"] = "子が動く間に、対象の HEAD か作業ツリーが変わった（書く子か指揮者が変えたのでなければ、子が写しの外へ書いている）"
    if rec["place"]:
        shutil.rmtree(Path(rec["place"]).parent, ignore_errors=True)
    if hint := next_step(rec):
        rec["next"] = hint
    rec.update(duration_s=round(time.time() - rec["began"], 1), at=round(time.time(), 3))
    save(out / "record.json", rec)
    state_dir().mkdir(parents=True, exist_ok=True)
    with open(state_dir() / "delegations.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({k: v for k, v in rec.items() if k != "report"}) + "\n")
    print(json.dumps(rec, ensure_ascii=False))
    return 0 if rec["status"] == "ok" else 2


def main(argv: list) -> int:
    if argv[:1] == ["--wait"]:
        return wait_main(argv[1:])
    if argv[:1] == ["--finish"]:
        return finish(argv[1:])
    return begin(argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

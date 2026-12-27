#!/usr/bin/env python3
"""クラウドのスレッドの中で、新しい文脈の Claude Code の子（審査役・検証役・監査役・書く子）を `claude -p` で起動し、報告を検査して記録する。

  launch.py --cwd <対象> --prompt-file <依頼文> [--interrogate | --audit | --write [--hardest]] [--model M] [--effort E] [--timeout 秒] [--out <まだ無いディレクトリ>]
  launch.py --resume <前の記録の out> --prompt-file <続きの依頼文> [--timeout 秒] [--out …]
  launch.py --wait <out>... [--file <道筋>]... [--pid <待つ対象> <pid のファイル>]... [--seconds 秒]

子の認証は、スレッドの Claude Code が受け取っている環境をそのまま使う（別のログインもトークンも要らない）。
読み取り専用の子（既定）は、対象の作業ツリーの使い捨ての写し（snapshot）の中で動く。写しは remote を持たない独立したリポジトリで、
.gitignore したファイル（依存など）と未 commit の変更も写す。子には Edit・Write を渡さず、GitHub のトークンと MCP の接続も渡さない。
終わりに、元の作業ツリーの HEAD と status が起動の前と同じかを見て、同じときだけ記録に head を書く（work.py の関門がこれを数える）。
守らない範囲: VM に sandbox（bwrap）が無いので、子の Bash が写しの外の絶対パスへ書くことは OS では止まらない（追跡するファイルが
変われば head が外れ、関門に数えない）。ファイルを読むことも止めない。
書く子は、対象の作業場所でそのまま動き、commit までする。launcher がその間の担当（work.py の lease）を持つ。
どの子も環境変数 BB_WRIT_CHILD=1 を受け取り、プラグインの hook（push_guard.py）が、子の外への操作を拒む。
記録は out の record.json と、状態の置き場（~/.local/state/bb-writ）の delegations.jsonl。標準ライブラリだけ。
"""
from __future__ import annotations
import argparse
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from work import MAX_LEASE_MIN  # noqa: E402

PLUGIN = Path(__file__).resolve().parent.parent
NAME = "bb-writ-cloud"
LINUX = sys.platform.startswith("linux")
# 役割ごとのモデルと effort（親が渡せば、それが勝つ）
CHOICES = {"audit": ("opus", "high"), "interrogate": ("opus", "high"), "read": ("opus", "high"), "write": ("opus", "high"),
           "hardest": ("fable", "medium")}
FALLBACK = {"fable": ("opus", "high")}  # 作業を始める前に使えないと分かったら、1 回だけこの段で立て直す
TIMEOUTS = {"hardest": 3600}
RAN = ("yes", "no", "not-needed")
STOP_GRACE, LEASE_TIMEOUT, LEASE_MARGIN, GIT_TIMEOUT, FIX_BUDGET = 30, 60, 300, 60, 60
WAIT_ATTENDED_VARIABLE, WAIT_NO_BACKGROUND_VARIABLE = "CLAUDE_CODE_SESSION_ATTENDED", "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS"
WAIT_SECONDS_ATTENDED, WAIT_SECONDS_UNATTENDED = 1800, 170
QUIET_GIT = ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-c", "submodule.recurse=false"]
# 子に渡さない環境変数: GitHub へ書けるトークンと、親のセッションの印（子の会話を親のものと取り違えさせない）
DROP = {"GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN", "CLAUDECODE", "CLAUDE_CODE_SESSION_ID",
        "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_PID", "CLAUDE_EFFORT", "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN"}

QUOTA = re.compile(r"usage limit|rate limit|quota|exceeded your|too many requests|(?:status|code|http|error)\W{0,12}429\b|\b429 too many|limit reached|out of credits", re.I)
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
                  "最後の JSON に \"deliver\": \"yes\" か \"no\" を書く（どちらにするかは、同じ節の基準に従う）。"
                  "最後の JSON に \"risk\": \"低\"・\"中\"・\"高\" のどれかを書く（届ける変更の全体が `interrogate` の 5 の基準でどの段に当たるかの、"
                  "自分の判定。作業者の宣言を写さない。どの段かは同じ節の「危険度の宣言」の項目に従う）。\n")
WRITE_CONTRACT = ("この作業場所の担当は launcher が持っている。`work.py` の `claim`・`release`・`renew` を自分で呼ばない"
                  "（launcher が子を起こす前に取り、終わった後に返す）。\n")
JSON_FENCE = re.compile(r"```json\s*")
PR_SET_CHILD_SUBREAPER = 36  # linux/prctl.h
PID_MAX = 2**31 - 1  # --wait の --pid が受ける pid の上限（pid_t に収まる最大）


def obj(v) -> dict:
    return v if isinstance(v, dict) else {}



def text_of(v) -> str:
    return v if isinstance(v, str) else ""



def json_lines(out: str) -> list:
    """JSON Lines の行。区切りは \n だけ（CLI は文字列の中の U+2028・U+0085 をエスケープせずに出し、splitlines はそこでも割る）。"""
    return out.split("\n")



def parse_claude(out: str) -> dict:
    d = {}
    for line in json_lines(out):
        if line.startswith("{"):
            try:
                d = obj(json.loads(line))
            except (ValueError, RecursionError):
                continue
    return {"text": text_of(d.get("result")), "session": text_of(d.get("session_id")) or None, "is_error": d.get("is_error"),
            "terminal_reason": d.get("terminal_reason"), "api_error_status": d.get("api_error_status"),
            "errors": [str(d.get("result"))[:300]] if d.get("is_error") else [],
            "model_effective": sorted(obj(d.get("modelUsage")).keys()) or None,
            "usage": {"cost_usd": d.get("total_cost_usd"), "turns": d.get("num_turns")}}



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
    if audit and r.get("deliver") not in ("yes", "no"):
        problems.append("deliver が yes / no のどちらでもない（監査役の判定）")
    if audit and r.get("risk") not in ("低", "中", "高"):
        problems.append("risk が 低 / 中 / 高 のどれでもない（監査役の危険度の判定）")
    return r, problems



def fix_prompt(problems: list[str], cwd: Path) -> str:
    """照合（check_report）に落ちた報告を、同じ session の続きで直させる依頼文。落ちた点（check_report の問題の文。証拠のファイルなら
    where に書かれた道筋）と、launcher がそれをどう読んだかを名指しする。どこからの相対かを launcher が推し量ることはしない（子は自分が
    見た道筋を知っている）。後に約束（CONTRACT など）を足して渡す。"""
    return ("bb-writ-cloud の launcher から: 直前の報告は、launcher の照合で次の点が通らず、使えない。作業はやり直さず、直した報告の JSON ブロックを、"
            "最後にもう一度 1 つだけ書く。\n" + "".join(f"- {p}\n" for p in problems)
            + f"launcher は、evidence の where が「ファイル:行」の形なら、絶対パスか、対象 {cwd} からの相対パスとして、そのファイルが在るかを確かめる"
            "（`~` は展開しない）。対象の外のファイル（作業の記録、`mktemp -d` の写しなど）は、絶対パスで書く。写しを引いたなら、対象の中の同じファイルの道筋に"
            "書き換える。1 つの where には、ファイル:行・コマンド・URL のどれか 1 つだけを書き（複数なら evidence の項目を分ける）、説明は what に書く。"
            "存在しないファイルを証拠にしない（無いことが分かったなら、それを what に書き、確かめたコマンドを where に書く）。\n")



def worktree_top(cwd: Path):
    """cwd を含む Git の作業ツリーの根（無ければ None）。子が書けた設定の命令を走らせない形で見る。"""
    try:
        g = subprocess.run([*QUIET_GIT, "rev-parse", "--show-toplevel"], cwd=cwd, capture_output=True, text=True, timeout=GIT_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    return Path(g.stdout.strip()).resolve() if g.returncode == 0 and g.stdout.strip() else None



def become_subreaper() -> None:
    """子の CLI が新しいセッションに切り離した子孫（Claude Code 2.1.309 の Bash）を、子が終わった後に自分の下へ付け替えさせる（Linux）。"""
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "prctl(PR_SET_CHILD_SUBREAPER) が失敗した")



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



def take_lease(place: Path, holder: str, seconds: float) -> str:
    """書く子の作業場所の担当を、子を起こす直前に launcher が取り、token を返す。取れなければ LeaseRefused。--writer の印を付けるので、
    子が書いている間は --holder-stopped でも取られない。launcher が KILL されたら、担当は期限まで残る。"""
    minutes = min(max(math.ceil((seconds + STOP_GRACE + LEASE_MARGIN) / 60), 1), MAX_LEASE_MIN)
    code, res, tail = lease_call("claim", "--dir", str(place), "--holder", holder, "--lease", str(minutes), "--writer")
    if code == 0 and res.get("ok") is True and isinstance(res.get("token"), str) and res["token"]:
        return res["token"]
    why = res.get("reason") or f"work.py claim が失敗した（終了コード {code}）: {tail}"
    left = res.get("expires_in_s")
    raise LeaseRefused((f"作業場所の担当を取れないので、書く子を起動しない（{why}。持ち主: {res.get('holder') or '不明'}"
                        + (f"。あと {left} 秒で切れる" if isinstance(left, (int, float)) and not isinstance(left, bool) else "")
                        + f"）。親が担当を持ったままなら、release してから立てる（--resume で断られたら、担当を返してから同じ記録でもう一度続ける）: {place}")[:1000])



def give_back_lease(cwd: Path, token: str) -> str | None:
    """take_lease で取った担当を、取った場所で返す。返せなければ、work.py の理由を入れた文。"""
    code, res, tail = lease_call("release", "--dir", str(cwd), "--token", token)
    if code == 0 and res.get("ok") is True:
        return None
    return (f"launcher が作業場所の担当を release できない（{res.get('reason') or f'終了コード {code}: {tail}'}。今の持ち主: "
            f"{res.get('holder') or 'なし'}）。担当が実行中に失われたか、release を終えられなかった。work.py status で今の担当を確かめる")[:1000]



def ask_to_stop(child: subprocess.Popen, stop: dict) -> None:
    """直下の子に TERM を 1 回だけ送る。グループには送らない（dotenvx が子へ伝え直し、子の CLI が TERM を 2 回受ける）。"""
    if "at" in stop or stop.get("reaped"):
        return
    stop["at"] = time.monotonic()
    try:
        os.kill(child.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass



def wait_for_exit(child: subprocess.Popen, timeout: float, stop: dict) -> None:
    """子の CLI が終わるのを待つ。期限が来たら TERM を送って片付けを待ち、それでも終わらなければ TimeoutExpired（いきなり KILL すると、子の CLI が
    対象に置き場を残した）。Linux では刈らずに待つ。刈らないので、止め終わるまで子の CLI とそのプロセスグループの番号は別のプロセスに
    使い回されず、終了コードも後の child.wait に残る。待つ間に自分の下へ来て終わった孤児は刈る（subreaper なので、刈らないとゾンビが溜まる）。
    Linux の外は刈るしかないので、刈ったらシグナルを伝えない印を立てる。"""
    deadline = time.monotonic() + timeout
    while True:
        r = None
        if LINUX:
            r = os.waitid(os.P_ALL, 0, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            if r is not None and r.si_pid == child.pid:
                return
            if r is not None:
                os.waitpid(r.si_pid, 0)
        elif child.poll() is not None:
            stop["reaped"] = True
            return
        now = time.monotonic()
        if "at" in stop:
            limit = stop["at"] + STOP_GRACE
            if now > (limit if stop.get("timed_out") else min(limit, deadline)):
                raise subprocess.TimeoutExpired(child.args, timeout)
        elif now > deadline:
            stop["timed_out"] = True
            ask_to_stop(child, stop)
        if r is None:
            time.sleep(0.1)



def stop_descendants(group: int) -> tuple[list[str], list[str]]:
    """自分の子孫を、残らなくなるまで（5 秒まで）止める。(止めたもの, 止められずに残ったもの) を「pid コマンド行」で返す。
    become_subreaper の後、子の CLI を止めてから呼ぶ。1 周に止めるのは自分の直接の子だけで、刈れたら終わったとみなす（刈るまでは番号を
    保つので、調べてから止めるまでに別のプロセスへ使い回されない。ゾンビに見えても止める: 主スレッドだけ終わったプロセスは、ほかの
    スレッドが動く間はゾンビに見え、刈れず、その下の子孫もまだ付け替わっていない）。子が終わると、その下の子孫が自分の下に来るので、
    次の周で止める。止めたものには、刈る前に自分で終わっていたものも入る。子の CLI のプロセスグループ（group。止めてから呼ぶ）の
    ものは、子の CLI そのもの（dotenvx の下の claude など）なので、止めて刈るが並べない。/proc を読めなければ例外を出す。"""
    def children() -> dict[int, tuple[str, bool]]:
        found = {}
        for d in os.listdir("/proc"):
            if not d.isdigit():
                continue
            try:
                with open(f"/proc/{d}/stat", "rb") as f:
                    raw = f.read()
                fields = raw[raw.rindex(b")") + 2:].split()  # コマンド名は ) を含みうる
                if int(fields[1]) != os.getpid():
                    continue
                with open(f"/proc/{d}/cmdline", "rb") as f:  # 主スレッドが終わると空になるので、そのときはコマンド名
                    args = (f.read().replace(b"\0", b" ").strip() or raw[raw.index(b"(") : raw.rindex(b")") + 1]).decode("utf-8", "replace")
            except (FileNotFoundError, ProcessLookupError):
                continue
            found[int(d)] = (f"{d} {args}"[:300], int(fields[2]) == group)
        return found

    stopped, denied = {}, {}
    deadline = time.monotonic() + 5
    while (left := children()) and time.monotonic() < deadline:
        for pid, (line, cli) in left.items():
            if not cli:
                stopped.setdefault(pid, line)
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except PermissionError as e:
                denied[pid] = f"{line}（{e!r}）"[:300]
            try:
                os.waitpid(pid, os.WNOHANG)
            except ChildProcessError:
                pass
        time.sleep(0.05)
    return sorted(v for k, v in stopped.items() if k not in left), sorted(denied.get(k, v[0]) for k, v in left.items())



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
    """launcher の out・ファイルのどれかが終わるまで待ち、1 行の JSON を出す。終われば 0（done が真）、上限まで終わらなければ 3。
    out は record.json が読めたら、--file は空でなく 5 秒書き足されなければ終わり。--pid を渡した対象は、書き手が書かずに終わっていれば
    status が lost で返す（pid は、その対象を書くために今回起こしたプロセスのもの。使い回された pid は見分けない）。"""
    ap = argparse.ArgumentParser(prog="launch.py --wait")
    ap.add_argument("out", type=Path, nargs="*")
    ap.add_argument("--file", type=Path, action="append", default=[])
    ap.add_argument("--pid", nargs=2, action="append", default=[], metavar=("TARGET", "PID_FILE"),
                    help="待つ対象（渡した out か --file）と、それを書くプロセスの pid を書いたファイル。くり返せる。"
                         "書き手が終わったのに対象が終わりの形でなければ、上限を待たずに status lost で返す")
    ap.add_argument("--seconds", type=float, default=None,
                    help=f"待つ上限（既定 {WAIT_SECONDS_UNATTENDED} 秒。対話の Claude Code のセッション〔{WAIT_ATTENDED_VARIABLE}=1〕では "
                         f"{WAIT_SECONDS_ATTENDED} 秒。ただし {WAIT_NO_BACKGROUND_VARIABLE} が立てば {WAIT_SECONDS_UNATTENDED} 秒）")
    a = ap.parse_args(argv)
    if not a.out and not a.file:
        ap.error("待つ launcher の out か --file を 1 つ以上渡す")
    targets = [("out", o) for o in a.out] + [("file", f) for f in a.file]
    known = {os.path.abspath(x) for _, x in targets}
    pids = {}
    for target, pid_file in a.pid:
        key = os.path.abspath(target)
        if key not in known:
            ap.error(f"--pid の待つ対象 {target} が、渡した out・--file のどれでもない")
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

    def read(kind, x, settled):
        """終わりの形なら finished の 1 行、でなければ None と、終わりでない理由（lost の文に使う）。"""
        if kind == "out":
            try:
                r = obj(json.loads((x / "record.json").read_text(encoding="utf-8")))
            except FileNotFoundError:
                return None, "record.json が無い（記録を書かずに止まった）"
            except OSError as e:
                return None, f"record.json を読めない（{e.strerror or e!r}）"
            except ValueError:
                return None, "record.json が JSON として読めない（書きかけのまま止まった）"
            return {"out": str(x), "status": r.get("status"), "problems": list(r.get("problems") or [])[:5]}, ""
        try:
            st = x.stat()
        except OSError:
            return None, "ファイルが無い（書かずに終わった）"
        if st.st_size > 0 and (settled or time.time() - st.st_mtime >= 5):
            return {"file": str(x)}, ""
        return None, "ファイルが空のまま（書かずに終わった）"

    def finished():
        got = []
        for kind, x in targets:
            g, _ = read(kind, x, False)
            pid = pids.get(os.path.abspath(x))
            if g is None and pid is not None and writer_gone(pid):
                g, why = read(kind, x, True)
                if g is None:
                    g = {kind: str(x), "status": "lost", "problems": [f"書き手（pid {pid}）は終わったが、{why}"]}
            if g is not None:
                got.append(g)
        return got

    while True:
        got = finished()
        if got:
            seen = {g.get("out") or g.get("file") for g in got}
            line = {"done": True, "finished": got, "pending": [str(x) for x in [*a.out, *a.file] if str(x) not in seen]}
            if "out" in got[0]:
                line.update(status=got[0]["status"], problems=got[0]["problems"], out=got[0]["out"])
            print(json.dumps(line, ensure_ascii=False))
            return 0
        if time.monotonic() >= deadline:
            print(json.dumps({"done": False, "pending": [str(x) for x in [*a.out, *a.file]], "waited_s": seconds}, ensure_ascii=False))
            return 3
        time.sleep(min(2, max(deadline - time.monotonic(), 0.05)))


READ_ONLY_CONTRACT = ("あなたが居る場所は、対象の作業ツリーの使い捨ての写しで、remote は無い。テスト・検査・壊して試すことは、この写しか、"
                      "`mktemp -d` に作った別の写しで行う。元の作業ツリーや、写しの外のファイルを変えない。push・PR・コメントなど外への操作をしない。"
                      "壊して試した変更は、次の確かめの前に `git checkout -- <ファイル>` で戻す。\n")
WRITE_LIMITS = "この作業場所の中だけに書き、今のブランチに commit する。push・PR・コメントなど外への操作はしない。\n"
CHILD_HEAD = f"{NAME} の launcher が渡す依頼文（この行の下の全文が依頼。入口のスキル `{NAME}:bb-writ` は呼ばない）:\n\n"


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
        status = git(cwd, "--no-optional-locks", "status", "--porcelain", "--untracked-files=normal", "--ignore-submodules=dirty")
    except (OSError, subprocess.SubprocessError):
        return None
    return None if head.returncode or status.returncode or status.stdout.strip() else head.stdout.strip()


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


def child_env() -> dict:
    env = {k: v for k, v in os.environ.items() if k not in DROP}
    env.update(BB_WRIT_CHILD="1", CLAUDE_CODE_DISABLE_BACKGROUND_TASKS="1", GIT_TERMINAL_PROMPT="0")
    return env


def command(a, session: str, resume: bool) -> list:
    tools = ["Bash", "Read", "Grep", "Glob", "Skill", "WebFetch", "WebSearch"] + (["Edit", "Write", "NotebookEdit"] if a.write else [])
    deny = [f"Skill({NAME}:bb-writ)", "Agent", "Workflow"] + ([] if a.write else ["Edit", "Write", "NotebookEdit"])
    return ["claude", "-p", "--output-format", "json", "--model", a.model, "--effort", a.effort, "--plugin-dir", str(PLUGIN),
            "--strict-mcp-config", "--allowedTools", ",".join(tools), "--disallowedTools", ",".join(deny),
            *(["--resume", session] if resume else ["--session-id", session])]


def run_child(a, cmd: list, prompt: str, where: Path, out: Path, budget: float, stop: dict) -> dict:
    """子を 1 回動かし、終わり方と出力を返す。時間切れとシグナルでは TERM を送って片付けを待つ。残した子孫は止める。"""
    with open(out / "stdin.md", "w+", encoding="utf-8", errors="backslashreplace") as given:  # 引数で渡すと、長い依頼文で起動できない
        given.write(prompt)
        given.flush()
        given.seek(0)
        child = subprocess.Popen(cmd, cwd=where, env=child_env(), stdin=given, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    stop["child"] = child
    stop.pop("reaped", None)
    if "sig" in stop:
        ask_to_stop(child, stop)
    data = {"stdout": bytearray(), "stderr": bytearray()}

    def drain(k, f):
        while chunk := f.read1(65536):
            data[k] += chunk
    readers = [threading.Thread(target=drain, args=(k, f), daemon=True) for k, f in (("stdout", child.stdout), ("stderr", child.stderr))]
    for t in readers:
        t.start()
    timed_out, left = False, []
    try:
        wait_for_exit(child, max(budget, 1), stop)
    except subprocess.TimeoutExpired:
        timed_out = True
    finally:
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        stop["reaped"] = True
        child.wait(timeout=10)
        if LINUX:
            _, left = stop_descendants(child.pid)
    for t in readers:
        t.join(timeout=10)
    text = {k: bytes(v).decode("utf-8", "replace") for k, v in data.items()}
    (out / "stdout.json").write_text(text["stdout"], encoding="utf-8")
    (out / "stderr.log").write_text(text["stderr"], encoding="utf-8")
    return {"rc": child.returncode, "timed_out": timed_out or bool(stop.get("timed_out")), "left": left, "stderr": text["stderr"],
            **parse_claude(text["stdout"])}


def judge(a, got: dict, where: Path) -> dict:
    """子の終わり方と報告から、記録の status と理由を決める。"""
    tail = got["stderr"].strip().splitlines()[-5:]
    failed = got["rc"] != 0 or got.get("is_error") or not got["text"]
    if got["left"]:
        return {"status": "failed", "problems": ["子が起こしたプロセスを止められない"] + got["left"][:20]}
    if (failed or got["timed_out"]) and QUOTA.search(got["stderr"][-4000:] + " ".join(got["errors"])):
        return {"status": "quota", "problems": ["利用枠の上限に当たった"] + got["errors"] + tail}
    if got["timed_out"]:
        return {"status": "timeout", "problems": [f"{a.timeout} 秒で終わらなかった"]}
    if failed:
        return {"status": "failed", "problems": [f"終了コード {got['rc']}"] + got["errors"] + tail}
    report, problems = check_report(got["text"], where, a.audit)
    ran = check_execution(report)[0] if report is not None else None
    rec = {"status": "invalid-report" if problems else "ok", "report": report, "problems": problems, "execution": ran}
    if a.audit and not problems:
        rec.update(deliver=report["deliver"], risk=report["risk"])
    if not problems and ran in (None, "no") and not a.write:
        rec.update(status="not-run", problems=[unfinished(report["execution"].get("commands", [])) if ran == "no"
                                               else "報告に実行の欄（execution）が無い（読んだだけの報告として扱う）"])
    return rec


def next_step(rec: dict) -> str | None:
    if rec["write"] or not rec.get("head"):
        return None
    if rec["audit"] and rec["status"] in ("ok", "not-run"):
        return ("監査役の判定は届けてよい（deliver: yes）。報告が挙げた整える点を直して記録に書く（監査は立て直さない）" if rec.get("deliver") == "yes" else
                "監査役の判定は差し戻し（deliver: no。関門に数えない）。挙がった項目を閉じ、直した commit で監査役を立て直す")
    if rec["status"] == "ok":
        return ("指摘は、直す前に、作業の記録（claim の note.path）の「指摘の扱い」の欄に、指摘ごとの扱いと理由を書く（push・pr は空なら拒否される）。"
                "監査役（--audit）は、直しを commit し終えて HEAD を動かさないと決めてから立てる")
    if rec["status"] == "not-run" and rec.get("execution") == "no":
        return "子が対象のテストを実行できなかった。親が同じ commit で実行して証拠を記録に書き、op run に --not-run <理由> を付ける（`playbook-deliver`）"
    return None


class Parser(argparse.ArgumentParser):
    """引数の誤りと、起動の前の拒否。--out がまだ無ければ rejected の記録を書き、--wait がすぐ返れるようにする。"""
    out = None

    def error(self, message):
        if self.out is not None and not self.out.exists():
            try:
                self.out.mkdir(parents=True)
                (self.out / "record.json").write_text(json.dumps({"status": "rejected", "problems": [message], "out": str(self.out)}, ensure_ascii=False), encoding="utf-8")
            except OSError:
                pass
        super().error(message)


def options(argv: list) -> argparse.Namespace:
    ap = Parser(prog="launch.py")
    ap.add_argument("--cwd", type=Path)
    ap.add_argument("--prompt-file", type=Path, required=True)
    ap.add_argument("--model")
    ap.add_argument("--effort")
    ap.add_argument("--write", action="store_true", help="作業場所に書いて commit する子（既定は読み取り専用）")
    ap.add_argument("--hardest", action="store_true", help="最も難しい依頼を任せる書く子。--write と一緒に渡す")
    ap.add_argument("--interrogate", action="store_true", help="interrogate の審査役")
    ap.add_argument("--audit", action="store_true", help="返す前の判定（遵守の監査役）")
    ap.add_argument("--timeout", type=int)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--resume", type=Path)
    loose = argparse.ArgumentParser(add_help=False)
    loose.add_argument("--out", type=Path)
    ap.out = getattr(loose.parse_known_args([x for x in argv if x != "--out"] if argv[-1:] == ["--out"] else argv)[0], "out", None)
    if ap.out is not None and (ap.out / "record.json").is_file():
        try:  # 拒んだ記録だけの --out は、同じ道筋で打ち直せるように消す
            if json.loads((ap.out / "record.json").read_text(encoding="utf-8")).get("status") == "rejected" and len(list(ap.out.iterdir())) == 1:
                shutil.rmtree(ap.out)
        except (OSError, ValueError, AttributeError):
            pass
    a = ap.parse_args(argv)
    if not a.prompt_file.is_file():
        ap.error(f"依頼文が無い: {a.prompt_file}")
    a.prev = None
    if a.resume:
        if any((a.cwd, a.model, a.effort, a.write, a.hardest, a.interrogate, a.audit)):
            ap.error("--resume では、対象・モデル・役割を前の記録から取る。一緒に渡さない")
        try:
            a.prev = json.loads((a.resume / "record.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            ap.error(f"--resume の記録を読めない: {e!r}")
        if not a.prev.get("resumable"):
            ap.error(f"--resume の記録は続きから起動できない（status: {a.prev.get('status')}）")
        a.cwd, a.model, a.effort, a.role = Path(a.prev["cwd"]), a.prev["model_requested"], a.prev["effort_requested"], a.prev["role"]
        a.write, a.interrogate, a.audit = a.prev["write"], a.prev["interrogate"], a.prev["audit"]
        if not Path(a.prev["where"]).is_dir():
            ap.error(f"--resume の子が居た場所が無い: {a.prev['where']}")
        if not a.write and a.prev.get("head") != clean_head(a.cwd):
            ap.error("--resume の子が見た commit と、対象の今の HEAD・作業ツリーが違う。最初から起動し直す")
    else:
        if not a.cwd:
            ap.error("--cwd が要る")
        if a.write + a.interrogate + a.audit > 1:
            ap.error("--write・--interrogate・--audit は同時に渡さない（別の子にする）")
        if a.hardest and not a.write:
            ap.error("--hardest は --write と一緒に渡す")
        a.role = "audit" if a.audit else "interrogate" if a.interrogate else ("hardest" if a.hardest else "write") if a.write else "read"
        a.model, a.effort = a.model or CHOICES[a.role][0], a.effort or CHOICES[a.role][1]
    a.cwd = a.cwd.resolve()
    if not a.cwd.is_dir():
        ap.error(f"対象のディレクトリが無い: {a.cwd}")
    if a.timeout is not None and a.timeout < 0:
        ap.error("--timeout は正の秒数にする")
    a.timeout = a.timeout or TIMEOUTS.get(a.role, 1800)
    a.out = (a.out or state_dir() / "delegations" / f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}").resolve()
    try:
        a.out.mkdir(parents=True)
    except FileExistsError:
        ap.error(f"--out がもうある（前の記録を上書きしない）: {a.out}")
    except OSError as e:
        ap.error(f"--out を作れない: {e!r}")
    return a


def main(argv: list) -> int:
    if argv[:1] == ["--wait"]:
        return wait_main(argv[1:])
    a = options(argv)
    state_dir().mkdir(parents=True, exist_ok=True)
    ask = a.prompt_file.read_text(encoding="utf-8")
    (a.out / "prompt.md").write_text(ask, encoding="utf-8")
    contract = CONTRACT + (WRITE_CONTRACT + WRITE_LIMITS if a.write else READ_ONLY_CONTRACT) + (AUDIT_CONTRACT if a.audit else "")
    rec = {"host": "claude", "cwd": str(a.cwd), "role": a.role, "model_requested": a.model, "effort_requested": a.effort, "timeout_s": a.timeout,
           "write": a.write, "interrogate": a.interrogate, "audit": a.audit, "out": str(a.out), "head": clean_head(a.cwd),
           **({"resumed_from": str(a.resume.resolve())} if a.resume else {})}
    began, stop, lease, place, where, refs = time.monotonic(), {}, None, None, a.cwd, None
    try:
        if not shutil.which("claude"):
            raise LeaseRefused("claude が PATH に無い")

        def forward(n, _frame):
            stop.setdefault("sig", n)
            if stop.get("child") is not None and not stop.get("reaped"):
                ask_to_stop(stop["child"], stop)
        for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            if signal.getsignal(s) is not signal.SIG_IGN:
                signal.signal(s, forward)
        if a.write:
            refs = other_refs(a.cwd)
            lease = take_lease(lease_place(a.cwd), f"launcher {a.out.name}", a.timeout)
        elif a.prev:
            where, place = Path(a.prev["where"]), a.prev.get("place") and Path(a.prev["place"])
        else:
            place = Path(tempfile.mkdtemp(prefix="bb-writ-snapshot-")) / (worktree_top(a.cwd) or a.cwd).name
            where = snapshot(a.cwd, place)
        rec["where"], rec["place"] = str(where), str(place) if place else None
        if LINUX:
            become_subreaper()
        session, resume, prompt = (a.prev["session"], True, ask + contract) if a.prev else (str(uuid.uuid4()), False, CHILD_HEAD + ask + contract)
        while True:
            rec.update(session=session, model_requested=a.model, effort_requested=a.effort)
            got = run_child(a, command(a, session, resume), prompt, where, a.out, a.timeout - (time.monotonic() - began), stop)
            unusable = (not resume and a.model in FALLBACK and got.get("is_error") is True and got.get("api_error_status") in (404, 429)
                        and not got["usage"].get("cost_usd") and "sig" not in stop)
            if unusable:
                rec["model_fallback"] = {"from": a.model, "why": got["errors"][:1]}
                (a.model, a.effort), session = FALLBACK[a.model], str(uuid.uuid4())
                continue
            for k in ("report", "execution", "deliver", "risk"):
                rec.pop(k, None)
            rec.update(judge(a, got, where), exit_code=got["rc"], model_effective=got["model_effective"], usage=got["usage"])
            (a.out / "report.md").write_text(got["text"], encoding="utf-8", errors="backslashreplace")
            left = a.timeout - (time.monotonic() - began)
            if rec["status"] != "invalid-report" or "report_fix" in rec or left < FIX_BUDGET or "sig" in stop:
                break
            rec["report_fix"] = {"asked": rec["problems"]}  # 照合は緩めず、同じ会話の続きで 1 回だけ直させる
            (a.out / "report.md").replace(a.out / "report-before-fix.md")
            resume, prompt = True, fix_prompt(rec["problems"], where) + contract
        if got["model_effective"] and not any(re.sub(r"\[.*\]$", "", a.model).lower() in m.lower() for m in got["model_effective"]):
            rec["model_substituted"] = True
    except LeaseRefused as e:
        rec.update(status="unavailable", problems=[str(e)])
    except subprocess.CalledProcessError as e:
        rec.update(status="failed", problems=[f"対象の写しを作れない（{' '.join(e.cmd[7:9])}）: {(e.stderr or '')[-500:]}"])
    except Exception as e:
        rec.update(status="failed", problems=[f"子を起動できないか、結果を読めない: {e!r}"[:600]])
    if refs is not None and (moved := {n for n in refs.keys() | other_refs(a.cwd).keys() if refs.get(n) != other_refs(a.cwd).get(n)}):
        rec.update(status="failed", problems=[f"書く子が、自分のブランチ以外の ref を変えた: {', '.join(sorted(moved)[:20])}"] + rec.get("problems", []))
    if lease and (lost := give_back_lease(lease_place(a.cwd), lease)):
        rec.update(status="failed", problems=rec.get("problems", []) + [lost])
    if a.write:
        rec["head"] = None
    elif rec["head"] and clean_head(a.cwd) != rec["head"]:
        rec.update(head=None, head_lost="子が動く間に、対象の HEAD か作業ツリーが変わった")
    if "sig" in stop:
        rec["stopped_by_signal"] = stop["sig"]
    # 続けられるのは、途中で止まった子（時間切れ・利用枠・シグナル）と、足りない点を直させる書く子
    rec["resumable"] = bool(rec.get("session")) and (rec["status"] in ("timeout", "quota") or "sig" in stop
                                                     or (a.write and rec["status"] in ("ok", "invalid-report")))
    if place and not rec["resumable"]:
        shutil.rmtree(place.parent, ignore_errors=True)
    if hint := next_step(rec):
        rec["next"] = hint
    rec.update(duration_s=round(time.monotonic() - began, 1), at=round(time.time(), 3))
    line = json.dumps(rec, ensure_ascii=False)
    (a.out / "record.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8", errors="backslashreplace")
    with open(state_dir() / "delegations.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({k: v for k, v in rec.items() if k != "report"}) + "\n")
    print(line)
    return 0 if rec["status"] == "ok" else 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

#!/usr/bin/env python3
"""PreToolUse の hook（hooks/hooks.json）。関門（work.py op run・save）を通さずに外へ出す操作を拒否する。

- 入口 bb-writ か本体 conduct を呼んだスレッドで、Bash の git push・gh pr create/merge/ready・gh release create と、gh api で PR・マージ・
  リリース・ref・ファイルを書く呼び出しを拒否する。
- 同じスレッドで、GitHub の接続の道具（MCP）が PR・マージ・ファイルを書く呼び出しを、work.py op begin で始めた操作が無ければ拒否する。
- 同じスレッドの `Agent` の子（hook の入力に agent_id がある）では、始めた操作があっても、上の操作をすべて拒否する。

op run と save の中の push は Bash を通らないので、ここには来ない。入口を呼んでいないスレッドと、判定できない入力は通す。
忘れて飛ばすのを止めるためのもので、普段の書き方（連結、複数行の引用符、heredoc、前置きの代入、env・timeout などの包み）だけを読む。
sh -c '…'・eval・変数に入れたコマンド名・スクリプトの中の push は読まない。標準ライブラリだけ。
"""
import json
import os
import re
import sys
from pathlib import Path

# 入口を呼んだ印。Skill ツールの呼び出しと、利用者がスラッシュで呼んだときの記録（本文の先頭の <command-message>・<command-name>。
# 2026-11-18、Claude Code 2.1.327 で確かめた形）。短い名前 /bb-writ で呼んだ記録の名前は /bb-writ のまま（2026-12-06 に会話記録の形で見た）。
# 本体 bb-writ-cloud:conduct も印に数える（続きの引き受けや要約の後に、入口を通らずに本体を直に呼んだセッションも、進め方の全文を持つ）。
# 本体の短い名前 conduct は数えない（ほかのプラグインの同じ名前のスキルと区別できない）。
# 子（subagent）の Bash でも、hook に届く会話記録は親のもの（2026-11-20、2.1.328 に、そのころ fork した入口の子で見た形）
ENTRY_SKILLS = {"bb-writ-cloud:bb-writ", "bb-writ", "bb-writ-cloud:conduct"}
SLASH_NAMES = {"/bb-writ-cloud:bb-writ", "/bb-writ", "/bb-writ-cloud:conduct"}
SLASH_HEADS = ("<command-message>", "<command-name>")

SEPARATORS = set(";&|{}!\n")
KEYWORDS = {"then", "else", "do", "elif", "if", "while", "until"}
WRAPPERS = {"env": {"-u", "--unset", "-C", "--chdir", "-S", "--split-string"},
            "sudo": {"-u", "--user", "-g", "--group", "-C", "--close-from", "-h", "--host", "-p", "--prompt"},
            "nice": {"-n", "--adjustment"}, "time": {"-f", "--format", "-o", "--output"},
            "nohup": set(), "command": set(), "builtin": set(), "exec": {"-a"}, "setsid": set(), "stdbuf": {"-i", "-o", "-e"}}
TIMEOUT_WITH_VALUE = {"-s", "--signal", "-k", "--kill-after"}
GIT_WITH_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--super-prefix", "--config-env",
                  "--attr-source"}
GH_WITH_VALUE = {"-R", "--repo"}
NOT_SENT = {"--dry-run", "-n", "--help", "-h"}
PUSH_WITH_VALUE = {"-o", "--push-option", "--receive-pack", "--exec", "--repo"}
HELP = {"--help", "-h"}  # git の大域の引数の使い方を見るだけの指定。gh は --help だけ（gh の -h は副コマンドによって値になる）


def closing(command: str, i: int, open_: str, close: str) -> int:
    depth = 0
    for j in range(i, len(command)):
        if command[j] == open_:
            depth += 1
        elif command[j] == close:
            depth -= 1
            if depth == 0:
                return j + 1
    return len(command)


def segments(command: str):
    return parse(command, 0, None)[0]


def parse(command: str, i: int, until):
    """command[i:] を区切りごとの語の並びに分け、(並びの一覧, 読み終えた位置) を返す。until が ")" か "`" なら、対応する
    閉じ（置き換えの終わり）で止まる。コマンドの置き換え（$( ) と `）の中は再帰で読んで並びに足し、外側では 1 つの語にする
    （二重引用符の中でも、引数の中でも、外側のコマンドを切らない）。一重引用符の中、${…}・$((…))、<<< の語、語の頭の # からの
    注釈、行の継続（\\ と改行）、heredoc（<<語）の本文の行は、コマンドとして読まない。手間は入力の長さに比例する
    （置き換えの入れ子が Python の再帰の上限を超えると例外になり、main が通す）。"""
    n = len(command)
    segs, words, word = [], [], []
    started, in_dq, depth, heredocs = False, False, 0, []

    def flush():
        nonlocal started
        if word or started:
            words.append("".join(word))
        word.clear()
        started = False

    def cut():
        nonlocal words
        flush()
        if words:
            segs.append(words)
        words = []

    while i < n:
        ch = command[i]
        if in_dq:
            if ch == "\\" and i + 1 < n:
                if command[i + 1] != "\n":
                    word.append(command[i + 1])
                i += 2
            elif ch == '"':
                in_dq, started = False, True
                i += 1
            elif command.startswith("$((", i) or command.startswith("${", i):
                j = closing(command, i + 1, command[i + 1], ")" if command[i + 1] == "(" else "}")
                word.append(command[i:j])
                i = j
            elif command.startswith("$(", i) or ch == "`":
                inner, i = parse(command, i + (2 if ch == "$" else 1), ")" if ch == "$" else "`")
                segs.extend(inner)
                word.append("$()")
            else:
                word.append(ch)
                i += 1
            continue
        if until == "`" and ch == "`" or until == ")" and ch == ")" and depth == 0:
            cut()
            return segs, i + 1
        if ch == "'":
            end = command.find("'", i + 1)
            end = n if end == -1 else end
            word.append(command[i + 1:end])
            started = True
            i = end + 1
        elif ch == '"':
            in_dq, started = True, True
            i += 1
        elif ch == "\\" and i + 1 < n:
            if command[i + 1] != "\n":
                word.append(command[i + 1])
            i += 2
        elif ch == "#" and not word and not started:
            end = command.find("\n", i)
            i = n if end == -1 else end
        elif command.startswith("<<<", i):
            word.append("<<<")
            i += 3
        elif command.startswith("<<", i):
            flush()
            strip_tabs = command.startswith("<<-", i)
            j = i + 2 + strip_tabs
            while j < n and command[j] in " \t":
                j += 1
            k = j
            while k < n and not command[k].isspace() and command[k] not in ";&|()<>":
                k += 1
            if k > j:
                heredocs.append((command[j:k].replace("'", "").replace('"', "").replace("\\", ""), strip_tabs))
            i = k
        elif command.startswith("$((", i) or command.startswith("${", i):
            j = closing(command, i + 1, command[i + 1], ")" if command[i + 1] == "(" else "}")
            word.append(command[i:j])
            i = j
        elif command.startswith("$(", i) or ch == "`":
            inner, i = parse(command, i + (2 if ch == "$" else 1), ")" if ch == "$" else "`")
            segs.extend(inner)
            word.append("$()")
        elif ch == "(":
            cut()
            depth += 1
            i += 1
        elif ch == ")":
            cut()
            depth = max(depth - 1, 0)
            i += 1
        elif ch == "\n" and heredocs:
            cut()
            for delim, strip_tabs in heredocs:
                start = i + 1
                while True:
                    end = command.find("\n", start)
                    line = command[start:n if end == -1 else end]
                    if (line.lstrip("\t") if strip_tabs else line) == delim or end == -1:
                        i = n if end == -1 else end
                        break
                    start = end + 1
            heredocs = []
            i += 1
        elif ch in "<>":  # 向け直しの演算子（>&・<&・>|・>>）の & と | は区切りでない。語の途中なら語を切る（2> の 2 は残す）
            if word and not "".join(word).isdigit():
                flush()
            word.append(ch)
            if i + 1 < n and command[i + 1] in "&|>":
                word.append(command[i + 1])
                i += 1
            i += 1
        elif ch in SEPARATORS and not (ch in "{}" and word):  # 語の途中の波かっこ（gh api の {owner}）は区切りでない
            cut()
            i += 1
        elif ch.isspace():
            flush()
            i += 1
        else:
            word.append(ch)
            i += 1
    cut()
    return segs, n


def outward(command: str) -> bool:
    for w in segments(command):
        i, n = 0, len(w)
        while i < n:
            head = w[i]
            if head in KEYWORDS or ("=" in head and head.split("=", 1)[0].isidentifier()):
                i += 1
            elif redirect(head):
                i += redirect(head)
            elif head in WRAPPERS:
                i += 1
                while i < n and w[i].startswith("-"):
                    i += 2 if w[i] in WRAPPERS[head] else 1
            elif head == "timeout":
                i += 1
                while i < n and w[i].startswith("-"):
                    i += 2 if w[i] in TIMEOUT_WITH_VALUE else 1
                i += 1
            elif head == "dotenvx" and w[i + 1:i + 2] == ["run"]:
                i += 2
                while i < n and w[i] != "--":
                    i += 1
                i += 1
            else:
                break
        if i >= n:
            continue
        tool, i = w[i].rsplit("/", 1)[-1], i + 1
        if tool == "git":
            help_ = False
            while i < n and (w[i].startswith("-") or redirect(w[i])):
                help_ = help_ or w[i] in HELP
                i += 2 if w[i] in GIT_WITH_VALUE or redirect(w[i]) == 2 else 1
            if w[i:i + 1] == ["push"] and not help_ and not dry_or_help(w[i + 1:]):
                return True
        elif tool == "gh":
            sub = []
            while i < n and len(sub) < 2:
                if sub == ["api"]:
                    break
                if w[i].startswith("-"):
                    i += 2 if w[i] in GH_WITH_VALUE else 1
                else:
                    sub.append(w[i])
                    i += 1
            if "--help" in w[i:]:
                continue
            if sub in (["pr", "create"], ["pr", "merge"], ["pr", "ready"], ["release", "create"]) or (sub[:1] == ["api"] and api_write(sub[1:] + w[i:])):
                return True
    return False


API_WITH_VALUE = {"-H", "--header", "-q", "--jq", "-t", "--template", "--hostname", "-p", "--preview", "--cache"}
API_FIELD = {"-f", "--raw-field", "-F", "--field", "--input"}
API_GUARDED = re.compile(r"/?repos/[^/]+/[^/]+/(pulls(/\d+(/merge|/update-branch)?)?|releases(/\d+)?|merges|contents/.+|git/(refs|commits|trees|tags|blobs)(/.*)?)/?")


def api_write(args: list) -> bool:
    """gh api の引数が、PR・マージ・リリース・ref・ファイルを書く呼び出しか。GraphQL は PR を変える mutation だけを見る。"""
    method, fields, path, k = None, [], None, 0
    while k < len(args):
        a = args[k]
        name, eq, value = a.partition("=")
        if a in ("-X", "--method"):
            method, k = args[k + 1] if k + 1 < len(args) else "", k + 1
        elif name == "--method" and eq:
            method = value
        elif a.startswith("-X") and len(a) > 2:
            method = a[2:]
        elif a in API_FIELD:
            fields.append(args[k + 1] if k + 1 < len(args) else "")
            k += 1
        elif (name in API_FIELD and eq) or (a[:2] in ("-f", "-F") and len(a) > 2):
            fields.append(a)
        elif a in API_WITH_VALUE:
            k += 1
        elif not a.startswith("-") and path is None:
            path = a
        k += 1
    if path is None:
        return False
    if path.strip("/") == "graphql":
        return any(re.search(r"mutation.*(PullRequest|Release|createRef|createCommit)", f, re.S) for f in fields)
    method = (method or ("POST" if fields else "GET")).upper()
    return method != "GET" and bool(API_GUARDED.fullmatch(re.sub(r"^https://api\.github\.com", "", path).split("?")[0]))


def redirect(word: str) -> int:
    rest = word.lstrip("0123456789")
    if rest[:1] not in ("<", ">"):
        return 0
    return 2 if rest in ("<", ">", ">>", ">&", "<&", ">|") else 1


def dry_or_help(args: list) -> bool:
    k = 0
    while k < len(args):
        if args[k] in PUSH_WITH_VALUE:
            k += 2
            continue
        if args[k] in NOT_SENT:
            return True
        k += 1
    return False


REASON = ("bb-writ-cloud: 外に出す操作は `playbook-deliver` のとおりに行う。途中の保存は work.py save、届ける push・PR・マージ・リリースは "
          "work.py op run（審査・監査役・作業の記録が揃ってから）。GitHub の接続の道具を使うときは、先に work.py op begin を通す。"
          "work.py を実行できなければ、出さずにエラーを利用者に返す。")
CHILD_REASON = "bb-writ-cloud: 子は、push・PR・マージなど外への操作をしない。結果を報告に書き、親に任せる。"
MCP_WRITE = re.compile(r"mcp__.*__(create_pull_request|update_pull_request|merge_pull_request|update_pull_request_branch|push_files|create_or_update_file|"
                       r"delete_file|create_branch|create_release)(_\w+)?")


def begun() -> bool:
    """work.py op begin で始めて、まだ閉じていない push・pr・merge・release の操作があるか。"""
    place = Path(os.environ.get("BB_WRIT_STATE_DIR", Path.home() / ".local" / "state" / "bb-writ")) / "work"
    for f in place.glob("*/ops.jsonl"):
        state = {}
        for line in f.read_text(encoding="utf-8", errors="replace").split("\n"):
            if line.strip():
                e = json.loads(line)
                state[e.get("key")] = e.get("state")
        if any(v == "begun" and str(k).split(":")[0] in ("push", "pr", "merge", "release") for k, v in state.items()):
            return True
    return False


def used_entry(path: str) -> bool:
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if "bb-writ" not in line:
                continue
            try:
                if entry_in(json.loads(line)):
                    return True
            except Exception:
                continue
    return False


def slash_name(text: str):
    if not text.lstrip().startswith(SLASH_HEADS):
        return None
    start = text.find("<command-name>")
    end = text.find("</command-name>", start)
    return text[start + len("<command-name>"):end].strip() if start != -1 and end != -1 else None


def entry_in(row: dict) -> bool:
    """1 行が入口（か本体）を呼んだ印か。Skill ツールの呼び出しか、利用者の行の先頭のスラッシュの記録の名前が入口・本体のもの。
    書き手の本文や道具の結果、ほかのスラッシュの引数に写った印の文字列は数えない。"""
    message = row.get("message") or {}
    content, by_user = message.get("content"), message.get("role") == "user"
    if isinstance(content, str):
        return by_user and slash_name(content) in SLASH_NAMES
    for b in content if isinstance(content, list) else []:
        if b.get("type") == "tool_use" and b.get("name") == "Skill" and (b.get("input") or {}).get("skill") in ENTRY_SKILLS:
            return True
        if by_user and b.get("type") == "text" and slash_name(b.get("text") or "") in SLASH_NAMES:
            return True
    return False


def main() -> int:
    child = False
    try:
        d = json.load(sys.stdin)
        child = bool(d.get("agent_id"))  # Agent ツールの子の中で起きた呼び出しにだけ付く
        tool = d.get("tool_name") or ""
        if tool == "Bash":
            stop = outward((d.get("tool_input") or {}).get("command") or "")
        else:
            stop = bool(MCP_WRITE.fullmatch(tool)) and (child or not begun())
        if not stop or not used_entry(d.get("transcript_path")):
            return 0
    except Exception:
        return 0
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": CHILD_REASON if child else REASON}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())

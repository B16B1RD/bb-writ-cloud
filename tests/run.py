"""全テスト（または引数に渡したテストの名前・モジュール）を、テスト 1 つにつき 1 つのプロセスで、並べて回す。

リポジトリの根で `python3 -B tests/run.py [-j N] [--shard K/N] [名前 ...]`。並べる数の既定は os.cpu_count()。
--shard K/N は、テストを見つけた順に N 個おきに分けた K 番目だけを回す（CI で 1 つの OS を複数の job に分けるため）。
順に回すと約 630 秒かかり、モジュールごとに並べても最も遅いモジュール（test_launch の約 425 秒）で止まるので、テストごとに分ける。
落ちたテストの名前と出力を出し、最後に集計（Ran N tests in S s、飛ばした理由ごとの回数、落ちたテストの名前、unittest と同じ形の OK か
FAILED (...)）を出す。飛ばした理由は、子の unittest の -v の出力から読む（通ったテストの出力は出さないため）。回数は、subTest ごとの飛ばしも数える。
全部が通ったとき（飛ばしたテストを含む）だけ 0 で終わる。読み込めないテストが 1 つでもあれば、回す前に止まる。
"""
import argparse
import ast
import os
import re
import subprocess
import sys
import time
import unittest
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed

import process_limit  # noqa: F401  このプロセスと子に上限を掛ける（tests/process_limit.py）


def test_ids(suite):
    for t in suite:
        if isinstance(t, unittest.TestSuite):
            yield from test_ids(t)
        else:
            yield t.id()


def run_one(test_id):
    r = subprocess.run([sys.executable, "-B", "-m", "unittest", "-v", test_id], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                       errors="replace")
    # 集計は出力の末尾にある（テストが自分で出した同じ形の行と取り違えないよう、最後の一致を読む）
    ran = re.findall(r"^Ran (\d+) tests? in ", r.stdout, re.M)
    status = re.findall(r"^(?:OK|FAILED)(?: \((.*)\))?$", r.stdout, re.M)
    counts = Counter({k: int(v) for k, v in re.findall(r"([a-z][a-z ]*)=(\d+)", status[-1])} if status else {})
    if r.returncode != 0 and not counts["failures"] + counts["errors"]:
        counts["errors"] += 1  # 集計を出さずに終わった・テストが無かった（unittest は 5 で終わる）
    # 理由は repr で出る（中に ' があれば " で囲む）。subTest の中の skipTest は、1 つのテストに何行も出る
    skips = Counter(ast.literal_eval(s) for s in re.findall(
        r"""^(?:.*? \.\.\. )?skipped ('(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")$""", r.stdout, re.M))
    unread = counts["skipped"] - skips.total()
    if unread > 0:  # テストの出力が同じ行に混ざった
        skips["（理由を読めなかった）"] += unread
    return test_id, r.returncode, int(ran[-1]) if ran else 0, counts, skips, r.stdout


def shard(text):
    k, _, n = text.partition("/")
    if not (k.isdigit() and n.isdigit() and 1 <= int(k) <= int(n)):
        raise argparse.ArgumentTypeError(f"K/N の形で 1 <= K <= N にする: {text}")
    return int(k), int(n)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("-j", type=int, default=os.cpu_count(), help="同時に回す数（既定は CPU の数）")
    ap.add_argument("--shard", type=shard, default=(1, 1), help="K/N: N 個に分けた K 番目だけを回す")
    ap.add_argument("names", nargs="*", help="テストの名前かモジュール（例 tests.test_work）。無ければ tests の下の全部")
    args = ap.parse_args()
    sys.path.insert(0, os.getcwd())  # 名前を渡したときも、python3 -m unittest と同じく根から読む
    loader = unittest.TestLoader()
    suite = loader.loadTestsFromNames(args.names) if args.names else loader.discover("tests", top_level_dir=".")
    if loader.errors:
        print("\n".join(loader.errors), file=sys.stderr)
        sys.exit(f"テストを読み込めない（{len(loader.errors)} 件）")
    k, n = args.shard
    ids = list(test_ids(suite))[k - 1::n]
    start = time.monotonic()
    total, counts, skips, failed = 0, Counter(), Counter(), []
    with ThreadPoolExecutor(max_workers=max(1, args.j)) as pool:
        for f in as_completed([pool.submit(run_one, i) for i in ids]):
            test_id, rc, ran, c, s, out = f.result()
            total, counts, skips = total + ran, counts + c, skips + s
            if rc != 0:
                failed.append(test_id)
                print(f"{'=' * 70}\nFAIL: {test_id}（終了コード {rc}）\n{'-' * 70}\n{out}", flush=True)
    print(f"{'-' * 70}\nRan {total} tests in {time.monotonic() - start:.1f}s\n")
    if skips:
        print(f"飛ばした理由（計 {skips.total()} 回）:")
        print("\n".join(f"  {n} 回: {why}" for why, n in sorted(skips.items(), key=lambda x: (-x[1], x[0]))))
    detail = ", ".join(f"{k}={counts[k]}" for k in sorted(counts) if counts[k])
    if failed:
        print(f"落ちたテスト（{len(failed)}）:\n" + "\n".join(f"  {t}" for t in sorted(failed)))
        print(f"FAILED ({detail})")
        sys.exit(1)
    print(f"OK ({detail})" if detail else "OK")


if __name__ == "__main__":
    main()

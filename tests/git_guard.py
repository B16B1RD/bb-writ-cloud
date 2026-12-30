"""PATH の先頭の git が Claude Code の包みなら、包みの下で成り立たない確かめを飛ばす理由（REASON）を持つ。

クラウドのスレッドでは、Claude Code が ~/.claude/rm-guard/<id>/git にシェルスクリプトの包みを置く。包みは git status などの読み取りで、
リポジトリの設定が決める hooks・fsmonitor・filter（git-lfs などを除く）を走らせない。このため、仕込みが素の git では走ることの確かめ
（test_work.py の 4 件）と、work.py の片付けの git が filter を通すことの確かめ（test_parallel.py の 1 件）が、変更に関係なく落ちる。
テストは、包みの下でも成り立つ確かめを済ませてから、その直前で飛ばす。
包みは work.py の status・ls-files の仕込みも止めるので、その側の守りの後退は、包みの下では見つからない（CI が見つける）。
包みは道筋で見分ける。振る舞い（仕込みが走るか）で見分けると、git や work.py の別の不具合で走らないときまで黙って飛ばす。
"""
import shlex
import shutil
from pathlib import Path

REASON = ("git が Claude Code の包み（rm-guard）で、読み取りの git がリポジトリの設定の hooks・fsmonitor・filter（git-lfs などを除く）を走らせない"
          if "rm-guard" in Path(shutil.which("git") or "").parts else None)


def without_filter(place, name):
    """status でだけ clean フィルタ name を走らせない git を、新しいディレクトリ place に置く（クラウドの包みの代わり。包みの無い CI でも、
    包みの下で起きる不具合を確かめるため）。PATH の先頭に置く道筋を返す。"""
    real = shlex.quote(shutil.which("git"))  # PATH を変える前に引く（偽の git が自分を呼び続けない）
    place.mkdir()
    (place / "git").write_text(
        "#!/bin/sh\n"
        "skip=\n"
        'for x in "$@"; do\n'  # -C・-c の値を飛ばした、最初の語が副命令
        '  if [ -n "$skip" ]; then skip=; continue; fi\n'
        '  case "$x" in -C|-c) skip=1 ;; -*) ;; status) exec ' + real + f' -c filter.{name}.clean= -c filter.{name}.required=false "$@" ;; *) break ;; esac\n'
        "done\n"
        f'exec {real} "$@"\n')
    (place / "git").chmod(0o755)
    return str(place)

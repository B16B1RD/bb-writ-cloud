"""PATH の先頭の git が Claude Code の包みなら、素の git で仕込みが走ることまで確かめるテストを飛ばす理由（REASON）を持つ。

クラウドのスレッドでは、Claude Code が ~/.claude/rm-guard/<id>/git にシェルスクリプトの包みを置く。包みは git status などの読み取りで、
リポジトリの hooks・fsmonitor・filter を走らせないので、「仕込みが素の git では走る」という前提を確かめるテストが、変更に関係なく落ちる。
包みは道筋で見分ける。振る舞い（仕込みが走るか）で見分けると、git や work.py の別の不具合で走らないときまで黙って飛ばす。
"""
import shutil
from pathlib import Path

REASON = ("git が Claude Code の包み（rm-guard）で、読み取りの git がリポジトリの hooks・fsmonitor・filter を走らせない"
          if "rm-guard" in Path(shutil.which("git") or "").parts else None)

# bb-writ-cloud の開発の取り決め

bb-writ を、Claude の Projects のクラウドのスレッドで動く形にしたプラグイン。概要と入れ方は `README.md`。

- 日本語で話す。commit のメッセージも日本語で書く（Conventional Commits。type は英語のまま）。
- 公開する前提で書く。個人名・所属先・非公開のリポジトリ名・手元の絶対パス・メールアドレスを、ファイルにも commit にも書かない。

## 形

- 入口は `skills/bb-writ`（本体は `skills/conduct`）と `skills/unknowns`（本体は `skills/explore`）。手引きは `playbook-*`、原則は `principle-*`、委任は `delegate`、審査は `interrogate`。
- スキルは `skills/<名前>/SKILL.md` の本文だけで届ける。
- 補助スクリプトは標準ライブラリだけで書く。`scripts/launch.py` は子（`Agent` ツールが動かす）の始まりの用意と、報告の検査・記録、`scripts/work.py` は担当・記録・保存・関門、`scripts/push_guard.py` は関門を通さない操作を拒否する hook。
- 前提にしてよいのは、クラウドのスレッドにあるもの（`Agent` ツール・`python3`・`git`・`gh`）だけ。ほかの会社の CLI、OS の sandbox、手元の設定、VM の中で起こす `claude -p`、GraphQL を使う `gh` のコマンドを前提にしない（`tests/test_distribution.py` が語を見る）。
- VM は消える前提で作る。残すものは commit して push するか、PR の本文に書く。

## 変えるとき

- 同じ規則を 2 本のスキルに書かず、1 か所に書いてほかから指す。
- スキルの文を足すのは、実際のスレッドで困った例を再現したときだけにする。足す前に、削って直せないかを見る。
- bb-writ の判断の規則が変わったら、同じ変更をここにも入れるかを決める。クラウド向けに書き換えた `delegate`・`playbook-deliver`・`playbook-parallel` は、写さずに読み比べる。
- `scripts/work.py` の担当・`op run`・統合を変えたら、`tests/test_oprun_model.py` と `tests/test_task_model.py` のモデルを見直してから、記録したハッシュを進める。
- スキルの文の効果は、新しいセッションで流して確かめる。題材に答えを書かない。
- バージョンは `.claude-plugin/plugin.json`・`.claude-plugin/marketplace.json`・`CHANGELOG.md` を一緒に上げる。
- テスト：`python3 -B tests/run.py`（引数でテストの名前を絞る）

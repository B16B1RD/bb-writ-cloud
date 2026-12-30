# bb-writ-cloud の開発の取り決め

Claude の Projects のクラウドのスレッドで、標準の Claude に足りない確かめ方だけを足すプラグイン。概要と入れ方は `README.md`。

- 日本語で話す。commit のメッセージも日本語で書く（Conventional Commits。type は英語のまま）。
- 公開する前提で書く。個人名・所属先・非公開のリポジトリ名・手元の絶対パス・メールアドレスを、ファイルにも commit にも書かない。

## 形

- 足すのは、Claude が推測できないことか、標準の機能に無い確かめ方だけにする。進め方・審査・委任・PR の扱いは、標準の機能（`/code-review`、`Agent` ツール、Projects）とプロジェクトの指示に任せる。
- スキルは `skills/<名前>/SKILL.md` の本文で届ける。1 本だけで読めるように書き、ほかのスキルを先に読むことを前提にしない。補助スクリプトと hook は置かない。
- 判断の基準は、README の「プロジェクトの指示」の例に置く。必要なときに呼ぶスキルにすると、読まれないまま仕事が進む。
- 前提にしてよいのは、クラウドのスレッドにあるもの（`Agent` ツール・`git`・`gh api` など）だけ。

## 変えるとき

- スキルや指示の文を足すのは、実際のスレッドで困った例を再現したときだけにする。足す前に、削って直せないかを見る。
- 0.5.0 で消したもの（原則 18 本、手引き、関門のスクリプト）は、commit `e69fdae` に全部ある（例：`git show e69fdae:skills/principle-fail-loud/SKILL.md`）。消した原則が防いでいた失敗が出たら、スキルに戻さず、README の指示の例に 1 文で足す。
- スキルの文の効果は、新しいセッションで流して確かめる。題材に答えを書かない。
- バージョンは `.claude-plugin/plugin.json`・`.claude-plugin/marketplace.json`・`CHANGELOG.md` を一緒に上げる。上げた変更が main に入ると、利用者に届く。
- テスト：`python3 -B tests/test_distribution.py`

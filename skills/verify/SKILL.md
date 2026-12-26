---
name: verify
description: 変更を実物で確かめ、審査を通し、draft PR として届けるときに使う手引き。クラウドのセッションでの GitHub の操作（gh api の呼び方）と CI の待ち方もここにある。入口 `bb-writ-cloud:start` の手順 5 で呼ぶ。
---

# 手引き：確かめて届ける

## 確かめる

- **成功の条件を先に決める。** 何が観測できれば成功かを、依頼・既存の仕様・実際の使われ方から先に決める。後から弱めない。
- **影響する既存のテストを、CI と同じコマンドで流す。** 変更が小さくても流す。
- **利用者が使う経路で動かす。** CLI・API・画面・手順書を、利用者と同じ入口から動かす。「ビルドが通った」「テストが通った」だけを完成の根拠にしない。
- **新しいテストが落ちることを確かめる。** 振る舞いを壊した実装で落ちることと、落ちた理由がテスト名のとおりであることを見る。
- **差分の外の文を直す。** 変えた値・名前・条件を `git grep` で探し、食い違う文書・コメント・テスト名を同じ変更で直す。
- **モデルの挙動に頼る主張は、回数で書く。** スキルや指示ファイルの効果は、新しいセッションで 3 回以上流し、モデル名と「3 回中 2 回」の形で書く。

手元で確かめられる差は、手元で潰してから push する。調べるための commit や job を CI に流さない。

## 届ける

1. 単位ごとに commit し、手元で確かめたものから作業ブランチへ push する。main へは直接 push しない。
2. 最初の push の後に draft PR を作り、下の本文を書く。依頼から続く自分の PR が開いていれば、新しく作らずそこに続ける。
3. `bb-writ-cloud:review` を通す。指摘を決め、直しを 1 回の push にまとめる。
4. CI を最後まで待つ。
5. PR の本文を今の HEAD に合わせて直し、返答する。Ready 化とマージは、依頼に書いてあるときだけ行う。

PR の本文は作業の記録を兼ねる。リポジトリに PR のテンプレートがあれば従い、足りない欄だけを足す。

```markdown
## 目的
なぜ変えるか。完了の条件。範囲の外。

## 変更
利用者に何が変わるか。決めたことと理由。

## 確認
対象の commit、実行したコマンド、出力。確かめられなかったことと理由。

## 審査
危険度と理由。指摘ごとの扱いと、2 つの問いの答え。

## 残り
次の一手。守らないこと。戻し方。
```

トークンと認証情報を、本文・commit・出力に書かない。

## GitHub の操作

クラウドのセッションでは、GraphQL を使う `gh pr` と `gh issue` が 403 になる。セッションに GitHub のツールがあればそれを使い、無ければ REST を `gh api` で呼ぶ。`<repo>` は `<owner>/<name>` である。

| 操作 | コマンド |
|---|---|
| Issue を読む | `gh api repos/<repo>/issues/<番号>` と `gh api --paginate repos/<repo>/issues/<番号>/comments` |
| PR を読む | `gh api repos/<repo>/pulls/<番号>`・`.../pulls/<番号>/reviews`・`.../pulls/<番号>/comments`・`.../issues/<番号>/comments` |
| 自分のブランチの PR を探す | `gh api "repos/<repo>/pulls?state=open&head=<owner>:<ブランチ>"` |
| draft PR を作る | `gh api repos/<repo>/pulls -f title=<題> -f head=<ブランチ> -f base=<届ける先> -F body=@<本文のファイル> -F draft=true` |
| PR の本文を直す | `gh api -X PATCH repos/<repo>/pulls/<番号> -F body=@<本文のファイル>` |
| CI の一覧を見る | `gh api "repos/<repo>/commits/<commit>/check-runs" --jq '.check_runs[] \| [.name,.status,.conclusion] \| @tsv'` |

403 か 404 が返ったら、別のアカウントやトークンへ切り替えず、メッセージを利用者に返す。権限が無くて push できないときは、差分の要約と `git log` を返答に書き、届いていないと明記する。

## CI の待ち方

HEAD の check-runs を、どれも `completed` になるまで見る。1 回の前景のコマンドで待つのは 9 分までにし（Bash の `timeout` は 600000）、終わらなければもう一度呼ぶ。`cancelled` と `timed_out` も失敗に数える。

落ちたら、ログ（`gh api repos/<repo>/actions/jobs/<job の id>/logs`）から原因を絞り、手元で再現して直してから、次の push を 1 回行う。push の後しばらく待っても check-runs が 0 件なら、workflow の起動条件を読み、CI が動かない変更なら「CI なし」と書く。

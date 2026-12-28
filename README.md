# bb-writ-cloud

[bb-writ](https://github.com/B16B1RD/bb-writ) を、Claude Desktop の Code モードの [Projects](https://code.claude.com/docs/en/claude-projects) で使えるようにしたプラグインです。「直して」「作って」「調べて」という普通の依頼を受け、クラウドのスレッドの中で実装・審査・確認まで進めて、証拠を付けた draft PR か根拠付きの答えを返します。

bb-writ の 39 本のスキルを、18 本の原則を含めて全部使えます。専用のログインの準備は要りません。

## できること

- **依頼を最後まで進める**：入口 `bb-writ` が手引きと原則を選び、実装を書く子に任せ、結果を実物で確かめます。
- **分からないことを先に見つける**：`unknowns` が、作り始める前に見落としと決めるべきことを洗い出します。
- **届ける前に審査する**：作業の経緯を知らない審査役と監査役が、変更の危険度に応じて確かめます。監査役が認めた commit でなければ、push と PR の関門を通りません。監査役が「文だけ直せばよい」と判定したときは、その後に人が読む文書だけを直して届けられます。
- **途中の作業を残す**：単位ごとに作業ブランチへ push し、作業の記録を「[作業中]」の draft PR に写します。VM が消えても、別のスレッドがその PR から続けられます。

Ready 化・マージ・リリース・コメントの投稿・Issue の起票は、依頼に書いたときだけ行います。

## インストール

開発したいリポジトリには、claude.ai に接続した GitHub アカウントの push 権限と [Claude GitHub App](https://github.com/apps/claude) が必要です。

1. [claude.ai のプラグイン画面](https://claude.ai/customize/plugins)で **追加** から、マーケットプレイスの追加を選びます。
2. **URL** に `B16B1RD/bb-writ-cloud` と入力し、**自動的に同期** をオンにして **同期** を押します。
3. 一覧に出た `bb-writ-cloud` を開いて追加します。
4. 開発したいリポジトリを追加したプロジェクトで、新しいスレッドを始めます。プロジェクトの作り方は[公式の手順](https://code.claude.com/docs/en/claude-projects#create-a-project)にあります。

### 更新

**自動的に同期** をオンにしておくと、新しいバージョンが自動で入ります。zip の作成や、プラグインの入れ直しは要りません。更新した後は、新しいスレッドから使います。

### 手元の Claude Code で使わない場合

claude.ai で有効にしたプラグインは、同じアカウントで使う手元の Claude Code にも入ります。手元で使わない場合は、手元の端末で次のコマンドを実行します。

```bash
claude plugin disable bb-writ-cloud@synced
```

## 使い方

プロジェクトの指示に次の 1 文を書いておくと、普通の依頼が入口から始まります。

> 技術的な仕事は、まず `bb-writ-cloud:bb-writ` スキルを使って始める。

あとはプロジェクトの会話に、普段の言葉で依頼を書きます。

> Issue #12 を直して

作る前に考えを整理したいときは、`unknowns` を名指しします。

> `bb-writ-cloud:unknowns` 検索機能を作り直したい。何を決めておくべき？

## bb-writ との違い

| 項目 | bb-writ | bb-writ-cloud |
|---|---|---|
| 子のログイン | 専用のログインを用意する | 要らない。スレッドのサブエージェントとして動かす |
| 審査役のモデル | 別の会社の CLI も使える | Claude だけ。危険度の高い変更の再審査は、別の Claude のモデルにする |
| 読み取り専用の子 | OS の sandbox の中で動かす | 作業ツリーの使い捨ての写しの中で動かす |
| 途中の作業 | 手元の PC に残る | 作業ブランチと「[作業中]」の draft PR に残す |
| GitHub の操作 | `gh pr` など | `gh api`（クラウドの接続は GraphQL を通さない） |

## 制限

- 読み取り専用の子が写しの外へ書くことは、OS では止まりません。対象の作業ツリーが変わったときは、その子の結果を関門に数えません。
- 関門を通さない `git push` や PR の作成は、普段の書き方のものを hook で拒否します。スクリプトの中に書いた push などは止まりません。main は GitHub のブランチ保護で守ってください。
- 公開リポジトリでは、「[作業中]」の PR に写す作業の記録も公開されます。
- スレッドが作った PR では、Projects の [auto-fix](https://code.claude.com/docs/en/claude-code-on-the-web#auto-fix-pull-requests) が既定で有効です。CI の失敗やレビューに、依頼を待たずに対応することがあります。

## 開発

取り決めは [AGENTS.md](AGENTS.md) にあります。テストは次のコマンドで流します。

```bash
python3 -B tests/run.py
```

## ライセンス

[MIT](LICENSE) です。もとにしたものは [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) に書いています。

# bb-writ-cloud

Claude の [Projects](https://code.claude.com/docs/en/claude-projects) のクラウドのスレッドで使う、開発用のスキル集です。「直して」「作って」「調べて」という普通の依頼を受け、実物で確かめた証拠を付けた draft PR か、根拠付きの答えを返します。

[bb-writ](https://github.com/B16B1RD/bb-writ) の判断の規則を引き継いでいます。手元の専用ログインや補助スクリプトは使いません。

> [!NOTE]
> 0.1.0 は最初の試作です。Projects のスレッドではまだ動かしていません。

## できること

- **範囲を決めて直す**：依頼の範囲の中だけを直し、範囲の外の欠陥は Issue の候補として返します。
- **別の文脈で審査する**：変更の危険度に応じて、作業の経緯を知らない子に 0〜2 人で審査させます。
- **PR に記録を残す**：VM が消えても続けられるように、目的・確認・審査の結果を draft PR の本文に書きます。
- **GitHub を REST で操作する**：クラウドで 403 になる `gh pr`・`gh issue` の代わりに `gh api` を使います。

Ready 化・マージ・リリース・コメントの投稿・Issue の起票は、依頼に書いたときだけ行います。

## インストール

対象のリポジトリには、接続した GitHub アカウントの push 権限と [Claude GitHub App](https://github.com/apps/claude) が必要です。

1. このリポジトリで zip を作ります。

   ```bash
   git archive --format=zip -o /tmp/bb-writ-cloud.zip HEAD
   ```

2. [claude.ai のプラグイン画面](https://claude.ai/customize/plugins)で **Add > Upload plugin** を選びます。
3. 手順 1 の zip を選び、**Upload** を押します。
4. プロジェクトで新しいスレッドを始めます。

claude.ai で有効にしたプラグインは、同じアカウントで使う手元の Claude Code にも入ります。手元で使わない場合は、手元の端末で次のコマンドを実行します。

```bash
claude plugin disable bb-writ-cloud@synced
```

## 使い方

プロジェクトの会話に、普段の言葉で依頼を書きます。

> Issue #12 を直して

入口のスキルが自動で選ばれなければ、依頼に「`bb-writ-cloud:start` を使って」と添えます。

## 守らないこと

- 審査役の書き込みを OS の sandbox では止めません。審査の前後で、commit と作業ツリーが同じかを確かめます。
- main への push を機械では止めません。GitHub のブランチ保護を設定してください。
- Claude 以外のモデルによる審査はありません。

## 開発

取り決めは [AGENTS.md](AGENTS.md) にあります。テストは次のコマンドで流します。

```bash
python3 -B -m unittest discover -s tests
```

## ライセンス

[MIT](LICENSE) です。もとにしたソフトウェアは [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) に書いています。

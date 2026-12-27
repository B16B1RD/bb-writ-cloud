# 変更履歴

## 0.2.2 - 2026-12-27

- `work.py ci` が、GitHub Actions の実行が 1 つも無い commit で上限（既定 540 秒）まで待っていたのを、1 分で返すようにした。

## 0.2.1 - 2026-12-27

- claude.ai の画面からの登録が、スキルの説明の書き方のせいで拒否されるのを直した。

## 0.2.0 - 2026-12-27

- bb-writ の 39 本のスキル（原則 18 本と `unknowns` を含む）を、クラウドのスレッドで動く形で全部入れた。
- 子の起動（`scripts/launch.py`）、担当・記録・関門（`scripts/work.py`）、関門を通さない push などを拒否する hook を入れた。子はスレッドの認証で動く。
- 途中の作業を push し、作業の記録を「[作業中]」の draft PR に残す `work.py save` と、そこから戻す `work.py restore` を足した。
- GitHub Actions の終わりを待つ `work.py ci` を足した。

# 文書の行とファイルのパスの照合を短縮し、ワークツリーの初回の読み込みの CPU 時間を減らす

## 概要

エージェントが新規のワークツリーを初めて参照する際に、文書の検索・書き込みを待つ時間を短縮する。

## 背景

[Issue #429](https://github.com/shuhei1101/project-index/issues/429) の不具合。
ワークツリーの初回の読み込みは、全てのファイルと全ての文書の行の組でパスを照合する。
ai-monitor では約 87 万回の照合になり、照合の間は GIL により、ほかの検索・書き込みも遅くなる。

[PR #422](https://github.com/shuhei1101/project-index/pull/422) の PoC で、この照合が読み込みの時間の大半を占めることを確認した。
照合の修正のみを先に入れることは、利用者が [PR #422 の確認事項](https://github.com/shuhei1101/project-index/pull/422#discussion_r5017463936) で決定した。

関連する Issue:

| Issue | 関係 |
| --- | --- |
| [#413](https://github.com/shuhei1101/project-index/issues/413)（[PR #422](https://github.com/shuhei1101/project-index/pull/422)） | 切り出し元。この修正を取り込んだ後に、解析の結果の保存を実装する |
| [#427](https://github.com/shuhei1101/project-index/issues/427) | 同じ `worktree_walks.py` を変更する。この修正の完了後に着手する |
| [#414](https://github.com/shuhei1101/project-index/issues/414)（[PR #417](https://github.com/shuhei1101/project-index/pull/417)） | 書き込みの後の通知の判定から、同じ照合を無くした |

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理と変更箇所の由来 |
| [索引のサーバー](./索引のサーバー.mark.md) | パスの照合の計画書 |

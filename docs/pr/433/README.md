# 配信元が変わった場合に、変わっていない配信元のキャッシュを残す

## 概要

エージェントが、ほかの配信元の追加・変更・削除や更新の影響を受けずに、読み込み済みのワークツリーの文書を検索・書き込みできるようにする。

## 背景

[Issue #427](https://github.com/shuhei1101/project-index/issues/427) の不具合。
配信元が 1 つ変わるたびに、変わっていない配信元の読み込み済みの内容も破棄され、大きな配信元のワークツリーが初めから読み込み直しになる。
読み込みの間は `write_docs`・`search_docs` が `WorktreeLoadingError` か時間切れになり、[ai-monitor#4053](https://github.com/shuhei1101/ai-monitor/issues/4053) では設計書の書き込みが 1 ターン進まなかった。

関連する Issue:

| Issue | 関係 |
| --- | --- |
| [#413](https://github.com/shuhei1101/project-index/issues/413)（[PR #422](https://github.com/shuhei1101/project-index/pull/422)） | 解析の結果を保存して、読み込みそのものを短縮する。この修正を先に入れることは、利用者が [PR #422 の確認事項](https://github.com/shuhei1101/project-index/pull/422#discussion_r5017463936) で決定した |
| [#429](https://github.com/shuhei1101/project-index/issues/429)（[PR #431](https://github.com/shuhei1101/project-index/pull/431)） | ワークツリーの初回の読み込みの照合を短縮した（完了） |
| [#37](https://github.com/shuhei1101/project-index/issues/37)（[PR #61](https://github.com/shuhei1101/project-index/pull/61)） | 除外した配信元のキャッシュが残る不具合（完了）。破棄の範囲を狭める際に再発させない |
| [#399](https://github.com/shuhei1101/project-index/issues/399)（[PR #405](https://github.com/shuhei1101/project-index/pull/405)） | キャッシュの上限と、単位ごとの破棄を追加した（完了） |

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理と変更箇所の由来 |
| [索引のサーバー](./索引のサーバー.mark.md) | キャッシュの破棄の計画書 |

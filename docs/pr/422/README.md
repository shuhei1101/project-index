# 文書の検索・書き込みがワークツリーの読み込みを待たずに応答し、ワークツリーが増えても速さとメモリを保つようにする

## 概要

エージェントが、新規のワークツリーと常駐サーバーの再起動の後でも、読み込みの完了を待たずに文書を検索・書き込みできるようにする。
文書とワークツリーの数が増えても、検索の時間とメモリの使用量を保つ。

## 背景

[Issue #413](https://github.com/shuhei1101/project-index/issues/413) の要望。
AI Monitor のエージェントは、設計書・規約の参照と書き込みの全てを文書の MCP で行い、その待ちと失敗が開発全体の所要時間を延ばしている。
2026-12-22 の約 13 時間の集計では、`search_docs` の待ち時間の 90 パーセンタイルが 21.2 秒で、`WorktreeLoadingError` が 233 件、時間切れが 51 件発生した。

解析の結果をワークツリーごとに、メモリにのみ保持するため、内容が同じ文書もワークツリーの数だけ解析し、再起動のたびに全て再解析する。

関連する Issue:

| Issue | 関係 |
| --- | --- |
| [#399](https://github.com/shuhei1101/project-index/issues/399)（[PR #405](https://github.com/shuhei1101/project-index/pull/405)） | 同じキャッシュにメモリの上限を追加した。依存として先に完了している |
| [#414](https://github.com/shuhei1101/project-index/issues/414)（[PR #417](https://github.com/shuhei1101/project-index/pull/417)） | 書き込みの後の通知の判定を子プロセスで動かした。別のプロセスの起動・停止・再起動の方法の参考にする |
| [#418](https://github.com/shuhei1101/project-index/issues/418)（[PR #419](https://github.com/shuhei1101/project-index/pull/419)） | `loader.py` の `documents_from_text` に引数を追加し、書き込みの処理を変更した。develop の取り込みで反映済み |

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理と変更箇所の由来 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書 |

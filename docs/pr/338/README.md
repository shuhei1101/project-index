# フックのポートの規則・MCP のツールの表・write_docs の op のモデル・Any とモジュールの行数の検査・設計書との一致・スキーマのエラーの配信の範囲

## 概要

スキーマのエラーがある配信元でも、エラーの無い文書は検索・参照できるようにする。
あわせて、フックの接続先のポート・MCP のツールの登録・`write_docs` の操作の処理を 1 か所の定義から決め、明示した `Any`・400 行以上のモジュール・設計書と実装のずれが増えたら検査で止める。

## 背景

束の親 [Issue #337](https://github.com/shuhei1101/project-index/issues/337) の要望で、子 Issue [#332](https://github.com/shuhei1101/project-index/issues/332)・[#326](https://github.com/shuhei1101/project-index/issues/326)・[#327](https://github.com/shuhei1101/project-index/issues/327)・[#328](https://github.com/shuhei1101/project-index/issues/328)・[#331](https://github.com/shuhei1101/project-index/issues/331)・[#333](https://github.com/shuhei1101/project-index/issues/333)・[#334](https://github.com/shuhei1101/project-index/issues/334) をまとめて行う。
#334 以外は [#322](https://github.com/shuhei1101/project-index/issues/322) の点検（作業 PR [#323](https://github.com/shuhei1101/project-index/pull/323)）で見つかった。

| Issue | なぜ必要か |
| --- | --- |
| #334 | 配信元の設定の `documents[]` の 1 つの行がスキーマのエラーになるだけで配信元を丸ごと配信しないため、ほかの文書も検索できない |
| #332 | フックが端末の設定の `port` を読み込まない。`port` だけを設定した端末では、SessionStart のフックがサーバーを起動し直そうとし、PostToolUse のフックの通知が届かない |
| #326・#327 | ツール・`op` を追加するたびに、離れた複数の場所を手で合わせる必要がある。文書にはツールの数が記載されていて、追加のたびに数だけを修正する差分が出る |
| #328・#333・#331 | 明示した `Any`・400 行以上のモジュール・設計書に無い関数や引数を、検査で止める仕組みが無い |

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書 |
| [プラグイン](./プラグイン.mark.md) | プラグインの計画書 |

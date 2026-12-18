# search_docs の既定の出力の related を参照先 ID の一覧と件数に縮め、詳細の取得方法を案内する

## 概要

`search_docs` を呼ぶエージェントが、`related` の多い文書が該当しても `max_chars` で打ち切られずに該当文書を多く受け取り、関連の有無と参照先は既定の出力で、関連の詳細は出力とツールの説明が案内する取得方法で参照できるようにする。

## 背景

[Issue #394](https://github.com/shuhei1101/project-index/issues/394) の要望。
`search_docs` の `view: full`（`snippets` を含む）は共通のメタデータ `related` の全要素（`to`・`type`・`when`・`item`）を返却するため、`related` の多い文書（例: aituber の `MOD-164-24` は約 45 件）が該当すると出力の大半を `related` が占め、`max_chars` 20000 に早く達して後ろの文書が打ち切られる（2026-12-18 の再現では該当 20 件のうち 14 件で打ち切り）。
`exclude_fields: ["related"]` で外せるが、呼ぶ側の AI は毎回付けない。関連をたどる用途には `trace_related` がある。
`view: summary` は今は `related` を返却しない。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書 |

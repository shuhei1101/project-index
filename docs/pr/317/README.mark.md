# 設計書に残っている status: planned のうち実装済みの項目から status を削除する

## 概要

設計書を参照した呼び出し側が、実装済みの項目を「まだ使用できない項目」と判断しないように、実装済みの項目から `status: planned` を削除する。

## 背景

[Issue #316](https://github.com/shuhei1101/project-index/issues/316) の要望。
`status: planned` は未実装を表す（knowledge `schemas/design/common.schema.yaml` の `$defs.status`）が、実装した後に削除し忘れた項目が develop に残っている。
作業 PR [#315](https://github.com/shuhei1101/project-index/pull/315) のレビューで配信元の設定の直コミット（[#275](https://github.com/shuhei1101/project-index/pull/275)）の行に同じ欠けが見つかり、#315 でその行だけを削除した。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理と確認する項目の一覧 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの設計書の計画書 |

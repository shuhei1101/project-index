# リビジョン書き出しと裏の削除が重なっても、書き出しが失敗しないようにする

## 概要

リビジョン書き出しと裏の削除が重なっても、書き出しが失敗せず、不完全な書き出しも返却しないようにする。

## 背景

[Issue #482](https://github.com/shuhei1101/project-index/issues/482) の要望。
2026-12-30 に [PR #479](https://github.com/shuhei1101/project-index/pull/479) の作業で単体テストを 3 つに分けて並行実行した際に、`SnapshotStore.checkout` が `FileNotFoundError` で 1 回失敗した。
書き出しの排他は commit ごと、削除の排他は削除同士のみで、2 つの処理は互いに待たない。
裏の削除は [PR #389](https://github.com/shuhei1101/project-index/pull/389) で追加したもので、稼働中のサーバーでも発生しうる。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理と変更箇所の由来 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書（書き出しと削除の排他・変換結果キャッシュの読み込み） |

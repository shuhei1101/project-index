# 明示した Any の残りの全ての箇所を具体的な型へ置き換え、basedpyright のベースラインを 0 件にする

## 概要

明示した `Any` の残りの全ての箇所を具体的な型へ置き換え、basedpyright のベースライン（`.basedpyright/baseline.json`）を 0 件にする。

## 背景

[Issue #341](https://github.com/shuhei1101/project-index/issues/341) の要望。
[#328](https://github.com/shuhei1101/project-index/issues/328)（作業 PR [#338](https://github.com/shuhei1101/project-index/pull/338)）で、`reportExplicitAny` の検査・ベースライン・置き換える順番（[MOD-108](https://docs.shuhdev.com/project-index/docs/module/MOD-108.yaml?rev=develop) の `名前の付いた型`）と順番の先頭の置き換えまでを済ませた。
develop（[159f526d](https://github.com/shuhei1101/project-index/commit/159f526d)）のベースラインには、まだ 1883 件（`reportExplicitAny` 1882 件・`reportMissingModuleSource` 1 件）が残っている。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書 |
| [プラグイン](./プラグイン.mark.md) | プラグインの計画書 |

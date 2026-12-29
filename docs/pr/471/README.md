# 単体テスト 5 ファイルの import の並びの lint 違反を解消し、モジュールの有無で判定が変わらないようにする

## 概要

develop の `uv run ruff check .` の違反を 0 件にし、import するモジュールの有無によらず、import の並びが同じ判定になるようにする。

## 背景

[Issue #469](https://github.com/shuhei1101/project-index/issues/469) の要望。
[PR #468](https://github.com/shuhei1101/project-index/pull/468) で入った import の並びの違反が 5 件あり、テスト実行方法 TP-1 の lint が失敗する。
同じ規則の違反は [#465](https://github.com/shuhei1101/project-index/issues/465)・[#454](https://github.com/shuhei1101/project-index/issues/454)・[#224](https://github.com/shuhei1101/project-index/issues/224)・[#166](https://github.com/shuhei1101/project-index/issues/166) でも起きており、違反のファイルのみを修正してきた。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書 |

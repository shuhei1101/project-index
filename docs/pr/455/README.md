# test_json_columns.py の import の並びの lint 違反（ruff I001）を解消する

## 概要

develop で `uv run ruff check .` を実行したときの違反を 0 件にする。

## 背景

[Issue #454](https://github.com/shuhei1101/project-index/issues/454) の要望。
[PR #451](https://github.com/shuhei1101/project-index/pull/451) が追加した [tests/unit/project_index/features/sources/test_json_columns.py](https://github.com/shuhei1101/project-index/blob/develop/tests/unit/project_index/features/sources/test_json_columns.py) に I001 の違反が 1 件あり、テスト実行方法 TP-1 の lint が失敗する。
作業 PR [#453](https://github.com/shuhei1101/project-index/pull/453) の lint で見つかり、#453 では対象外にした。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書 |

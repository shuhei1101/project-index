# test_update.py の import の並びの lint 違反（ruff I001）を解消する

## 概要

develop で `uv run ruff check .` を実行したときの違反を 0 件にする。

## 背景

[Issue #465](https://github.com/shuhei1101/project-index/issues/465) の要望。
[PR #461](https://github.com/shuhei1101/project-index/pull/461) が追加した import により、[tests/unit/project_index/features/lifecycle/test_update.py](https://github.com/shuhei1101/project-index/blob/develop/tests/unit/project_index/features/lifecycle/test_update.py) に I001 の違反が 1 件あり、テスト実行方法 TP-1 の lint が失敗する。
作業 PR [#464](https://github.com/shuhei1101/project-index/pull/464) の lint で見つかり、#464 では対象外にした。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書 |

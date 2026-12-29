# Python のファイルから `from __future__ import annotations` を削除し、再発を検査で防ぐ

## 概要

`src`・`tests`・`scripts`・`plugins` の Python ファイルから `from __future__ import annotations` を削除し、knowledge の規約『pyproject.toml 標準テンプレート』の「最低ラインは 3.14」に合わせる。

## 背景

[Issue #472](https://github.com/shuhei1101/project-index/issues/472) の要望。
[PR #471](https://github.com/shuhei1101/project-index/pull/471) の作業中に、517 ファイルが規約で使用しないと定めた import を記載していることを見つけた。
プラグインのフックと `scripts/restart_check.py` の `verify` は端末の `python3` で動き、3.14 より古いバージョンで起動される場合がある。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理と変更箇所の由来 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書（`src`・`tests`・`scripts`） |
| [プラグイン](./プラグイン.mark.md) | プラグインの計画書（フック） |

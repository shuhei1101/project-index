# 400 行以上の残りのモジュールを分割し、モジュールの行数の基準を空にする

## 概要

`src/project_index/` の 400 行以上の残りの 14 モジュールを役割ごとのファイルへ分割し、モジュールの行数の基準を空にする。

## 背景

[Issue #342](https://github.com/shuhei1101/project-index/issues/342) の要望。
[PR #338](https://github.com/shuhei1101/project-index/pull/338)（[#333](https://github.com/shuhei1101/project-index/issues/333)）で、モジュールの行数の検査・基準・分ける順番と、順番の先頭のモジュールの分割までを済ませた。
基準 [tests/unit/project_index/module_lines_baseline.json](https://github.com/shuhei1101/project-index/blob/5b3820320e53f1a3f680b3550e414b10f3a62504/tests/unit/project_index/module_lines_baseline.json) には 14 モジュールが残り、最大は `features/documents/store.py` の 1231 行。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書 |

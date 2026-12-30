# project-index.yaml から、該当する文書が無い種類 module の記載を削除する

## 概要

`project-index.yaml` から、該当する文書が 0 件の種類 `module` の記載を削除する。

## 背景

[Issue #492](https://github.com/shuhei1101/project-index/issues/492) の要望。
[PR #479](https://github.com/shuhei1101/project-index/pull/479) でモジュール構成の設計書を全て削除したが、AI Monitor が設計書のスキーマのバージョンの判別に使用していたため、`id: module` の行を残した。
[ai-monitor#4294](https://github.com/shuhei1101/ai-monitor/pull/4294) が、判別に使用する行を `id: scenario` に変更したため、この行は不要になった。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理・着手の前提・変更箇所の由来 |
| [索引のサーバー](./索引のサーバー.mark.md) | 配信元の設定の変更と反映作業の計画書 |

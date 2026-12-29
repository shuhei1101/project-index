# 配信元の設定で PR ドキュメント（docs/pr/**）を配信する

## 概要

作業 PR の本文の PR ドキュメント・進捗のリンクから、このリポジトリの PR ドキュメント（`docs/pr/**`）を dev-docs の画面で開けるようにする。

## 背景

[Issue #310](https://github.com/shuhei1101/project-index/issues/310) の要望。
このリポジトリの配信元の設定（`project-index.yaml`）は、`root` の行の `exclude` で `docs/pr/**` を除外しており、PR ドキュメントを配信していない。そのため作業 PR の本文のリンクが GitHub のファイルになる。
[shuhei1101/ai-monitor#3880](https://github.com/shuhei1101/ai-monitor/pull/3880) のスコープ外から切り出した。setup の案内と配信元の雛形は [#311](https://github.com/shuhei1101/project-index/issues/311)（[#312](https://github.com/shuhei1101/project-index/pull/312) でマージ済み）で扱った。
手本は [shuhei1101/ai-monitor の project-index.yaml](https://github.com/shuhei1101/ai-monitor/blob/develop/project-index.yaml) の `files_pr`・`pr_tasks` の行。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理 |
| [索引のサーバー](./索引のサーバー.mark.md) | 配信元の設定の計画書 |

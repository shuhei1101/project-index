# setup の案内と配信元の雛形に PR ドキュメント（docs/pr/**）を配信する行を入れる

## 概要

`/project-index:setup` で配信元を作る・見直す利用者が、PR ドキュメント（`docs/pr/**`）を配信する行を手で追加せずに済むようにする。

## 背景

[Issue #311](https://github.com/shuhei1101/project-index/issues/311) の要望。
AI Monitor の監視対象の配信元の設定は `docs/pr/**` を配信から除外しているか行を持たないため、作業 PR の本文の PR ドキュメント・進捗のリンクが dev-docs の画面ではなく GitHub のファイルになる。
各リポジトリの配信元の設定への行の追加はリポジトリごとの Issue（このリポジトリは [#310](https://github.com/shuhei1101/project-index/issues/310)）で扱い、この PR は新規作成・見直しする配信元が同じにならないよう雛形と案内を修正する。
手本は [shuhei1101/ai-monitor の project-index.yaml](https://github.com/shuhei1101/ai-monitor/blob/develop/project-index.yaml) の `files_pr`・`pr_tasks` の行。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理 |
| [プラグイン](./プラグイン.mark.md) | プラグイン（スキル setup と雛形）の計画書 |

# import-linter の契約と ruff の FAST・TID251 の banned-api を入れ、依存の向きの違反を修正する

## 概要

索引のサーバー（`src/project_index`）の依存の向きを import-linter の契約で検査し、ruff の `FAST` と `TID251` の `banned-api` を knowledge の標準に合わせて、契約に反する import を修正する。

## 背景

[Issue #329](https://github.com/shuhei1101/project-index/issues/329) の要望。
[#322](https://github.com/shuhei1101/project-index/issues/322) の点検（作業 PR [#323](https://github.com/shuhei1101/project-index/pull/323)）で、knowledge の規約『pyproject.toml 標準テンプレート』（`python-packaging-pyproject`）・『スタイル』（`python-core-style`）・『依存方向のルール』（`python-architecture-dependency-management`）が定める依存の向きの検査が無く、`integrations` → `features`・`features` → `server`・`features` → `main` の import と、features どうしの相互の import があると分かった。
`os.environ` の直接の参照を 1 か所へまとめることと `TID251` の `os.environ` の禁止は、[#330](https://github.com/shuhei1101/project-index/issues/330)（作業 PR [#347](https://github.com/shuhei1101/project-index/pull/347)）で済んでいる。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理と変更箇所の由来 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書 |

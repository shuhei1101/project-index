# 文書の取得で YAML の文書のファイルの本文を返却し、ReadOnlyKindError の problem+json に errors を宣言する

## 概要

dev-docs が、文書の取得から YAML の文書のファイルの本文を記載したとおりの文字列で受け取り、書き込みの API の 403（`ReadOnlyKindError`）の本文を OpenAPI から生成したモデルで受けられるようにする。

## 背景

束の親 [Issue #369](https://github.com/shuhei1101/project-index/issues/369) の要望で、次の 2 件を 1 つの作業 PR で行う。どちらも `schemas/openapi.json` の宣言と実際の応答の食い違いを修正する。

| Issue | 背景 |
| --- | --- |
| [#366](https://github.com/shuhei1101/project-index/issues/366) | [PR #363](https://github.com/shuhei1101/project-index/pull/363) で `replace` が YAML の本文の文字列（`content`）を受けるようになったが、文書の取得（`GET /sources/{source}/docs/{path}`）がファイルの本文を返却しない。dev-docs の画面（[shuhei1101/dev-docs#421](https://github.com/shuhei1101/dev-docs/pull/421)）は `value` を書き出し直した文字列を編集の元にしているため、利用者が変えていない箇所のコメント・引用符・キーの順も置き換わる |
| [#368](https://github.com/shuhei1101/project-index/issues/368) | `ReadOnlyKindError` は `violations` を property で持つため `problem_model` が `errors` を宣言せず、`ReadOnlyKindErrorProblem`（`additionalProperties: false`）と 403 の本文（`errors[]` を持つ）が食い違う。dev-docs の作業 PR [shuhei1101/dev-docs#422](https://github.com/shuhei1101/dev-docs/pull/422) は OpenAPI から生成したモデル（`extra: forbid`）でこの本文を受ける |

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書 |

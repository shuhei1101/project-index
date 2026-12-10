# schemas/openapi.json の既定値を持つ配列・辞書と、端末の設定の direct_commit のキーを実際の応答に合わせる

## 概要

`schemas/openapi.json` から生成したモデルで、dev-docs が読み取り API・端末の設定の API の応答を `None` の扱いと知らないキーの誤りなしに検証できるようにする。

## 背景

[Issue #349](https://github.com/shuhei1101/project-index/issues/349) の要望。
[PR #343](https://github.com/shuhei1101/project-index/pull/343) で配置した `schemas/openapi.json` から datamodel-code-generator で pydantic のモデルを生成すると、`default_factory` で既定値を持つ配列・辞書が `list[...] | None = None` になる。
`SourceDirectCommit` は snake_case のプロパティと `additionalProperties: false` を持つため、`GET /settings/sources` が返却する camelCase の `writeApiKinds`・`writeApiConfig` を知らないキーとして誤りにする。
利用する側の作業 PR [shuhei1101/dev-docs#408](https://github.com/shuhei1101/dev-docs/pull/408) がこの修正を待っている。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理と変更箇所の由来 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書 |

# スキーマの $ref と同じ階層のキーを上書きせず、参照先と両方を満たすように検査する

## 概要

`$ref` と同じ階層にキー（`properties` など）を持つスキーマの種類でも、利用者とエージェントが、正しい文書を違反なしで検索・書き込みできるようにする。

## 背景

[Issue #398](https://github.com/shuhei1101/project-index/issues/398) の不具合。
aituber の映像エフェクトのスキーマは、最上位に `$ref` と `properties: {type: {const: visual_effect}}` を並べて持つ。
project-index は参照先の `properties` をこの 1 件に置き換えるため、`type` 以外の全てのキーが `additionalProperties` の違反になり、`register_asset` での登録が拒否される。
検索の結果にも同じ違反が付く（[aituber#576](https://github.com/shuhei1101/aituber/issues/576)）。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理と変更箇所の由来 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書 |

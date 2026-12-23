# モジュール構成の構成図と、インターフェース定義・シナリオのシーケンス図を mdmark の map の形式にし、画面で図として表示する

## 概要

開発者が、開発ドキュメントの画面で、モジュール構成の構成図と、インターフェース定義・シナリオのシーケンス図を図として参照できるようにする。

## 背景

[Issue #441](https://github.com/shuhei1101/project-index/issues/441) の要望。
[PR #440](https://github.com/shuhei1101/project-index/pull/440) の画面の確認中に、モジュール構成の構成図が 1 段落の文字として表示される不具合が見つかった。

| Issue / PR | 関係 |
| --- | --- |
| [PR #23](https://github.com/shuhei1101/project-index/pull/23)（起点 [#18](https://github.com/shuhei1101/project-index/issues/18)） | 図を map のマーカーで囲んだ際に、当時の map が描かないクラス図を対象外にした（完了） |
| [PR #70](https://github.com/shuhei1101/project-index/pull/70)（起点の子 [#31](https://github.com/shuhei1101/project-index/issues/31)） | クラス図の `click` の参照先を `id:` に変更した（完了） |
| [observability#85](https://github.com/shuhei1101/observability/issues/85) | 同じ種類の不具合を、`classDiagram` のまま囲んで解消した（完了） |

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理と変更箇所の由来 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書 |

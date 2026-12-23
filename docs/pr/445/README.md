# mdmark v0.17.0 の配布物へ追従する

## 概要

project-index が使用する mdmark を、v0.16.0 から v0.17.0 へ更新する。

## 背景

[Issue #444](https://github.com/shuhei1101/project-index/issues/444) の要望。
mdmark v0.17.0 が公開され、配布元から追従の依頼が届いた。
1 つ前の v0.16.0 への追従は [PR #425](https://github.com/shuhei1101/project-index/pull/425) で対応し、端末の設定 `mdmark_ref` の既定値をタグに固定した。
このため、バージョンごとに既定値と記載箇所の更新が必要になる。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理と変更箇所の由来 |
| [索引のサーバー](./索引のサーバー.mark.md) | 端末の設定・mdmark の設定の計画書 |
| [プラグイン](./プラグイン.mark.md) | スキル global-setup の計画書 |

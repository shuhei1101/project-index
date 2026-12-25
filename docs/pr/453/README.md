# mdmark v0.17.2 の配布物へ追従する

## 概要

project-index が使用する mdmark を、v0.17.1 から v0.17.2 へ更新する。

## 背景

[Issue #452](https://github.com/shuhei1101/project-index/issues/452) の要望。
mdmark v0.17.2 が公開され、配布元から追従の依頼が届いた。
1 つ前の v0.17.1 への追従は [PR #447](https://github.com/shuhei1101/project-index/pull/447) で対応した。
端末の設定 `mdmark_ref` の既定値をタグに固定しているため、バージョンごとに既定値と記載箇所の更新が必要になる。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理と変更箇所の由来 |
| [索引のサーバー](./索引のサーバー.mark.md) | 端末の設定・mdmark の設定の計画書 |
| [プラグイン](./プラグイン.mark.md) | スキル global-setup の計画書 |

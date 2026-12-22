# project-index.yaml でルール索引を配信し、索引のエントリの検査を validators に追加する

## 概要

このリポジトリのルール索引（`rules.yaml`）を project-index の文書として配信し、`write_docs` と画面の書き込みの API が、検査に合格したエントリのみを書き込むようにする。

## 背景

[Issue #270](https://github.com/shuhei1101/project-index/issues/270) の要望。
[shuhei1101/rule-inject#213](https://github.com/shuhei1101/rule-inject/pull/213) が、索引のエントリ 1 件を検査するコマンド `rule-inject-validate-entry` と索引のスキーマを追加し、rule-inject のタグ `v0.3.0` に含まれた。
rule-inject 自身の配信元の設定には、[shuhei1101/rule-inject#217](https://github.com/shuhei1101/rule-inject/pull/217) で同じ行を追加済み。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理 |
| [索引のサーバー](./索引のサーバー.mark.md) | 配信元の設定の計画書 |

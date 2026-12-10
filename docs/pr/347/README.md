# サーバーのログを JSON Lines にし、環境変数と端末の設定を pydantic-settings の Settings で読み込む

## 概要

索引のサーバーのログを JSON Lines の構造化ログにし、環境変数と端末の設定を pydantic-settings の Settings の 1 か所で読み込んで既定値もそこだけに持つ。

## 背景

[Issue #330](https://github.com/shuhei1101/project-index/issues/330) の要望。
[#322](https://github.com/shuhei1101/project-index/issues/322) の点検（作業 PR [#323](https://github.com/shuhei1101/project-index/pull/323)）で、ログがテキストの書式で、環境変数を各モジュールが `os.environ` から参照し、端末の設定を別の関数が読み込んでいることが、knowledge の規約『JSON Lines 構造化ログ』『pydantic-settings による設定管理』と異なると分かった。
環境変数を 1 つ追加するたびに、参照する場所・既定値・説明（CFG-1・公開ドキュメント『設定』）を別々に修正している。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理と変更箇所の由来 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書 |

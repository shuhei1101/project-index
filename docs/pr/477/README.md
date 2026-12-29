# 文書の一覧の結合テスト 2 件が、裏の処理の開始時期によって `assert held` で失敗しないようにする

## 概要

`test_normal_when_background_check_running` と `test_normal_when_other_sources_loading` が、裏の処理と応答の保留のどちらが先に始まっても合格するようにする。

## 背景

[Issue #476](https://github.com/shuhei1101/project-index/issues/476) の要望。
[Issue #470](https://github.com/shuhei1101/project-index/issues/470)（Sprint v0.4.0 の区切り）の結合テストの全件の実行で 1 件失敗し、この修正のマージまで v0.4.0 のタグを打たずに待っている。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理と変更箇所の由来 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書 |

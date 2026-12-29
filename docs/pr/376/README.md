# write_docs の 1 回の書き込みの複数の文書を、配信元の検査の 1 回の起動へまとめて指定できるようにする

## 概要

配信元が、1 回の書き込みの複数の文書を検査（`validators[]`）の 1 回の起動でまとめて受け取れるようにし、複数の文書の `write_docs` が検査の起動の回数で時間の上限を超えないようにする。

## 背景

[Issue #375](https://github.com/shuhei1101/project-index/issues/375) の要望。`DocumentChecker` は文書 1 件ごとに検査のスクリプトを起動するため、起動ごとの uv・Python の立ち上げの時間が文書の数に比例して増え、[shuhei1101/knowledge#672](https://github.com/shuhei1101/knowledge/issues/672) では 5 件の書き込みが `WriteDeadlineExceededError` になった。knowledge 側の検査の読み込み直しは [shuhei1101/knowledge#673](https://github.com/shuhei1101/knowledge/pull/673) で修正し、この PR は project-index 側の起動をまとめる。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書 |

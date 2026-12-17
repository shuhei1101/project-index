# 文書の取得・文書の一覧の読み取り API で、文書の種類の表示名（documents[].title）を返却する

## 概要

利用側が読み取り API で文書を取得したときに、その文書の種類の表示名（配信元の設定の `documents[].title`）を同じ応答で受け取れるようにする。

## 背景

[Issue #378](https://github.com/shuhei1101/project-index/issues/378) の要望。
文書の取得（`GET /sources/{source}/docs/{path}`）の応答の `metadata` は種類の ID（`kind`）だけを持ち、種類の表示名を返却しない。
AI Monitor の作業 PR の本文の表（MCP `update_dev_docs_section`、[shuhei1101/ai-monitor#3992](https://github.com/shuhei1101/ai-monitor/issues/3992)）は、この応答から文書の論理名を取っており、文書の区分を日本語で表示するには種類の表示名が要る。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書 |

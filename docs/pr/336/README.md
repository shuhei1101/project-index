# 共通のメタデータのキー・エイリアスの種類と配信元の設定のモデルを 1 つの定義から参照する

## 概要

共通のメタデータのキー・エイリアスの種類・配信元の設定のキーを 1 つ追加するときに、触る場所を定義（キーの表・取り込むスキーマ・モデル）と設計書・説明の文書だけにする。

## 背景

束の親 [Issue #335](https://github.com/shuhei1101/project-index/issues/335) の要望で、子 Issue [#325](https://github.com/shuhei1101/project-index/issues/325)・[#324](https://github.com/shuhei1101/project-index/issues/324) をまとめて行う。
どちらも [#322](https://github.com/shuhei1101/project-index/issues/322) の点検（作業 PR [#323](https://github.com/shuhei1101/project-index/pull/323)）で見つかった。
共通のメタデータのキーとエイリアスの種類は `documents`・`search` の複数の一覧に別々に記載され、一覧どうしのずれを検知するテストが無い。そのため `main_tags` が、検索の結果では配列なのに使える項目では `string` になっている。
配信元の設定は、設計書 MOD-71 が `pydantic.BaseModel` と定めているのに実装は `dataclass` で、辞書から属性への変換・既定値・変換するキーの tuple を `sources/service.py` に別に持つ。共通のキーの列名の既定（`metadata.get("id", "id")`）も `write/service.py`・`documents/sqlite_rows.py` に直書きされている。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書 |

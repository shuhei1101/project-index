# 端末の負荷や時刻の逆行により不定に失敗する単体テストを修正する

## 概要

正しい実装に対して不定に失敗する単体テストを、端末の負荷と時刻の逆行によらず合格するようにする。

## 背景

[Issue #483](https://github.com/shuhei1101/project-index/issues/483) の要望で、次の 2 件をまとめて対応する。
どちらも、2026-12-30 に [PR #479](https://github.com/shuhei1101/project-index/pull/479) の作業で単体テストを 3 つに分けて並行実行した際に、1 回ずつ失敗した。

| Issue | 失敗したテスト | 原因 |
| --- | --- | --- |
| [#480](https://github.com/shuhei1101/project-index/issues/480) | `test_retry_queue_replace` | 再試行を取り消す操作が最初の間隔（0.02 秒）より遅れると、取り消す前に再試行が実行される |
| [#481](https://github.com/shuhei1101/project-index/issues/481) | `test_document_store_load_when_commit` | 時刻の逆行により、同じ長さの内容への書き換えの前後で更新日時が同じ秒になると、git が変更を検出しない（同じ準備の並列実行で再現した事象。失敗時の git の出力は記録が無い） |

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理と変更箇所の由来 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書（再試行の待ち行列のテストと、テストの共通の準備） |

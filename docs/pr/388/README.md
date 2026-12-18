# ブランチを指定した文書 1 件の取得を、初めての commit でも commit の書き出しと全文書の読み込みを待たずに返却する

## 概要

dev-docs の画面のサーバーが読み取り API の文書の取得でブランチ（`ref`）を指定した文書 1 件を取得するとき、初めて読む commit でも、読み込み済みの commit と同程度の時間で返却されるようにする。

## 背景

[Issue #386](https://github.com/shuhei1101/project-index/issues/386) の不具合。
作業中の PR のブランチは push のたびに commit が変わるため、dev-docs の画面で進捗（`docs/pr/{番号}/tasks.yaml`）を開くたびに初めての commit の扱いになり、文書 1 件の取得に約 9 秒かかる（2 回目は 0.3 秒）。
待ちの内訳は、commit の書き出し（`SnapshotStore.checkout`）が 58%、commit の全文書の照合と読み込みが 42% である。
[#216](https://github.com/shuhei1101/project-index/pull/216) で同じ commit の 2 回目以降は速くなったが、初めての commit は残っている。
[#171](https://github.com/shuhei1101/project-index/pull/171) で `default_ref` の文書の一覧に入れた、書き出さずに blob から読む経路を、`ref` の文書 1 件の取得は使用していない。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理 |
| [requirements.yaml](./requirements.yaml) | 影響するユースケース・更新ドキュメント・スコープ外 |
| [tasks.yaml](./tasks.yaml) | 工程ごとの状態 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書 |

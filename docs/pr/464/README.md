# 索引のサーバーの再起動前に、配信中の配信元の設定を検査し、違反があれば失敗にする

## 概要

再起動の反映作業の実行者が、再起動で配信が止まる配信元を、再起動の前に検出できるようにする。

## 背景

[Issue #463](https://github.com/shuhei1101/project-index/issues/463) の不具合。
[PR #461](https://github.com/shuhei1101/project-index/pull/461) の反映作業で、再起動前に配信中だった `aituber-material-templates` が、再起動後に `not_served` になった。
違反は再起動の約 1 時間半前に設定へ入っていたが、`scripts/restart_check.py` の `record` は稼働中のサーバーの状態のみを記録するため、再起動後の `verify` で初めて検出された。

関連する Issue:

| Issue | 関係 |
| --- | --- |
| [#435](https://github.com/shuhei1101/project-index/issues/435) | `restart_check.py` を作成した（完了）。再起動後の検出のみを扱う |
| [#334](https://github.com/shuhei1101/project-index/issues/334) | 違反が `documents[]` の 1 行に収まる場合に、その行のみを除外する（完了）。最上位のキーの違反は対象外 |

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理と変更箇所の由来 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書 |

# 裏の書き出しが上限で止まった後の結合テストと設計書を #388 の振る舞いに合わせ、結合テストの裏の処理を後のテストへ漏らさない

## 概要

裏のリビジョンの書き出しが上限で止まった後の振る舞いについて、設計書（SC-4・IF-15）と結合テストを #388 の後の振る舞いに合わせ、develop で pass させる。
結合テストのサーバーの裏の処理（検査・リビジョンの書き出し・書き出しの削除）が、テストの終了後に後のテストへ漏れないようにする。

## 背景

[Issue #392](https://github.com/shuhei1101/project-index/issues/392)（束の親）の要望で、次の 2 つの子 Issue をまとめて扱う。

| Issue | 事象 |
| --- | --- |
| [#390](https://github.com/shuhei1101/project-index/issues/390) | [PR #388](https://github.com/shuhei1101/project-index/pull/388) でブランチを指定した文書 1 件の取得が書き出さずに commit の blob から返却するようになり、結合テスト `test_normal_when_background_export_times_out` が develop で fail する（`assert len(_exported(caplog)) == 1` が `0 == 1`）。SC-4・IF-15 も「次の文書の取得が書き出し直す」のまま残っている |
| [#391](https://github.com/shuhei1101/project-index/issues/391) | 結合テストの `make_server` の後片付けが裏の処理の終了を待たず、残ったスレッドの `git archive` が後のテストの `time_out_archive` に記録されて不安定に fail する（[PR #389](https://github.com/shuhei1101/project-index/pull/389) のランナーで `test_normal_when_revision_export_times_out` が 1 回 fail した） |

[PR #389](https://github.com/shuhei1101/project-index/pull/389)（Issue #387）は develop へマージ済みで、書き出しの削除の裏の処理（`SnapshotStore.pruning`）が追加されている。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書 |

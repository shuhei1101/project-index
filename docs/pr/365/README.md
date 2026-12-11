# リビジョンの書き出しの削除順を決め、update の結合テストを手元でも合格させる

## 概要

リビジョンの書き出しが今のフォルダの 1 つ前を削除しないようにし、単体テストの `test_snapshot_store_checkout_when_over_keep` と結合テストの `test_update.py::test_normal` が手元でも安定して合格するようにする。

## 背景

束の親 [Issue #364](https://github.com/shuhei1101/project-index/issues/364) の要望で、次の 2 件を 1 つの作業 PR で行う。どちらも [PR #356](https://github.com/shuhei1101/project-index/pull/356) のテストの実行中に見つけた、以前からある不安定なテスト。

- [#359](https://github.com/shuhei1101/project-index/issues/359): `SnapshotStore._prune` は今のフォルダ以外を `st_mtime` だけで並べて削除するため、2 つのフォルダの更新日時が同じか前後すると、残すはずの 1 つ前のフォルダが削除され、単体テストが 3 回中 1 回 fail する
- [#360](https://github.com/shuhei1101/project-index/issues/360): `test_update.py::test_normal` が手元（WSL）で「再起動の後に待ち受けを始めなかった」で fail する。GitHub Actions のランナーでは pass する

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理と変更箇所の由来 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書 |

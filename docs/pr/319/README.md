# 衝突したときのスクリプトの環境変数に制限時間 PROJECT_INDEX_SCRIPT_TIMEOUT_SEC を追加する

## 概要

衝突したときのスクリプトが、project-index に止められるまでの秒数を環境変数 `PROJECT_INDEX_SCRIPT_TIMEOUT_SEC` で受け取れるようにする。

## 背景

[Issue #318](https://github.com/shuhei1101/project-index/issues/318) の要望（起点の作業 PR は [shuhei1101/ai-monitor#3943](https://github.com/shuhei1101/ai-monitor/pull/3943)）。
[MOD-238](https://docs.shuhdev.com/project-index/docs/module/MOD-238.py.yaml?rev=develop) の `run_conflict_script` は、制限時間を書き込みの API の応答の上限までの残りと `script_timeout_sec` の短い方にし、制限時間で止めたときは出力を空にする。
スクリプトはこの値を受け取らないため、衝突の前の書き込み・検査で残りが `script_timeout_sec` より短くなると、自分の期限より前に止められ、プッシュしたブランチや作成した PR の URL を呼び出し元へ返却できない。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書 |

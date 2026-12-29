# 端末の負荷が高い場合も書き込みの要求が期限に収まるように、処理時間を短縮し、書き込みの API の上限を再決定する

## 概要

端末の負荷が高い場合も、`ai-monitor` への `write_docs` と、710 件以上の `commit_documents` が、期限の超過で失敗しないようにする。

## 背景

[Issue #467](https://github.com/shuhei1101/project-index/issues/467) の要望。
[Issue #460](https://github.com/shuhei1101/project-index/issues/460) の反映作業『待ちの所要時間の計測』で、書き込みの要求 111 件の期間に、上限の半分を超えた待ちが 9 件あり、うち 5 件が時間切れになった（[tester の報告](https://github.com/shuhei1101/project-index/issues/460#issuecomment-8150129225)）。
現在の上限は [PR #410](https://github.com/shuhei1101/project-index/pull/410) で、負荷が 30 以上の計測を除いて決定した値である。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理と変更箇所の由来 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書と、所要時間の内訳 |

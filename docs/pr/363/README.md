# 書き込みの API の ProblemDetail に kinds・reason を宣言し、replace で YAML の本文の文字列を受けて書き込む

## 概要

dev-docs が書き込みの API の失敗の理由（`kinds`・`reason`）を生成したモデルから型付きで参照でき、画面とエージェントが YAML の文書を記載したとおりの本文のまま `replace` で書き込めるようにする。

## 背景

束の親 [Issue #362](https://github.com/shuhei1101/project-index/issues/362) の要望で、次の 2 件を 1 つの作業 PR で行う。どちらも `schemas/openapi.json` の書き込みの API の宣言を変更する。

- [#357](https://github.com/shuhei1101/project-index/issues/357): `ProblemDetail` は `extra="allow"` で、403 の `DirectCommitNotPermittedError` の `kinds` と 409 の `BaseCommitUnusableError` の `reason` を宣言していない。dev-docs の作業 PR [shuhei1101/dev-docs#416](https://github.com/shuhei1101/dev-docs/pull/416) は、宣言されるまで `model_extra` から読み取っている
- [#358](https://github.com/shuhei1101/project-index/issues/358): dev-docs の画面は YAML の文書のファイル全体を `replace` の `data`（JSON の値）にして送信しているため、引用符の無い日付など JSON の値にできない値を持つファイルを送信できず（[shuhei1101/dev-docs#420](https://github.com/shuhei1101/dev-docs/issues/420)）、書き出し直しで引用符・コメントも変わる

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書 |

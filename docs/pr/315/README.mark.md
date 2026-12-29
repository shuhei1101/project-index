# 端末の設定の配信元の 1 行の変更の request に direct_commit.write_api_kinds・write_api_config を記載する

## 概要

インターフェース定義『端末の設定の配信元の 1 行の変更』（IF-33）を読んだ呼び出し側が、`source.direct_commit.write_api_kinds`・`source.direct_commit.write_api_config` を送信できることと、送信したときの重ね方を判断できるようにする。

## 背景

[Issue #314](https://github.com/shuhei1101/project-index/issues/314) の要望。
IF-33 の `request` は `direct_commit` の行を `scope`・`kinds` だけ持つが、実装の `_merge_direct_commit` は `write_api_kinds`・`write_api_config` も受け付けて行に重ねており、設計書と実装が食い違う。
[shuhei1101/aituber#380](https://github.com/shuhei1101/aituber/pull/380) の reviewer の [対象外の逸脱の報告](https://github.com/shuhei1101/aituber/pull/380#discussion_r4759095191) で見つかった。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理 |
| [索引のサーバー](./索引のサーバー.mark.md) | インターフェース定義の計画書 |

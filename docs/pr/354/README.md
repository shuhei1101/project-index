# 共通のキーの型の検査・書き込みの API の OpenAPI・.mcp.json のポート・module の一覧の行

## 概要

利用者が共通のキーの値の型のずれを管理の MCP で確認でき、dev-docs が書き込みの API を型付きで呼べ、端末の設定の `port` だけを変えた端末でも MCP がつながり、モジュール構成の一覧から全ての設計書を開けるようにする。

## 背景

束の親 [Issue #353](https://github.com/shuhei1101/project-index/issues/353) の要望で、次の 4 件を 1 つの作業 PR で行う。

- [#345](https://github.com/shuhei1101/project-index/issues/345)・[#344](https://github.com/shuhei1101/project-index/issues/344)・[#346](https://github.com/shuhei1101/project-index/issues/346): [PR #343](https://github.com/shuhei1101/project-index/pull/343) のスコープ外と作業中に見つけたずれ。型に合わない共通のキーは読み取り API で除かれ、サーバーのログに警告が出るだけになっている。書き込みの API は `schemas/openapi.json` に含めていない。`docs/module/index.yaml` に MOD-267〜MOD-270 の行が無い
- [#340](https://github.com/shuhei1101/project-index/issues/340): [PR #338](https://github.com/shuhei1101/project-index/pull/338) でフックとサーバーのポートの決め方を統一したが、`.mcp.json` の接続先だけが端末の設定の `port` を参照しない

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書 |
| [プラグイン](./プラグイン.mark.md) | プラグインの計画書 |

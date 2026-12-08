# 読み取り API と端末の設定の API の OpenAPI をリポジトリに配置し、応答の型と既定値を他のリポジトリから参照できるようにする

## 概要

読み取り API と端末の設定の API の OpenAPI をリポジトリに配置し、dev-docs が応答の型と既定値を project-index の定義から生成できるようにする。

## 背景

[Issue #339](https://github.com/shuhei1101/project-index/issues/339) の要望。
dev-docs のサーバーと画面は、project-index の読み取り API・端末の設定の API の応答の型と既定値を手で複製している（[shuhei1101/dev-docs#385](https://github.com/shuhei1101/dev-docs/issues/385)）。
project-index は応答を pydantic のモデルで返却し operationId も決めているが、`FastAPI(openapi_url=None)` のため OpenAPI をどこにも公開していない。
利用する側の作業 PR [shuhei1101/dev-docs#391](https://github.com/shuhei1101/dev-docs/pull/391) は、配置した OpenAPI から pydantic のモデルを生成して応答を検証する。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書 |

# 型検査と ruff の設定を knowledge の規約にそろえ、既存の違反をベースラインに記録して lock で検査する

## 概要

basedpyright と ruff の設定を knowledge の規約にそろえ、`Any` の流入・理由の無い抑止・値の閉じた分岐の漏れを lint の層で検知する。
既存の違反はベースラインに記録し、ベースラインに無い違反だけで失敗させる。

## 背景

[Issue #380](https://github.com/shuhei1101/project-index/issues/380) の要望。
knowledge の規約（[a777d2a](https://github.com/shuhei1101/knowledge/commit/a777d2ac850c9031a552cefba6325c6bc4e1116b)）が、型検査で止めるもの（`reportAny`・抑止のコメント・`reportImplicitOverride`・`reportUnreachable`・`reportMissingTypeStubs`・ruff の `PGH003`・`FBT`）と、既存の違反をベースラインで減らす方法を定めた。
develop（[fa0d96d3](https://github.com/shuhei1101/project-index/commit/fa0d96d3)）の `pyproject.toml` はこれらの設定を持たず、ベースライン（`.basedpyright/baseline.json`）は [#350](https://github.com/shuhei1101/project-index/pull/350) で 0 件にした後に削除されている。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理と変更箇所の由来 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書 |
| [プラグイン](./プラグイン.mark.md) | プラグインの計画書 |

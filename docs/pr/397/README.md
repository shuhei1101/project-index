# 引数なしの describe が返却する注意を作業場所で修正できる配信元に絞って配信元ごとに 1 行へまとめ、引数 warnings で詳細を取得可能にする

## 概要

引数なしの `describe` を呼ぶエージェントが、その作業場所で修正できる配信元の注意だけを配信元ごとに 1 行で受け取り、ほかの配信元の注意と 1 件ごとの詳細は、出力とツールの説明が案内する取得方法で参照できるようにする。

## 背景

[Issue #395](https://github.com/shuhei1101/project-index/issues/395) の要望。
引数なしの `describe` は、使える配信元の表の後の「注意」に、使える配信元の全ての同期のずれ・エイリアスのキーの違反・`nav` の警告・配信していない配信元を 1 件 1 行で返却する（[配信元の説明](https://docs.shuhdev.com/project-index/docs/interface/IF-1.yaml?rev=develop) の出力 `warnings`）。
2026-12-18 の再現では、作業場所 `~/repo` で約 50 行の注意が付き、どれもその作業で修正する対象ではなかった。
同じ趣旨で `search_docs` の既定の出力を縮めた変更は [#396](https://github.com/shuhei1101/project-index/pull/396)（[Issue #394](https://github.com/shuhei1101/project-index/issues/394)）。

## 計画書

| ファイル | 中身 |
| --- | --- |
| [要件](./要件.mark.md) | 要望の整理 |
| [索引のサーバー](./索引のサーバー.mark.md) | 索引のサーバーの計画書 |

# HTTPのAPI

読み取り API・端末の設定の API・書き込みの API のエンドポイント・入出力・エラーの一覧

## 共通

接続先は `http://127.0.0.1:${PROJECT_INDEX_PORT:-8786}` で、文書の MCP・管理の MCP と同じ 1 つのポートです。
`PROJECT_INDEX_PORT` の決め方は [プラグイン](./コアコンセプト-プラグイン.md) にあります。
`127.0.0.1` でだけ待ち受け、認証はありません。
応答の JSON のキーは camelCase で、パス・クエリのパラメータ名は変えません。
エラーは RFC 9457 の `application/problem+json` で返し、404 は `missing`（`source`・`not_served`・`ref`・`doc`）に見つからなかったものを入れます。

## OpenAPI

読み取り API・端末の設定の API・書き込みの API の入出力は、OpenAPI の文書としてリポジトリの `schemas/openapi.json` に配置しています。
応答のスキーマはモデルの既定値を `default` に持ち、失敗の応答（`4XX`・`5XX`）は `application/problem+json` の `ProblemDetail` です。
`ProblemDetail` は、例外ごとのスキーマを `type`（`urn:project-index:error:{例外名}`）で判別する `oneOf` です。
例外ごとのスキーマは、共通のキー（`type`・`title`・`status`・`detail`・`nextSteps`）と、その例外が返却する拡張メンバー（`kinds`・`reason`・`errors[]` など）だけを型つきで持ちます。
同じ名前のキーも例外ごとの型で、`reason` は `BaseCommitUnusableError` だけ `not_found`・`not_ancestor` の 2 つの値で、ほかの例外は文字列です。
配列・辞書の既定値（`[]`・`{}`）も `default` に持ちます。
端末の設定の行の `direct_commit` は、要求（`PUT`・`POST /settings/sources` の本文の行・`PATCH /settings/sources/{id}` の `source`）では snake_case のキーの `SourceDirectCommit`、`GET /settings/sources` の応答の `sources[].directCommit` では camelCase のキーの `SettingsSourceDirectCommit` です。
operationId は `{タグ}-{名前}`（`read-list_documents` など）です。
`info.version` は、契約を壊す変更（ルート・キーの削除、型の変更）のときだけ上がります。
他のリポジトリからは、commit かタグで固定した `https://raw.githubusercontent.com/shuhei1101/project-index/{commit かタグ}/schemas/openapi.json` を取り込みます。
実行中のサーバーは OpenAPI（`/openapi.json`・`/docs`）を公開しません。

## 読み取り API

<!-- table: {"kind": "data"} -->

| エンドポイント | 返すもの | 主なエラー |
| --- | --- | --- |
| `GET /sources?include_loading=` | 配信元ごとの ID・状態（`serving`・`not_served`・`disabled`）・配信していない理由。全ての配信元の読み込みが終わるまで待って返す。`include_loading=true` で待たずに返し、読み込みが終わっていない配信元を `loading` で返す | - |
| `GET /sources/{source}/config?schemas=` | 配信元の設定のうち `nav`・`documents[]`（スクリプトのコマンドを除く）・`decisions.folders`・`github`・`diff`・本文の直コミットを断る種類（`directCommit.metadataOnlyKinds`。`direct_commit.kinds[]` の `body: false` の種類）。`schemas=true` で `documents[]` の行ごとの `$ref` を解いた種類のスキーマも返す | 404（無い・配信していない配信元）・504（`schemas=true` で、リビジョンの書き出しが待ち時間の上限を超えた。`RevisionExportTimeoutError`） |
| `GET /sources/{source}/docs?ref=&values=&common_keys=` | 指したリビジョン（省くと `default_ref`。`storage.type: disk` の配信元は `ref` を無視して登録したフォルダを読み、応答の `ref` は空）の文書の ID・パス・種類・種類の表示名（配信元の設定の `documents[].title`。無ければ `null`）・メタデータ・バージョン。`values=true` で文書の値も返す。`common_keys=true` で、配信元の設定の行の `metadata`・`alias_type` で解決した共通のキーも返す。配信元の設定の `documents[].search_exclude` に該当する文書も除かずに返し、`excluded` を `true` にする。リビジョンは書き出さずに commit から読む | 404（配信元・リビジョン） |
| `GET /sources/{source}/docs/{path}?ref=&id=` | 文書の値・種類のスキーマ・メタデータ（種類の表示名 `kindTitle` と解決した共通のキーを含む）・値の最上位のキーごとのバージョン（`itemVersions`）。管理用の YAML の行の文書は本文の文字列と本文のファイルのパスも返す。1 ファイル 1 文書の YAML の文書は、ファイルの本文の文字列（`content`。コメント・引用符・キーの順序をそのまま保つ）も返す。`converters[]` を指す種類は、スクリプトが出した Markdown か変換の失敗 | 404（配信元・リビジョン・文書）・504（リビジョンの書き出しが待ち時間の上限を超えた。`RevisionExportTimeoutError`） |
| `GET /sources/{source}/decisions` | `decisions.folders` にある検討事項の ID と、ID ごとに当たるフォルダの数 | 404（配信元） |
| `GET /sources/{source}/decisions/{id}` | ちょうど 1 つのフォルダにある検討事項の文書の本文 | 404（当たるフォルダが 0 個か 2 個以上。`reason` に `not_found`・`ambiguous`） |
| `GET /sources/{source}/search?q=&ref=&limit=&include_excluded=` | 語を含む文書の ID・文書のファイルのパスと一致した箇所と、本文で語を含む行の数（`matchCount`）。配信元の設定の `documents[].search_exclude` に該当する文書は既定で除き、除いた件数を `excludedCount` に入れる。`include_excluded=true` で除かずに返し、該当する文書に `excluded: true` を付ける | 400（語が空・長すぎる）・404・504（リビジョンの書き出しが待ち時間の上限を超えた。`RevisionExportTimeoutError`） |
| `GET /sources/{source}/refs?commits=` | ブランチ・タグ・最近の commit。Git 管理外の配信元と `storage.type: disk` の配信元は `git: false` | 404（配信元） |
| `GET /sources/{source}/files/{path}?ref=` | 配信元のフォルダの下のファイル（文書でない画像なども含む。`.git` の下を除く）の、指したリビジョンのバイト列を変換せずに返却する。`Content-Type` は拡張子から決め、決められないファイルと圧縮の拡張子（gzip は `application/gzip`）は展開した後の種類にしない。応答は `X-Content-Type-Options: nosniff` と `Content-Security-Policy: sandbox` を持つ。`storage.type: disk` の配信元と Git 管理外の配信元は `ref` を無視して登録したフォルダのファイルを返却する | 404（配信元・リビジョン・ファイル。`..` を含むパス・シンボリックリンクを指すか経由するパスも `missing: file`）・422（大きさが 100 MiB を超える。`FileTooLargeError` の `limitBytes`・`sizeBytes`） |

<!-- /table -->

`{path}` は文書のファイルのパスか本文のファイルのパスで、配信元の直下から拡張子つきで指します。
1 つの管理用の YAML の中の行の文書は、`id` に文書の ID を指して 1 つに選びます。
スキーマ駆動の Markdown への変換は行いません。値とスキーマから画面の本文を作るのは、dev-docs の画面のサーバーです。

## 端末の設定の API

<!-- table: {"kind": "data"} -->

| エンドポイント | 動き | 主なエラー |
| --- | --- | --- |
| `GET /settings/sources` | 端末の設定の `sources[]` の行と、配信元ごとの状態を返す | - |
| `PUT /settings/sources` | `sources[]` を丸ごと保存して配信元を再読み込みし、状態を返す | 403（別のオリジン）・422（スキーマに通らない） |
| `POST /settings/sources` | 配信元の行を 1 行追加して再読み込みする（201）。同じ id の行があれば追加せず、内容が同じかを返す（409） | 403・409・422 |
| `PATCH /settings/sources/{id}` | 配信元の行を 1 行だけ、送信したキーで変更し、その配信元だけを再読み込みする | 400（引数の誤り）・403・404（行が無い）・409（内容のバージョンが古い）・422 |
| `DELETE /settings/sources/{id}` | 配信元の行を 1 行だけ削除し、その配信元を配信から除外する | 400・403・404・409 |

<!-- /table -->

`PUT`・`POST`・`PATCH`・`DELETE` は、`Origin` と `Sec-Fetch-Site` を持たない要求（サーバーの側からの呼び出し）と、project-index と同じオリジンの要求だけを受け、ブラウザが別のオリジンから送る書き込みを 403 で断ります。
保存は `settings.yaml` の `sources` だけを書き換え、他のキーとコメントを残します。
`PUT` で行に含めなかったキー（`enabled`・`scope.read`・`scope.write`・`outside_read`・`storage`）は、ファイルの同じ配信元の行（`id`、無ければ配信元の設定の `name` で照合します）の今の値で残ります。
`GET` の行は、端末の設定の `outside_read` を `outsideRead` で返します。
`PUT`・`POST`・`PATCH` の再読み込みは、管理の MCP の `reload` と同じく、配信元の一覧を差し替えた時点で応答します（[管理のMCP](./管理のMCP.md) の `## reload`）。
`sources[].direct_commit.on_conflict` は `GET` で返さず、`PUT`・`POST`・`PATCH` で送ると 422 で断ります。`PUT`・`PATCH` で書き換えた行も、ファイルの `on_conflict` の値を残します。
`storage` は記載した行だけが `storage.type`（`git`・`disk`）で返し、`git`・`disk` 以外の値を送った書き換えは 422 で断ります。
`GET` と書き換えの応答は、端末の設定の内容のバージョンを `version` で返します。
書き換えの要求の `expectedVersion`（`DELETE` はクエリ）が今の内容のバージョンと違うと、書き換えずに 409 で断り、今の内容のバージョンを `current` で返します。
4 つとも `expectedVersion` が必須で、無いときは 400 で断ります。
5 つとも、端末の設定の最上位の project-index が知らないキーを誤りにせず、応答の `warnings[]`（`path`・`reason`）で返します。知らないキーが無いときは空の配列です。

## 書き込みの API

<!-- table: {"kind": "data"} -->

| エンドポイント | 動き | 主なエラー |
| --- | --- | --- |
| `GET /sources/{source}/config/file` | 書き込みの API で書き換える前の `project-index.yaml` の内容（端末の設定を重ねる前のファイルのまま）・バージョン・コミットするブランチ・書き換えられないキー。端末の設定の `sources[].direct_commit.write_api_config` と配信元の設定の `direct_commit.config` の両方で許可した配信元だけで、`Origin` と `Sec-Fetch-Site` を持たない要求と project-index と同じオリジンの要求だけを受ける | 403（許可していない・別のオリジンの要求）・404（配信元）・409（配信元の設定を複数のファイルに分けている・直コミットを使用できない・ワークツリーが無い） |
| `POST /sources/{source}/commits` | 本文の `writes`（`write_docs` の `operations` と同じ操作）と `deletes`（`id`・`expectedVersion`）を 1 回で受け、`write_docs`・`delete_docs` と同じ検査に合格させてから、1 つのコミットにまとめてコミットするブランチへプッシュする。`sourceConfig`（`content`・`expectedVersion`）を添えると `project-index.yaml` も同じコミットで書き換え、プッシュした後に配信元を再読み込みする（`validators`・`converters`・`generators`・`direct_commit`・`worktrees` は書き換えられない）。`dryRun: true` で検査と差分だけを返す | 400（引数の誤り）・403（別のオリジン・直コミットを許可していない種類・読み取り専用の種類（SQLite の表の行）・配信元の設定の直コミットを許可していない）・404（配信元・文書）・409（バージョン・ワークツリーの状態・プッシュを断られた・`baseCommit` を起点に使えない・配信元の設定を複数のファイルに分けている）・422（検査の違反・書き換えられないキーの変更）・500（生成の失敗）・502（取得・プッシュの失敗）・504（書き込みの期限） |

<!-- /table -->

作業場所を持たない画面のサーバーの要求で、直コミットだけを行います。
直コミットできるのは、端末の設定の `sources[].direct_commit.write_api_kinds` に記載し、配信元の設定の `direct_commit.kinds[]` にもある種類の文書だけです（[設定](./設定.md)）。
配信元の設定で本文の直コミットを断る種類（`body: false`）は、本文のファイルが書き換わる・作られる・移る・削除される操作を 1 つでも含む要求を、要求全体で 422 で断ります。
書き込みと削除で書き換わる文書（参照を外す参照元を含む）が 1 つでも検査に合格しないか許可していない種類なら、どの文書も書き込まず、リモートも変えません。
`writes[]` の `replace` は、`data` の代わりに `content`（YAML の本文の文字列）を受け、その文字列のままファイルに書き込みます（[文書のMCP](./文書のMCP.md) の「本文の文字列の置き換え」）。
`content` の指定の誤りは 400、YAML として読み込めない `content` は 422 です。
文書の取得の `content` は、そのまま `replace` の `content` に指定できます。`records` の行・管理用の YAML の行・SQLite の表の行の文書では `null` で、YAML として読み込めないファイルでも返します。
1 回の要求で受ける操作は、`writes` と `deletes` の合計で 1,000 件までです。超えた要求は 400 で断ります。
書き込みの期限は件数によらず 32 秒で、応答は 48 秒以内に返します。呼び出し側の待ち時間は、60 秒以上にしてください。
1,000 件が期限に収まるのは、次の操作の要求で、ほかの変更と衝突せず、プッシュも断られない場合です。端末の負荷が高いときは、この場合も期限を過ぎることがあります。

- 1 ファイル 1 文書の種類の `create` と、`content` を指定した `replace`
- `records` の種類の `create`（追加先の管理用の YAML が既に持つ要素が 1,000 件までの場合）

`records` の種類の `create` は、管理用の YAML が既に持つ要素が多いほど時間が延びます。この時間はファイル全体の読み込みと書き出しのもので、1 回の要求の件数を減らしてもほとんど短くなりません。
1,000 件を超える要素を持つ管理用の YAML への追加が期限を過ぎる場合は、負荷の低いときに再実行するか、管理用の YAML を分けてください。
`records` の種類の `update`・`replace`・削除は、1 件ごとにファイル全体を読み書きします。1 回の要求を 50 件以下に分けてください。

期限を過ぎた要求（504）は何も書き込んでいないため、同じ要求を再実行できます。同じ配信元へのほかの書き込みを待つ間に期限を過ぎた要求も同じです。
本文には `message`（コミットの説明）が必須で、`branch`（上書きするブランチ）・`onReferenced`（`fail`・`unlink`）を指定できます。
SQLite の表の行の文書への操作を含む要求は 403（`ReadOnlyKindError`）で断り、失敗の本文の `errors[]` に断った操作の位置（`writes[1]` など）を返します。
応答は `applied`・`results[]`（`kind` が `write`・`delete`）・`unlinked[]`・`commit`（`sha`・`branch`・`retried`）・`conflict` です。

本文に `baseCommit`（編集を始めたときのコミットするブランチのコミット）を指定すると、今のブランチではバージョンの不一致・文書が無い・参照されている・検査の違反で断られる要求も、`baseCommit` で許可と検査に合格すれば、修正をブランチに残して 200 で返します。

- `baseCommit` から `project-index/conflict/{YYYYMMDD-HHMMSS}-{コミットの 7 桁}`（時刻は UTC）のブランチを作り、書き込みと削除を 1 つのコミットにします。ブランチはプッシュしません
- 許可は今のブランチの配信元の設定で判定し、スキーマ・`validators[]`・`generators[]` と文書の値は `baseCommit` のものを使用します
- `baseCommit` でも合格しない要求は、今のブランチで断った理由で断ります
- 端末の設定の `sources[].direct_commit.on_conflict.command` があれば、ブランチを作った後に実行し、終了コードと出力の末尾を返します。スクリプトが失敗してもブランチは残ります
- 応答の `conflict` は `branch`・`commit`・`baseCommit`・`errors[]`（今のブランチで断った理由）・`script`（`exitCode`・`timedOut`・`stdout`・`stderr`）を持ちます。`dryRun: true` ではブランチを作らず、`branch`・`commit`・`script` は `null` です

`itemVersions` の値を `writes[].expected_version` に項目のパス → バージョンの辞書で指定すると、同じ文書の別の項目の変更とは衝突しません。
`Origin` の扱いは端末の設定の API の書き換えと同じです。

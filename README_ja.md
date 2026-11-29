# Kanary

Kanary は、アラーム、通知、信頼性監視のための Python ベースの実行環境です。  
監視対象から値を読む `Source`、その値を評価する `Rule`、alert event を外部へ送る `Output` を Python で定義します。

`Source`, `Rule`, `Output` を分けることで、値の取得、異常判定、通知の責務が混ざりにくくなります。監視対象や通知先が増えても、監視定義を整理しやすいのが Kanary の基本的な考え方です。

## インストール

通常のインストール方法は PyPI です。

```bash
pip install kanary
```

`uv` を使う場合は次でも構いません。

```bash
uv tool install kanary
```

`kanary` と `kanaryctl` の実行ファイルがインストールされます. Kanary は Python 3.11 以上で動き、標準 library 以外を必要としません。`pip install 'kanary[plugins]'` とすると、SQL の helper が PostgreSQL に使う `psycopg` も入ります。

sourceからの実行は以下です。

```bash
git clone https://github.com/mzks/kanary
cd kanary
uv sync
uv run python -m kanary ./demo
```

### Docker

release imageはGitHub Container Registryで公開しています。`linux/amd64`と`linux/arm64`に対応しています。

```bash
docker pull ghcr.io/mzks/kanary:0.9.0
```

plugin directoryをread-onlyでmountし、SQLiteのstate databaseはnamed volumeへ保存します。

```bash
docker run --name kanary --restart unless-stopped \
  -p 8000:8000 \
  -v "$(pwd)/plugins:/etc/kanary/plugins:ro" \
  -v kanary-data:/var/lib/kanary \
  ghcr.io/mzks/kanary:0.9.0
```

このimageは、次と同等のcommandを実行します。

```bash
kanary /etc/kanary/plugins \
  --state-db /var/lib/kanary/kanary.db \
  --api-port 8000
```

container起動後、`http://127.0.0.1:8000/viewer`を開きます。`0.9.0`は導入するrelease versionへ置き換えてください。tag付きreleaseでは`latest`も公開されます。

## 最初にやること

最初は `demo/` の最小例を動かしてください。

```bash
kanary ./demo
```

その後は次の順がおすすめです。

1. [demo/basic_monitoring.py](demo/basic_monitoring.py) を読んで、最小の `Source`, `Rule`, `Output` を把握する
2. [docs/getting_started_ja.md](docs/getting_started_ja.md) と [examples/getting_started.py](examples/getting_started.py) を読み、手を動かしながら流れを確認する
3. `kanary new --list` で、すぐ使える plugin（SQL、Slack、Discord、mail、相互監視など）を見て、そこから始める
4. 自分の `plugins/` directory を作り、最初は `Source` を 1 つ、`Rule` を 1 つだけ書く

## 最小例

最小の実行例は [demo/basic_monitoring.py](demo/basic_monitoring.py) にあります。
プラグインをおくディレクトリを作成して, 以下スクリプトをおいてください.

```python
from datetime import datetime, timezone

import kanary


@kanary.source(source_id="demo", interval=10.0)
class DemoSource:
    def poll(self):
        return kanary.inputs([
            ("temperature", 23.4, datetime.now(timezone.utc)),
        ])


@kanary.rule(
    rule_id="demo.temperature.high",
    inputs="demo:temperature",
    severity=kanary.WARN,
    tags=["demo"],
)
class DemoTemperatureHigh:
    threshold = 25.0

    def evaluate(self, ctx):
        temperature = ctx.value()
        if temperature is None:
            return kanary.ok("temperature is missing")
        return kanary.error_if(
            temperature > self.threshold,
            f"temperature={temperature} is higher than {self.threshold}",
        ) or kanary.ok(
            f"temperature={temperature} is within limit",
        )


@kanary.output(output_id="console")
class ConsoleOutput:
    def emit(self, event):
        print(
            event.rule_id,
            event.current_state.value,
            event.current_severity.name,
            event.transition.value if event.transition else "-",
            event.message,
        )
```

この例で実装しているのは最低限の interface だけです。

- 値を返す source
- 値を評価する rule
- alert event を受け取る output

内部では Kanary が plugin の読み込み、source の定期実行、rule の評価、alert state の管理、HTTP API と Web viewer の提供を行います。

あとから短く書きたくなったら、`RangeRule`, `StaleRule`, `ThresholdRule` などの組み込み helper class に置き換えられます。
また, ユーザーは独自のclass factory関数を実装できます.

source の `poll()` は `kanary.inputs(...)`, `kanary.no_data(...)`, `kanary.no_update(...)`, `kanary.skip(...)` のどれかを返します。  
rule の public API としては `kanary.ok(...)`, `kanary.firing(...)`, `kanary.warn(...)`, `kanary.error(...)`, `kanary.critical(...)` を使うのが通常です。  
`kanary.Evaluation(...)` は advanced な書き方として引き続き使えます。

## 実行方法

基本実行:

```bash
kanary ./demo
```

version の確認:

```bash
kanary --version
kanaryctl --version
```

`run` は省略可能です。次は同じ意味です。

```bash
kanary ./demo
kanary run ./demo
python -m kanary ./demo
python -m kanary run ./demo
```

API / Web viewer の port を明示する場合:

```bash
kanary ./demo --api-port 8000
```

別マシンからアクセスできるようにする場合:

```bash
kanary ./demo --api-host 0.0.0.0 --api-port 8000
```

SQLite に履歴を保存する場合:

```bash
kanary ./demo --state-db ./var/kanary.db
```

Outputの`emit()`を呼ばずにroutingを確認するshadow instance:

```bash
kanary ./demo --api-port 8001 --node-id demo-shadow --no-output-emit
```

Web viewer:

```text
http://<host>:8000/viewer
```

CLI 引数の確認:

```bash
kanary --help
kanaryctl help
```

診断用のコマンド:

```bash
kanaryctl test-poll demo
kanaryctl test-evaluate demo.temperature.high --print-template
kanaryctl test-evaluate demo.temperature.high --payload-json '{"inputs":{"demo:temperature":{"value":30.0,"timestamp":"2026-05-29T00:00:00+00:00"}},"status":"ok"}'
kanaryctl test-fire demo.temperature.high --state FIRING --reason "delivery test"
```

rule 実装では通常、単一 input なら `ctx.value()`、複数 input なら `ctx.inputs()` を使います。  
`test-evaluate` だけは例外で、fully-qualified input name を key にした `inputs` map を受け取ります。`test-poll` が表示するのと同じ形です。  
`kanaryctl test-evaluate <rule_id> --print-template` を使うと、その rule 向けの canonical payload template を先に出せます。

plugin 単位の reload:

```bash
kanaryctl reload --rule 'demo.*'
kanaryctl reload --source 'demo*'
kanaryctl reload --output 'mail*'
kanaryctl reload --dirty
kanaryctl reload --all
kanaryctl reload --full
```

`dirty` は完全な依存解析ではなく、実用上のヒントです。Kanary は plugin 定義本体の変更と watched root 内の静的 import を見ますが、same-file helper の全変更や動的依存を完全には追いません。意図してコードを変えた場合は、該当する reload を明示的に実行してください。
`all` は watched な Python file に変更が無くても full discovery をやり直します。
`full` は in-process で Engine restart を行い、全 source/rule/output を再初期化します。

## 環境変数

Kanary 本体に必須の環境変数はありません。必要に応じて次を使えます。

- `KANARY_SQLITE_PATH`
  SQLite の保存先を環境変数で指定したいときに使います。
- `KANARY_API_URL`
  `kanaryctl` の接続先を既定化したいときに使います。
- `KANARY_API_HOST`
  API と Web viewer の bind host を変えたいときに使います。既定は `0.0.0.0` です。
- `KANARY_NODE_ID`
  peer export/import に使う node identifier を指定したいときに使います。未指定時は hostname を使います。

`KANARY_*` という prefix は、基本的には Kanary engine/runtime 側の設定に使います。  
この repository の example plugin は、接続情報を追加の `KANARY_*` 変数に置く代わりに、plugin script の隣に置いた `*_config.toml`
のような local file を読む形を主に使います。相対 path を plugin script 基準で解決する `kanary.load_toml(...)` を推奨します。  
これらの local config file は auto-reload の監視対象ではないので、変更後は `kanaryctl reload ...` を明示的に実行してください。

## Demo と Examples

最小構成:

- [demo/basic_monitoring.py](demo/basic_monitoring.py)

より実運用に近い例:

- [examples/getting_started.py](examples/getting_started.py): [docs/getting_started_ja.md](docs/getting_started_ja.md) のコード
- [examples/factory_patterns.py](examples/factory_patterns.py): 似た rule をたくさん、Python の関数やループから作る
- [examples/sqlite_monitoring.py](examples/sqlite_monitoring.py) と [examples/sqlite_console_output.py](examples/sqlite_console_output.py): `dev/emulate_sqlite.py`（SQLite の table に変化する値を書き続ける）と組で動かすデモ

`demo/` は最初の 1 回を動かすための短い例です。自分の plugin は template から始めてください。`kanary new --list` で一覧が出て、[docs/templates_ja.md](docs/templates_ja.md) にそれぞれの中身があります。

## ネットワークとアクセス

KANARY は閉じたネットワーク（実験のネットワークや、実験に関わる人だけが入れる host）で動かす前提です。
API と Web viewer には、意図してログインも権限の区別もありません。実験に関わる人は誰でも、すべての alert を見て、acknowledge、silence、reload ができ、plugin のソースも読めます。管理者はいません。viewer に届く人は全員が、alert を自分ごととして扱います。操作には、それぞれ operator の名前と理由が記録されます。

- `--api-host` の既定は `0.0.0.0`（すべての interface）です。届く範囲を絞るには、1 つの interface に bind します: `--api-host 127.0.0.1`、または実験のネットワーク側の address。
- もっと広いネットワークから使う場合は、TLS と認証を付ける reverse proxy を前に置いてください。KANARY をそのまま internet に公開しないでください。
- Plugins 画面には plugin のソースが表示されます。secret は plugin のコードではなく、環境変数や secrets file（`kanary.load_json()`）に置いてください。

## Web viewer

Kanary には組み込みの Web viewer が含まれています。  
ただし、運用上の本体は HTTP API です。viewer はその API を使う標準 UI であり、必要なら API を使って独自の運用画面を実装できます。

## 文書

- [docs/getting_started_ja.md](docs/getting_started_ja.md)
  hands-on で流れを追う文書です。
- [docs/plugins_ja.md](docs/plugins_ja.md)
  plugin interface と組み込み helper class を説明します。
- [docs/templates_ja.md](docs/templates_ja.md)
  `kanary new` の全 template を目次付きで 1 ページにまとめたものです。
- [docs/operations_ja.md](docs/operations_ja.md)
  実行方法、viewer、CLI、永続化を説明します。
- [docs/api_ja.md](docs/api_ja.md)
  HTTP API と `kanaryctl` を説明します。
- [docs/development_ja.md](docs/development_ja.md)
  開発、lint、tests を説明します。
- [docs/deployment_ja.md](docs/deployment_ja.md)
  deployment layout と `systemd` を説明します。

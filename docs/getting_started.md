# Getting Started

This guide walks through a small monitoring setup by hand so you can understand the `Source -> Rule -> Output` flow.

The example reads the local machine's load average, fires an alert when it becomes too high, and records alert events to a file.

All code used in this guide is collected in [examples/getting_started.py](../examples/getting_started.py). The easiest way to start is to place that file in a watched directory, run it, and then edit it step by step.

## 1. Install And Start

The normal installation method is PyPI:

```bash
pip install kanary
```

Start Kanary:

```bash
kanary ./examples
```

If you want to access the Web viewer from another machine, bind explicitly:

```bash
kanary ./examples --api-host 0.0.0.0 --api-port 8000
```

## 2. Viewer

Once Kanary is running, open:

```text
http://127.0.0.1:8000/viewer
```

At this point you should see the plugins loaded from `examples/`.

## 3. Write A Source

Create a file such as `getting_started.py` in a watched directory.
The same source already exists in [examples/getting_started.py](../examples/getting_started.py).

```python
from datetime import datetime, timezone
import os

import kanary


@kanary.source(source_id="local_load", interval=10 * kanary.second)
class LocalLoadSource:
    def poll(self):
        load1, _, _ = os.getloadavg()
        cpu_count = os.cpu_count() or 1
        return kanary.inputs([
            (
                "load1_per_cpu",
                load1 / cpu_count,
                datetime.now(timezone.utc),
                {"raw_load1": load1, "cpu_count": cpu_count},
            ),
        ])
```

The minimum source interface is:

- `@kanary.source(source_id="...")`
- `poll(self)`
- usually return `kanary.inputs(...)`
- use `kanary.no_data(...)` for a real empty snapshot, `kanary.no_update(...)` to re-evaluate rules against the last snapshot, and `kanary.skip(...)` for an explicit no-op

`interval` controls how often the source is polled. If you omit it, the default
is 60 seconds. If you prefer wall-clock timing, you can use `schedule` with a
Unix cron-compatible 5-field expression such as `*/5 * * * *`. Do not set both
at the same time.
You can also implement `init(self)` and `terminate(self)`.

## 4. Write A Rule

Add a rule that fires when the load becomes high.

```python
@kanary.rule(
    rule_id="local_load.busy",
    inputs="local_load:load1_per_cpu",
    severity=kanary.WARN,
    tags=["getting-started", "demo"],
)
class LocalLoadBusy:
    description = "Alert when the 1-minute load average per CPU is high."
    runbook = "Run `uptime` or `top` on the monitored host."

    def evaluate(self, ctx):
        load = ctx.value()
        threshold = 0.50
        if load is None:
            return kanary.ok("load1_per_cpu is missing")
        return kanary.error_if(
            load > threshold,
            f"load1_per_cpu={load:.2f} is over {threshold:.2f}",
        ) or kanary.ok(
            f"load1_per_cpu={load:.2f} is within the normal range",
        )
```

The minimum rule interface is:

- `@kanary.rule(rule_id="...", inputs="source_id:input_name")`
- `severity`
- `tags`
- `evaluate(self, ctx)`
- usually return `kanary.ok(...)` or `kanary.firing(...)`
- `owner`, `description`, and `runbook` are optional metadata

High-level accessors such as `ctx.value()` for a single input or `ctx.inputs()` for multiple inputs are usually enough.

## 5. Use Rule Helper Classes

The same idea can often be expressed more compactly with a built-in helper class.
For example, here is a `ThresholdRule`:

```python
@kanary.rule(
    rule_id="local_load.busy_threshold",
    inputs="local_load:load1_per_cpu",
    severity=kanary.WARN,
    tags=["getting-started", "demo"],
)
class LocalLoadBusyThreshold(kanary.ThresholdRule):
    direction = "high"
    thresholds = [
        (0.50, kanary.WARN),
        (0.90, kanary.ERROR),
    ]
```

With helper classes, you usually do not write `evaluate()`. Instead, you configure class variables.

For `ThresholdRule`, you typically edit:

- `inputs`
- `direction`
- `thresholds`
- `hysteresis` when you want to reduce chattering near a boundary

Other common helper-class settings:

- `StaleRule`
  - `inputs`, `timeout`
- `RangeRule`
  - `inputs`, `low`, `high`, `hysteresis`
- `RateRule`
  - `inputs`, `high`, `low` (per second, e.g. `1.0 / kanary.minute`)

Use a custom rule only when a helper class no longer matches the monitoring logic cleanly.

If your environment is safe, you can test the alarm with the such command `openssl speed -multi 8`.

## 6. Write An Output

Outputs define where alert events go.
For a first example, a JSONL file is easy to understand.

```python
from pathlib import Path
import json

import kanary


@kanary.output(output_id="file", include_tags=["getting-started"])
class FileOutput:
    output_path = Path("getting_started_alerts.jsonl")

    def init(self):
        self.output_path.parent.mkdir(parents=True, exist_ok=True)
        self.output_path.touch(exist_ok=True)

    def emit(self, event):
        record = {
            "rule_id": event.rule_id,
            "previous_state": event.previous_state.value if event.previous_state else None,
            "current_state": event.current_state.value,
            "previous_severity": (
                kanary.severity_label(event.previous_severity)
                if event.previous_severity is not None else None
            ),
            "current_severity": kanary.severity_label(event.current_severity),
            "transition": event.transition.value if event.transition else None,
            "owner": event.owner,
            "tags": list(event.tags),
            "message": event.message,
            "occurred_at": event.occurred_at.isoformat(),
        }
        with self.output_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
```

This output only records alerts tagged with `getting-started`.

## 7. What Happens Next

Once you save the file, Kanary detects the file change and marks the plugin as dirty.
With the default `--auto-reload off`, apply the change explicitly:

```bash
kanaryctl --base-url http://127.0.0.1:8000 reload --dirty
```

If you start Kanary with `--auto-reload dirty` or `--auto-reload all`, the runtime applies changes automatically.
In the viewer, you should see:

- a `local_load` source on the Plugins page
- `local_load.busy` and `local_load.busy_threshold` on the Alerts page
- a `file` output on the Outputs page

Each alert event appends one line to `getting_started_alerts.jsonl`.

Changes to plugin files are detected automatically. Applying them is controlled by `--auto-reload` or by explicit `kanaryctl reload ...` commands. Changes to `src/kanary` still require a process restart.

You can also inspect alerts with the CLI:

```bash
kanaryctl --base-url http://127.0.0.1:8000 alerts
```

The Web viewer and `kanaryctl` use the same API.

For quick diagnostics, the CLI also supports:

```bash
kanaryctl --base-url http://127.0.0.1:8000 test-poll local_load
kanaryctl --base-url http://127.0.0.1:8000 test-evaluate local_load.busy --print-template
kanaryctl --base-url http://127.0.0.1:8000 test-evaluate local_load.busy --payload-json '{"inputs":{"local_load:load1_per_cpu":{"value":0.95,"timestamp":"2026-05-29T00:00:00+00:00"}},"status":"ok"}'
kanaryctl --base-url http://127.0.0.1:8000 test-fire local_load.busy --state FIRING --reason "mail output check"
kanaryctl --base-url http://127.0.0.1:8000 reload --dirty
```

`test-evaluate` accepts an `inputs` map keyed by fully-qualified input names, the form `test-poll` prints: `kanaryctl test-poll local_load > payload.json` gives a payload to edit and pass with `--payload-file payload.json`. Normal rule code should continue to use `ctx.value()`, `ctx.inputs()`, and related accessors.

## 8. More Features

### Keeping History (kanary.Buffer)

To publish values computed from recent samples, such as a 10-minute average or a trend, create a `kanary.Buffer` in `init()` (`self.buffer = kanary.Buffer(size=1024, max_age=3 * kanary.hour)`), add the raw values to it in `poll()` (`self.buffer.add(("pressure", value))`, the same items as `kanary.inputs()`), and return inputs computed from `self.buffer["name"]`, for example `self.buffer["pressure"].window(10 * kanary.minute).mean()`. It works in any source, including the helper classes (`self.buffer.add(super().poll())`). See `kanary new --show buffered`.

### Remote Kanary Nodes

You can read alerts from another Kanary node and mirror them as local rules (`kanary new -t remote`), and two nodes can watch each other (`kanary new -t peer`).

Remote alert import uses `origin_node_id` and `mirror_path` to avoid import loops.

### Mail Output With Mailpit

`kanary.MailOutput` is a short helper for SMTP output.
For local testing, Mailpit is much easier than a real SMTP server.

```python
@kanary.output(output_id="mail", include_tags=["getting-started"])
class MailAlert(kanary.MailOutput):
    smtp_host = "127.0.0.1"
    smtp_port = 1025
    use_starttls = False
    sender = "kanary@example.test"
    recipients = ["operator@example.test"]
    subject_prefix = "[KANARY getting-started]"

```

Start Mailpit with:

```

Each mail has a plain-text part and an HTML part with a colored header, the rule's message, and a table of state, severity, owner, tags, and the judged values. Override `subject(event)`, `body(event)`, or `html(event)` (return `None` for plain text only) to change it; `viewer_url` links the mail to the viewer.bash
docker run --rm -p 1025:1025 -p 8025:8025 axllent/mailpit
```

Then open:

```text
http://127.0.0.1:8025
```

### ACK And Silence

After you confirm an alert, you can acknowledge it with `ACK`.
If you want to suppress notifications temporarily, create a silence.

Both are available from the Web viewer and from `kanaryctl`.

```bash
kanaryctl --base-url http://127.0.0.1:8000 ack local_load.busy --operator operator_name --reason "investigating"
kanaryctl --base-url http://127.0.0.1:8000 silence-for --operator operator_name --minutes 10 --rule 'local_load.*' --reason "load test in progress"
```

Scheduled silences update `SILENCED` at their start and end times without waiting for the next Source poll. A boundary does not trigger another poll; it restores the latest normal Rule evaluation, including evaluations completed while the silence was active. Only rules that have not been evaluated since process startup wait for their first poll before their state can change.

### Generate a Plugin from a Template

`kanary new` writes a plugin file from a template. Each template is a working plugin that shows every option with comments, so it also serves as a reference. `kanary new --list` (or `kanary new --help`) prints the table of templates: the template name also decides whether a Source, Rule, or Output is created.

```bash
kanary new --list
kanary new -t source postgres.wide -o ./plugins/
kanary new -t range oil.temperature.high -o ./plugins/postgres_wide.py -a
kanary new -t followups oncall --stdout
kanary new --show ping
```

- The list is split into BASIC templates (the common starting points, one helper class and mostly settings: `command`, `ping`, `tcp`, `http-status`, `file`, `csv`, `http-json`, `prometheus`, `sql-wide`, `sql-long`, `http-push`, `mqtt`, `plugin-health`, `range`, `threshold`, `expected`, `stale`, `webhook`, `slack`, `mattermost`, `discord`, `ntfy`, `file-log`, `mail`, plus the plain `source` / `rule` / `output`) and ADVANCED templates (less common helpers, custom logic, or several features: `ssh`, `log-count`, `push`, `buffered`, `trend`, `spike`, `frozen`, `remote`, `rate`, `difference`, `k-of-n`, `aggregate`, `count`, `multi-source`, `command-output`, `followups`, `delayed`, `quiet-hours`, `oncall`).
- `--show TEMPLATE` prints a template without writing anything. [docs/templates.md](templates.md) shows every template on one page, with a table of contents.
- The template files themselves are in `src/kanary/templates/`.
- `-o` takes a file, or a directory ending in `/`. The default is `<plugin_id>.py` in the current directory. A PLUGIN_ID ending in `.py` names the file, and its stem becomes the id.
- An existing file is never overwritten silently: use `-a` to append (imports are merged) or `--force` to overwrite.

### Lint

Run lint before starting Kanary to catch definition mistakes early.

```bash
kanary lint ./examples
```

Lint checks things such as:

- missing or invalid references
- missing `owner`
- invalid `StaleRule.timeout`
- rules with no matching output

`lint ok` means the directory is loadable. Warnings do not stop execution, but should usually be reviewed before production use.

## Development Install

If you want to work from a source checkout while developing Kanary itself, use:

```bash
git clone https://github.com/mzks/kanary
cd kanary
uv sync
uv run python -m kanary ./examples
```

## 9. Next Documents

- [README.md](../README.md)
- [plugins.md](plugins.md)
- [operations.md](operations.md)
- [api.md](api.md)

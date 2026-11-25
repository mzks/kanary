"""HTTP helpers: HTTPJSONSource, WebhookOutput, and the chat and push outputs built on it."""

import json
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from ..constants import AlertState, Severity, coerce_severity
from ..models import AlertEvent, PollResult
from ..output import Output, event_record
from ..source import Source, inputs, no_data
from ..values import flatten, get_path, json_ready, to_number
from .notice import cut, describe, digest, summary

_USER_AGENT = "kanary"


class HTTPJSONSource(Source):
    """GET a JSON document and turn selected values into numeric inputs.

    fields maps input names to dotted paths ("data.sensors.0.value"); when
    empty, every numeric leaf becomes an input under its dotted name.
    Missing paths and non-numeric values are listed in the result metadata.
    Keep tokens out of the plugin file, for example in an environment variable:

        headers = {"Authorization": f"Bearer {os.environ.get('API_TOKEN', '')}"}
    """

    url: str | None = None
    headers: dict[str, str] = {}
    timeout: float = 5.0
    fields: dict[str, str] = {}

    def fetch_json(self) -> Any:
        if not self.url:
            raise ValueError("HTTPJSONSource.url is not set")
        request = Request(
            str(self.url),
            headers={"Accept": "application/json", "User-Agent": _USER_AGENT, **self.headers},
        )
        with urlopen(request, timeout=self.timeout) as response:
            return json.load(response)

    def select(self, document: Any) -> dict[str, Any]:
        """Return {input name: raw value}; override for custom documents."""
        if not self.fields:
            return flatten(document)
        return {name: get_path(document, path) for name, path in self.fields.items()}

    def poll(self) -> PollResult:
        selected = self.select(self.fetch_json())
        items, missing, texts = [], [], {}
        for name, value in selected.items():
            if value is None:
                missing.append(name)
                continue
            number = to_number(value)
            if number is None:
                texts[name] = value if isinstance(value, str) else json.dumps(value)
                continue
            items.append((name, number))
        metadata: dict[str, Any] = {"url": urlsplit(str(self.url))._replace(query="", fragment="").geturl()}
        if missing:
            metadata["missing"] = missing
        if texts:
            metadata["text"] = texts
        if not items:
            return no_data(reason="no numeric values in the response", metadata=metadata)
        return inputs(items, metadata=metadata)


class WebhookOutput(Output):
    """POST ``payload(event)`` as JSON to ``url``.

    A webhook URL is usually a secret: ``url = os.environ.get("WEBHOOK_URL")``,
    or kanary.load_json(..., filename="secrets.json") next to the plugin.
    Override payload() for the receiver's format; text() is a one-line summary
    that the chat outputs use.
    """

    url: str | None = None
    headers: dict[str, str] = {}
    timeout: float = 5.0

    def init(self) -> None:
        if not self.url:
            raise ValueError(f"{type(self).__name__}.url is not set")

    def payload(self, event: AlertEvent) -> dict[str, Any]:
        return event_record(event)

    def text(self, event: AlertEvent) -> str:
        """One line: "[ERROR] FIRING oil.temperature: value=95 out of range [10, 80]"."""
        return summary(event)

    def emit(self, event: AlertEvent) -> None:
        self.post_json(self.payload(event))

    def emit_summary(self, events: list[AlertEvent]) -> None:
        """Send several events as one message (QuietHours with release="summary")."""
        self.post_json(self.summary_payload(events))

    def summary_payload(self, events: list[AlertEvent]) -> dict[str, Any]:
        return {"events": [self.payload(event) for event in events]}

    def post_json(self, body: dict[str, Any], *, url: str | None = None, headers: dict[str, str] | None = None) -> None:
        """POST body as JSON to url (or the given one); raises on an HTTP error."""
        request = Request(
            str(url or self.url),
            data=json.dumps(json_ready(body), ensure_ascii=False, default=str).encode(),
            headers={"Content-Type": "application/json", "User-Agent": _USER_AGENT, **(headers or {}), **self.headers},
            method="POST",
        )
        # A finite timeout is essential: this output's queue waits while it hangs.
        try:
            with urlopen(request, timeout=self.timeout) as response:
                response.read()
        except HTTPError as exc:
            body = exc.read().decode(errors="replace")[:300]
            raise RuntimeError(f"webhook returned HTTP {exc.code}: {body}") from exc


class SlackOutput(WebhookOutput):
    """Slack incoming webhook (https://api.slack.com/messaging/webhooks).

    Each event is a message with a colored bar (green OK, grey silenced, else by
    severity), the rule's message, and fields: state, severity, since, owner,
    tags, ack, and the judged values. The one-line text() is what notifications
    and previews show. Set viewer_url to link the title to the KANARY viewer.
    """

    viewer_url: str | None = None

    def payload(self, event: AlertEvent) -> dict[str, Any]:
        notice = describe(event, viewer_url=self.viewer_url)
        title = _slack_escape(notice.headline)
        title = f"*<{notice.link}|{title}>*" if notice.link else f"*{title}*"
        if notice.message:
            title += "\n" + _slack_escape(notice.message)
        blocks: list[dict[str, Any]] = [{"type": "section", "text": {"type": "mrkdwn", "text": cut(title, 3000)}}]
        if notice.fields:
            blocks.append({
                "type": "section",
                "fields": [
                    {"type": "mrkdwn", "text": cut(f"*{label}*\n{_slack_escape(value)}", 2000)}
                    for label, value in notice.fields[:10]
                ],
            })
        blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": f"KANARY · {notice.time}"}]})
        return {"text": notice.text, "attachments": [{"color": notice.color_hex, "blocks": blocks}]}

    def summary_payload(self, events: list[AlertEvent]) -> dict[str, Any]:
        summary = digest(events, viewer_url=self.viewer_url)
        text = f"*{_slack_escape(summary.title)}*\n" + "\n".join(_slack_escape(line) for line in summary.lines())
        return {"text": summary.text, "attachments": [{"color": summary.color_hex, "blocks": [
            {"type": "section", "text": {"type": "mrkdwn", "text": cut(text, 3000)}},
        ]}]}


class MattermostOutput(WebhookOutput):
    """Mattermost incoming webhook, as a message attachment with a colored bar.

    Shows the same as SlackOutput. ``username`` and ``icon_url`` change the sender
    when the server allows overriding them; set viewer_url to link the title.
    """

    username: str | None = None
    icon_url: str | None = None
    viewer_url: str | None = None

    def payload(self, event: AlertEvent) -> dict[str, Any]:
        notice = describe(event, viewer_url=self.viewer_url)
        attachment: dict[str, Any] = {
            "fallback": notice.text,
            "color": notice.color_hex,
            "title": notice.headline,
            "text": notice.message,
            "fields": [{"short": "\n" not in value and len(value) <= 40, "title": label, "value": value} for label, value in notice.fields],
            "footer": f"KANARY · {notice.time}",
        }
        if notice.link:
            attachment["title_link"] = notice.link
        return self._sender({"attachments": [attachment]})

    def summary_payload(self, events: list[AlertEvent]) -> dict[str, Any]:
        summary = digest(events, viewer_url=self.viewer_url)
        attachment = {"fallback": summary.text, "color": summary.color_hex, "title": summary.title,
                      "text": "\n".join(summary.lines())}
        return self._sender({"attachments": [attachment]})

    def _sender(self, body: dict[str, Any]) -> dict[str, Any]:
        if self.username:
            body["username"] = self.username
        if self.icon_url:
            body["icon_url"] = self.icon_url
        return body


class DiscordOutput(WebhookOutput):
    """Discord channel webhook, as an embed with a colored bar.

    Shows the same as SlackOutput; Discord shows the time in each reader's own
    time zone. ``username`` changes the sender; set viewer_url to link the title.
    """

    username: str | None = None
    viewer_url: str | None = None

    def payload(self, event: AlertEvent) -> dict[str, Any]:
        notice = describe(event, viewer_url=self.viewer_url)
        embed: dict[str, Any] = {
            "title": cut(notice.headline, 256),
            "description": cut(notice.message, 4096),
            "color": notice.color,
            "fields": [
                {"name": cut(label, 256), "value": cut(value, 1024), "inline": "\n" not in value and len(value) <= 40}
                for label, value in notice.fields[:25]
            ],
            "footer": {"text": "KANARY"},
            "timestamp": event.occurred_at.isoformat(),
        }
        if notice.link:
            embed["url"] = notice.link
        return self._sender({"embeds": [embed]})

    def summary_payload(self, events: list[AlertEvent]) -> dict[str, Any]:
        summary = digest(events, viewer_url=self.viewer_url)
        embed = {"title": cut(summary.title, 256), "description": cut("\n".join(summary.lines()), 4096),
                 "color": summary.color, "footer": {"text": "KANARY"}}
        return self._sender({"embeds": [embed]})

    def _sender(self, body: dict[str, Any]) -> dict[str, Any]:
        if self.username:
            body["username"] = self.username
        return body


_NTFY_PRIORITY_NAMES = {"min": 1, "low": 2, "default": 3, "high": 4, "max": 5, "urgent": 5}
# What the phone does (Android): 5 long vibration bursts and a pop-over, 4 a long
# burst and a pop-over, 3 the usual sound, 2 silent in the drawer, 1 silent and folded.
_NTFY_DEFAULT_PRIORITIES = {
    "CRITICAL": 5, "ERROR": 4, "WARN": 3, "INFO": 2,
    "OK": 2, "ACKED": 2, "SILENCED": 2, "SUPPRESSED": 2,
}
_NTFY_STATES = ("OK", "ACKED", "SILENCED", "SUPPRESSED")
_NTFY_MESSAGE_BYTES = 4096  # a longer message becomes an attachment file


class NtfyOutput(WebhookOutput):
    """Push alerts to phones through ntfy (https://ntfy.sh, or a server of your own).

    ``url`` is the topic's address as the ntfy app shows it: "https://ntfy.sh/<topic>".
    On the public server anyone who knows the topic can read and post to it, so
    treat the URL as a secret, like a webhook URL: ``url = os.environ.get("NTFY_URL")``.
    ``topic`` may be set apart instead (url is then the server). ``token`` is an
    access token for a server with access control.

    The priority decides how the phone alerts. It comes from the severity:
    CRITICAL 5 (urgent), ERROR 4 (high), WARN 3 (default), INFO 2 (low); OK, ACKED,
    and silenced or suppressed events get 2, which does not sound. ``priorities``
    changes some of them, e.g. {"WARN": "high", "OK": 1}; override priority(event)
    for anything else. Set viewer_url to open the viewer when the notification is tapped.
    """

    topic: str | None = None
    token: str | None = None
    priorities: dict[Any, Any] = {}
    viewer_url: str | None = None

    def init(self) -> None:
        super().init()
        self.target()
        self.priority_table()

    def target(self) -> tuple[str, str]:
        """(server URL, topic) from url and topic."""
        parts = urlsplit(str(self.url))._replace(fragment="")
        if self.topic:
            return parts._replace(path=parts.path.rstrip("/") + "/").geturl(), str(self.topic)
        path, _, topic = parts.path.rstrip("/").rpartition("/")
        if not topic:
            raise ValueError(f"{type(self).__name__}.url has no topic: use https://ntfy.sh/<topic>, or set topic")
        return parts._replace(path=path + "/").geturl(), topic

    def priority_table(self) -> dict[str, int]:
        """{"CRITICAL": 5, ..., "OK": 2}: the defaults with ``priorities`` applied."""
        table = dict(_NTFY_DEFAULT_PRIORITIES)
        for key, value in self.priorities.items():
            name = _ntfy_key(key, type(self).__name__)
            table[name] = _ntfy_priority(value, f"{type(self).__name__}.priorities[{name}]")
        return table

    def priority(self, event: AlertEvent) -> int:
        """1 to 5: by severity while firing, else by state."""
        table = self.priority_table()
        if event.current_state == AlertState.FIRING:
            try:
                return table[Severity(event.effective_severity).name]
            except ValueError:
                return table["ERROR"]
        return table[event.current_state.value]

    def payload(self, event: AlertEvent) -> dict[str, Any]:
        notice = describe(event, viewer_url=self.viewer_url)
        lines = [notice.message] if notice.message else []
        lines += [f"{label}: {value}" for label, value in notice.fields]
        return self.message(notice.headline, "\n".join(lines), self.priority(event), notice.link)

    def summary_payload(self, events: list[AlertEvent]) -> dict[str, Any]:
        summary = digest(events, viewer_url=self.viewer_url)
        newest = {event.rule_id: event for event in events}
        priority = max(self.priority(event) for event in newest.values())
        return self.message(summary.title, "\n".join(summary.lines()), priority, self.viewer_url)

    def message(self, title: str, text: str, priority: int, click: str | None = None) -> dict[str, Any]:
        """The JSON ntfy publishes (https://docs.ntfy.sh/publish/#publish-as-json)."""
        body: dict[str, Any] = {
            "topic": self.target()[1],
            "title": cut(title, 250),
            "message": _cut_bytes(text, _NTFY_MESSAGE_BYTES),
            "priority": priority,
        }
        if click:
            body["click"] = click
        return body

    def post_json(self, body: dict[str, Any], *, url: str | None = None, headers: dict[str, str] | None = None) -> None:
        """POST to the server root, as ntfy takes JSON; the topic is in the body."""
        auth = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        super().post_json(body, url=url or self.target()[0], headers={**auth, **(headers or {})})


def _ntfy_key(key: Any, owner: str) -> str:
    if isinstance(key, str) and key.strip().upper() in _NTFY_STATES:
        return key.strip().upper()
    if isinstance(key, AlertState) and key.value in _NTFY_STATES:
        return key.value
    try:
        return coerce_severity(key).name
    except (TypeError, ValueError):
        raise ValueError(
            f"{owner}.priorities: unknown key {key!r}: use a severity (INFO, WARN, ERROR, CRITICAL) "
            "or a state (OK, ACKED, SILENCED, SUPPRESSED)"
        ) from None


def _ntfy_priority(value: Any, setting: str) -> int:
    if isinstance(value, str):
        text = value.strip().lower()
        if text in _NTFY_PRIORITY_NAMES:
            return _NTFY_PRIORITY_NAMES[text]
        value = int(text) if text.isdigit() else value
    if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 5:
        return value
    raise ValueError(f"{setting}: {value!r} is not a priority: use 1 to 5, or min, low, default, high, max (urgent)")


def _cut_bytes(text: str, limit: int) -> str:
    data = text.encode()
    if len(data) <= limit:
        return text
    return data[: limit - len("…".encode())].decode(errors="ignore") + "…"


def _slack_escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


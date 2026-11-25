# kanary-template: ntfy
# kind: output
# level: basic
# summary: Push alerts to phones through ntfy; the severity sets how the phone alerts (NtfyOutput).
# summary-ja: ntfy で携帯に alert を push する。severity で携帯の鳴り方が変わる (NtfyOutput)。
import os

import kanary


@kanary.output(
    output_id="template.ntfy",
    minimum_severity=kanary.WARN,
    # include_tags=["detector"],
)
class TemplateNtfy(kanary.NtfyOutput):
    description = "TODO: who subscribes to this topic."

    timeout = 5.0
    max_retry = 2

    # The topic's address as the ntfy app shows it: "https://ntfy.sh/<topic>", or a
    # server of your own. On the public ntfy.sh anyone who knows the topic can read and
    # post to it: pick a long random topic and keep the URL out of this file, like a
    # webhook URL. Here it comes from an environment variable; without it url stays
    # None and this output fails its init() with "url is not set". The alert messages
    # (host names, values) pass through that server.
    url = os.environ.get("NTFY_URL")  # TODO
    # Or from a JSON file next to this one (chmod 600, not in git), read when this
    # file is loaded: {"ntfy_url": "https://ntfy.sh/kanary-8f3c..."}
    # url = kanary.load_json("ntfy_url", filename="secrets.json")

    # An access token, for a server with access control:
    # token = os.environ.get("NTFY_TOKEN")

    # The priority decides how the phone alerts. The defaults: CRITICAL 5 (urgent),
    # ERROR 4 (high), WARN 3 (default), INFO 2 (low); OK, ACKED, and silenced or
    # suppressed events 2, which does not sound. Change some of them with 1 to 5 or
    # the names min, low, default, high, max (urgent):
    # priorities = {"WARN": "high", "OK": 1}

    # Open the viewer when the notification is tapped (the phone must reach it):
    # viewer_url = "http://kanary.example.org:8000/"

    # To change it, override payload(); kanary.describe(event) gives the parts. For
    # example, ntfy's own fields (https://docs.ntfy.sh/publish/#publish-as-json):
    # def payload(self, event):
    #     body = super().payload(event)
    #     body["tags"] = ["kanary"]
    #     return body

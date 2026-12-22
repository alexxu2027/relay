"""Files an AI app hands to a tool as a temporary link (ChatGPT's "file params", ADR 0031).

Relay has to download the link itself, and the link comes from outside, so it could point
anywhere, including this machine. Only the AI app's own file hosts are accepted, only over
https on the usual port, redirects are not followed, and the size is limited while reading."""

from __future__ import annotations

import logging
import time
from urllib.parse import urlsplit

import httpx

from .errors import Invalid, TooLarge

log = logging.getLogger("relay.attachments")
SECONDS = 30  # without any data
TOTAL_SECONDS = 120  # for the whole file, so a trickle can't hold a worker for hours


def allowed(url: str, hosts: tuple[str, ...]) -> bool:
    try:
        u = urlsplit(url)
        host, port = (u.hostname or "").lower(), u.port
    except ValueError:
        return False
    if u.scheme != "https" or port not in (None, 443) or u.username or u.password or "\\" in url:
        return False
    return any(host == h or host.endswith("." + h) for h in hosts)


def fetch(url: str, hosts: tuple[str, ...], limit: int, transport: httpx.BaseTransport | None = None) -> bytes:
    if not allowed(url, hosts):
        try:
            host = (urlsplit(url).hostname or "")[:100]
        except ValueError:
            host = ""
        log.warning("refused an attachment from host %r", host)
        raise Invalid(f"Relay doesn't take files from this address ({host or 'not a web address'}). Nothing was saved. "
                      "Ask the user to upload the file on the Relay page instead.")
    out, give_up = bytearray(), time.monotonic() + TOTAL_SECONDS
    try:
        # trust_env off: no proxies or saved sign-ins from this machine.
        with httpx.Client(timeout=SECONDS, follow_redirects=False, trust_env=False, transport=transport) as c, c.stream("GET", url) as r:
            if r.status_code != 200:
                raise Invalid(f"The file couldn't be downloaded (answer {r.status_code}). The link may have expired: attach the file again.")
            for chunk in r.iter_bytes():
                out.extend(chunk)
                if time.monotonic() > give_up:
                    raise Invalid("The file took too long to download. Nothing was saved. Attach it again, or upload it on the Relay page.")
                if len(out) > limit:
                    raise TooLarge(f"This file is over the {limit // 2**20} MB limit. Nothing was saved.")
    except httpx.HTTPError as exc:
        log.warning("attachment download failed: %s", type(exc).__name__)
        raise Invalid("The file couldn't be downloaded. Nothing was saved. Attach it again, or upload it on the Relay page.") from exc
    return bytes(out)

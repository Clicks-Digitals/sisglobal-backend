"""Sends the CMS's email (form notifications, invitations) through Microsoft 365.

Microsoft 365 turns off password sign-in for SMTP, so mail goes out through the
Microsoft Graph API instead, signed in as an app registered in Azure with the
Mail.Send application permission. Turn it on with:

    EMAIL_BACKEND=apps.api.mail.GraphEmailBackend
    MS_GRAPH_TENANT_ID=...      Directory (tenant) ID
    MS_GRAPH_CLIENT_ID=...      Application (client) ID
    MS_GRAPH_CLIENT_SECRET=...  The client secret's Value (not its ID)
    DEFAULT_FROM_EMAIL=SIS Global <info@sisglobal.net>

The mailbox in DEFAULT_FROM_EMAIL is the one the mail is sent from.
"""

import base64
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from email.utils import getaddresses, parseaddr

from django.conf import settings
from django.core.mail.backends.base import BaseEmailBackend

GRAPH = "https://graph.microsoft.com/v1.0"

_token = {"value": "", "expires": 0.0}
_token_lock = threading.Lock()


class GraphError(Exception):
    pass


def _request(url: str, *, data: bytes, headers: dict, timeout: int) -> bytes:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers, method="POST"), timeout=timeout) as response:
            return response.read()
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", "replace")[:500]
        raise GraphError(f"Microsoft answered {error.code}: {detail}") from error


def access_token() -> str:
    """An app token for Microsoft Graph, kept until shortly before it expires."""
    with _token_lock:
        if _token["value"] and _token["expires"] > time.time() + 60:
            return _token["value"]
        body = urllib.parse.urlencode(
            {
                "client_id": settings.MS_GRAPH_CLIENT_ID,
                "client_secret": settings.MS_GRAPH_CLIENT_SECRET,
                "scope": "https://graph.microsoft.com/.default",
                "grant_type": "client_credentials",
            }
        ).encode()
        raw = _request(
            f"https://login.microsoftonline.com/{settings.MS_GRAPH_TENANT_ID}/oauth2/v2.0/token",
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            timeout=settings.EMAIL_TIMEOUT,
        )
        answer = json.loads(raw)
        _token["value"] = answer["access_token"]
        _token["expires"] = time.time() + int(answer.get("expires_in", 3600))
        return _token["value"]


def _recipients(addresses) -> list[dict]:
    return [{"emailAddress": {"address": address, **({"name": name} if name else {})}} for name, address in getaddresses(addresses or []) if address]


def _graph_message(message) -> tuple[str, dict]:
    sender = parseaddr(message.from_email or settings.DEFAULT_FROM_EMAIL)[1]
    content_type, content = "Text", message.body
    for alternative, mimetype in getattr(message, "alternatives", []) or []:
        if mimetype == "text/html":
            content_type, content = "HTML", alternative
    attachments = []
    for attachment in message.attachments:
        if isinstance(attachment, tuple):
            name, data, mimetype = attachment
            if isinstance(data, str):
                data = data.encode()
            attachments.append(
                {
                    "@odata.type": "#microsoft.graph.fileAttachment",
                    "name": name or "attachment",
                    "contentType": mimetype or "application/octet-stream",
                    "contentBytes": base64.b64encode(data).decode(),
                }
            )
    body = {
        "message": {
            "subject": message.subject,
            "body": {"contentType": content_type, "content": content},
            "toRecipients": _recipients(message.to),
            "ccRecipients": _recipients(message.cc),
            "bccRecipients": _recipients(message.bcc),
            "replyTo": _recipients(message.reply_to),
            "attachments": attachments,
        },
        "saveToSentItems": True,
    }
    return sender, body


class GraphEmailBackend(BaseEmailBackend):
    def send_messages(self, email_messages) -> int:
        sent = 0
        for message in email_messages:
            if not message.recipients():
                continue
            try:
                sender, body = _graph_message(message)
                _request(
                    f"{GRAPH}/users/{urllib.parse.quote(sender)}/sendMail",
                    data=json.dumps(body).encode(),
                    headers={"Authorization": f"Bearer {access_token()}", "Content-Type": "application/json"},
                    timeout=settings.EMAIL_TIMEOUT,
                )
                sent += 1
            except Exception:
                if not self.fail_silently:
                    raise
        return sent

"""nightdesk.inbox — sandboxed Maildir-style inbox (stdlib only).

Reads .eml files from a local directory. Never touches the network.

Design notes
------------
* Email content is untrusted DATA, never instructions. This module only
  parses and exposes text; it never executes, evaluates, or follows
  anything found in a message body, header, or attachment.
* Attachments: filenames are recorded only. Attachment *content* is kept
  OUT of ``Message.body`` so a hostile payload smuggled in a file cannot
  masquerade as the message text. The one exception: for ``.txt``
  attachments the decoded text is exposed separately as
  ``Message.attachment_text`` (joined, one entry per .txt part) so the
  injection firewall can still scan it — explicitly, as a quarantined
  field, never merged into the body the model reads as the message.
* Parsing is deliberately forgiving: a broken or incomplete message never
  raises. Missing ``From``/``Subject`` fall back to ``""`` / ``"unknown"``,
  a missing or undecodable body falls back to ``""``.

Contracts implemented (see ~/workspace/agentware/BUILD_CONTRACTS.md):
``Message`` dataclass, ``Mailbox`` (list_unprocessed / mark_processed /
is_processed), ``Outbox`` (send_reply -> Path, writes ``re-<id>.eml``).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from email import policy as email_policy
from email.parser import BytesParser
from email.utils import getaddresses
from pathlib import Path


@dataclass
class Message:
    """One parsed message from the sandboxed inbox."""

    id: str  # filename stem, e.g. "001"
    sender: str  # "" if missing/broken
    recipients: list[str] = field(default_factory=list)
    subject: str = "unknown"  # "unknown" if missing/broken
    date: str | None = None  # raw Date header, or None
    body: str = ""  # plain-text body, "" if missing
    headers: dict = field(default_factory=dict)
    raw_path: str = ""
    has_attachment: bool = False
    attachment_names: list[str] = field(default_factory=list)
    # Decoded text of .txt attachments ONLY (see module docstring).
    # Never merged into body; the firewall scans this field separately.
    attachment_text: str = ""


def _decode_part(part) -> str:
    """Best-effort decode of a single MIME part to text."""
    try:
        payload = part.get_payload(decode=True)
    except Exception:
        payload = None
    if payload is None:
        try:
            payload = part.get_payload()
        except Exception:
            return ""
        if not isinstance(payload, str):
            return ""
        return payload
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except Exception:
        return payload.decode("utf-8", errors="replace")


def _extract_body(msg) -> tuple[str, list[str], str]:
    """Walk MIME parts; return (plain-text body, attachment names, .txt text).

    Prefers text/plain parts for the body. text/html parts are only used
    as a last resort (their tags are stripped crudely) so that a message
    with no plain-text part still yields something readable. Attachment
    content never enters the body.
    """
    body_parts: list[str] = []
    html_parts: list[str] = []
    attachment_names: list[str] = []
    txt_texts: list[str] = []

    for part in msg.walk():
        if part.is_multipart():
            continue
        content_type = (part.get_content_type() or "").lower()
        filename = part.get_filename()
        disposition = str(part.get("Content-Disposition") or "").lower()
        is_attachment = filename is not None or "attachment" in disposition

        if is_attachment:
            if filename:
                attachment_names.append(filename)
            # .txt attachments: expose text separately for firewall scanning.
            if filename and filename.lower().endswith(".txt"):
                txt_texts.append(_decode_part(part))
            continue

        if content_type == "text/plain":
            body_parts.append(_decode_part(part))
        elif content_type == "text/html":
            html_parts.append(_decode_part(part))
        # Anything else (images, application/*, ...) is ignored entirely.

    if body_parts:
        body = "\n".join(p for p in body_parts if p).strip()
        return body, attachment_names, "\n".join(txt_texts).strip()

    if html_parts:
        # Crude tag strip — good enough for a plain-text fallback view.
        import re

        text = "\n".join(html_parts)
        text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", text)
        text = re.sub(r"(?is)<[^>]+>", " ", text)
        import html as html_mod

        text = html_mod.unescape(text)
        text = re.sub(r"[ \t]+", " ", text)
        text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
        return text, attachment_names, "\n".join(txt_texts).strip()

    return "", attachment_names, "\n".join(txt_texts).strip()


def parse_message(path: str | Path) -> Message:
    """Parse one .eml file. Never raises on a bad message."""
    path = Path(path)
    msg_id = path.stem
    try:
        raw = path.read_bytes()
    except OSError:
        return Message(id=msg_id, sender="", subject="unknown", raw_path=str(path))
    try:
        msg = BytesParser(policy=email_policy.default).parsebytes(raw)
    except Exception:
        # Unparseable bytes: still return a usable Message shell.
        return Message(id=msg_id, sender="", subject="unknown", raw_path=str(path))

    headers: dict = {}
    try:
        for key, value in msg.items():
            headers[key] = str(value)
    except Exception:
        pass

    sender = ""
    try:
        from_header = headers.get("From", "")
        addrs = getaddresses([from_header])
        if addrs and addrs[0][1]:
            sender = addrs[0][1].strip()
    except Exception:
        sender = ""

    subject = headers.get("Subject") or ""
    subject = subject.strip()
    if not subject:
        subject = "unknown"

    recipients: list[str] = []
    try:
        for field_name in ("To", "Cc"):
            value = headers.get(field_name)
            if value:
                recipients.extend(
                    addr for _, addr in getaddresses([value]) if addr
                )
    except Exception:
        pass

    date = headers.get("Date") or None

    try:
        body, attachment_names, attachment_text = _extract_body(msg)
    except Exception:
        body, attachment_names, attachment_text = "", [], ""

    return Message(
        id=msg_id,
        sender=sender,
        recipients=recipients,
        subject=subject,
        date=date,
        body=body,
        headers=headers,
        raw_path=str(path),
        has_attachment=bool(attachment_names),
        attachment_names=attachment_names,
        attachment_text=attachment_text,
    )


class Mailbox:
    """Sandboxed inbox: a directory of .eml files."""

    def __init__(self, inbox_dir: str | Path):
        self.inbox_dir = Path(inbox_dir)

    def list_unprocessed(self) -> list[Message]:
        """All unprocessed messages, sorted by filename. Never raises."""
        messages: list[Message] = []
        if not self.inbox_dir.is_dir():
            return messages
        for path in sorted(self.inbox_dir.glob("*.eml")):
            if self.is_processed_path(path):
                continue
            messages.append(parse_message(path))
        return messages

    def processed_marker(self, msg: Message) -> Path:
        return self.inbox_dir / f"{msg.id}.processed"

    def is_processed(self, msg: Message) -> bool:
        return self.processed_marker(msg).exists()

    def is_processed_path(self, path: Path) -> bool:
        return (self.inbox_dir / f"{path.stem}.processed").exists()

    def mark_processed(self, msg: Message) -> Path:
        """Write the ``<id>.processed`` sidecar (idempotent)."""
        marker = self.processed_marker(msg)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("processed\n", encoding="utf-8")
        return marker


class Outbox:
    """Sandboxed outbox: replies are written as .eml files, never sent."""

    def __init__(self, outbox_dir: str | Path):
        self.outbox_dir = Path(outbox_dir)

    def send_reply(self, original: Message, body: str) -> Path:
        """Write ``re-<id>.eml`` with To/Subject headers. Returns its path."""
        self.outbox_dir.mkdir(parents=True, exist_ok=True)
        path = self.outbox_dir / f"re-{original.id}.eml"
        subject = original.subject
        reply_subject = subject if subject.lower().startswith("re:") else f"Re: {subject}"
        lines = [
            f"To: {original.sender}",
            f"Subject: {reply_subject}",
            f"In-Reply-To: {original.id}",
            "Content-Type: text/plain; charset=utf-8",
            "",
            body,
        ]
        path.write_text("\n".join(lines), encoding="utf-8")
        return path

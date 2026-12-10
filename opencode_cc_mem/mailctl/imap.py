"""Read-only IMAP operations for mailctl.

The module deliberately has no SMTP client and no IMAP write command:
no STORE, COPY, MOVE, EXPUNGE or APPEND. Drafts are local files.
"""

from __future__ import annotations

import imaplib
import re
import ssl
from datetime import datetime
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from pathlib import Path
from typing import Any

from .config import password_for
from .text import message_text


class MailError(RuntimeError):
    """An IMAP or message problem the user can fix."""


def connect(account_name: str, account: dict[str, Any]) -> imaplib.IMAP4_SSL:
    host = str(account.get("host") or "").strip()
    user = str(account.get("user") or "").strip()
    if not host or not user:
        raise MailError(f"account {account_name!r} needs 'host' and 'user'")
    try:
        port = int(account.get("port", 993))
    except (TypeError, ValueError) as exc:
        raise MailError(f"account {account_name!r}: invalid port") from exc
    security = str(account.get("security") or "ssl").strip().lower()
    ca_file = account.get("ca_file")
    try:
        context = ssl.create_default_context(cafile=ca_file or None)
    except (OSError, ssl.SSLError) as exc:
        raise MailError(f"account {account_name!r}: cannot load ca_file: {exc}") from exc
    try:
        if security == "starttls":
            conn = imaplib.IMAP4(host, port)
            conn.starttls(ssl_context=context)
        elif security == "ssl":
            conn = imaplib.IMAP4_SSL(host, port, ssl_context=context)
        else:
            raise MailError(
                f"account {account_name!r}: security must be 'ssl' or 'starttls'"
            )
    except (OSError, ssl.SSLError, imaplib.IMAP4.error) as exc:
        raise MailError(f"cannot connect to {host}:{port}: {exc}") from exc
    try:
        conn.login(user, password_for(account_name, account))
    except imaplib.IMAP4.error as exc:
        try:
            conn.logout()
        except Exception:
            pass
        raise MailError(f"login failed for {account_name}: {exc}") from exc
    return conn


def _select(conn: imaplib.IMAP4_SSL, mailbox: str) -> None:
    # readonly=True sends EXAMINE, not SELECT.
    typ, data = conn.select(mailbox, readonly=True)
    if typ != "OK":
        detail = data[0].decode("utf-8", "replace") if data and data[0] else "unknown"
        raise MailError(f"cannot open mailbox {mailbox!r}: {detail}")


def _fetch_bytes(conn: imaplib.IMAP4_SSL, uid: bytes, what: str) -> bytes:
    typ, data = conn.uid("fetch", uid, what)
    if typ != "OK":
        raise MailError(f"fetch failed for uid {uid!r}")
    for item in data or []:
        if (isinstance(item, tuple) and len(item) >= 2
                and isinstance(item[1], (bytes, bytearray))):
            return bytes(item[1])
    raise MailError(f"empty fetch for uid {uid!r}")


def _header(conn: imaplib.IMAP4_SSL, uid: bytes) -> dict[str, str]:
    raw = _fetch_bytes(
        conn, uid, "(BODY.PEEK[HEADER.FIELDS (FROM TO SUBJECT DATE MESSAGE-ID)])"
    )
    message = BytesParser(policy=policy.default).parsebytes(raw + b"\r\n")
    return {
        "uid": uid.decode("ascii", "replace") if isinstance(uid, bytes) else str(uid),
        "from": str(message.get("From", "")),
        "to": str(message.get("To", "")),
        "subject": str(message.get("Subject", "")),
        "date": str(message.get("Date", "")),
    }


def _search_uids(conn: imaplib.IMAP4_SSL, criterion: str) -> list[bytes]:
    typ, data = conn.uid("search", None, criterion)
    if typ != "OK":
        raise MailError(f"search failed: {criterion}")
    if not data or not data[0]:
        return []
    return list(data[0].split())


def list_messages(
    account_name: str,
    account: dict[str, Any],
    mailbox: str = "INBOX",
    limit: int = 20,
) -> list[dict[str, str]]:
    limit = max(1, min(int(limit), 200))
    conn = connect(account_name, account)
    try:
        _select(conn, mailbox)
        uids = _search_uids(conn, "ALL")
        selected = uids[-limit:]
        return [_header(conn, uid) for uid in reversed(selected)]
    finally:
        try:
            conn.logout()
        except Exception:
            pass


def search_messages(
    account_name: str,
    account: dict[str, Any],
    query: str,
    mailbox: str = "INBOX",
    limit: int = 20,
) -> list[dict[str, str]]:
    escaped = query.replace("\\", "\\\\").replace('"', '\\"')
    criterion = f'TEXT "{escaped}"'
    limit = max(1, min(int(limit), 200))
    conn = connect(account_name, account)
    try:
        _select(conn, mailbox)
        uids = _search_uids(conn, criterion)
        selected = uids[-limit:]
        return [_header(conn, uid) for uid in reversed(selected)]
    finally:
        try:
            conn.logout()
        except Exception:
            pass


def read_message(
    account_name: str,
    account: dict[str, Any],
    uid: str,
    mailbox: str = "INBOX",
) -> dict[str, str]:
    conn = connect(account_name, account)
    try:
        _select(conn, mailbox)
        raw = _fetch_bytes(conn, str(uid).encode("ascii"), "(BODY.PEEK[])")
        message = BytesParser(policy=policy.default).parsebytes(raw)
        return {
            "uid": str(uid),
            "from": str(message.get("From", "")),
            "to": str(message.get("To", "")),
            "subject": str(message.get("Subject", "")),
            "date": str(message.get("Date", "")),
            "message_id": str(message.get("Message-ID", "")),
            "references": str(message.get("References", "")),
            "body": message_text(message),
        }
    finally:
        try:
            conn.logout()
        except Exception:
            pass


def build_draft(
    original: dict[str, str],
    account: dict[str, Any],
    body: str,
    to: str | None = None,
    subject: str | None = None,
) -> EmailMessage:
    sender = str(account.get("user") or "")
    recipient = to or original.get("reply_to") or original.get("from", "")
    topic = subject or original.get("subject", "")
    if topic and not topic.lower().startswith("re:"):
        topic = f"Re: {topic}"
    message = EmailMessage()
    if sender:
        message["From"] = sender
    if recipient:
        message["To"] = recipient
    if topic:
        message["Subject"] = topic
    message_id = original.get("message_id", "")
    if message_id:
        message["In-Reply-To"] = message_id
        refs = original.get("references", "")
        message["References"] = f"{refs} {message_id}".strip() if refs else message_id
    message.set_content(body)
    return message


def save_draft(message: EmailMessage, out_dir: Path, uid: str) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    subject = str(message.get("Subject", "draft"))
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", subject).strip("-")[:40] or "draft"
    name = f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uid}-{slug}.eml"
    path = out_dir / name
    path.write_bytes(message.as_bytes(policy=policy.default))
    return path

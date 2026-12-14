"""mailctl: config, text, draft building, and the read-only boundary."""

from __future__ import annotations

import json
import sys
from email.message import EmailMessage
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from mailctl import config as mconfig  # noqa: E402
from mailctl import imap as mimap  # noqa: E402
from mailctl import text as mtext  # noqa: E402


def _config(tmp_path: Path, **extra) -> tuple[Path, dict]:
    account = {
        "host": "imap.example.edu",
        "port": 993,
        "user": "me@example.edu",
        "password_env": "MAIL_PW",
    }
    account.update(extra)
    path = tmp_path / "mail.json"
    path.write_text(json.dumps({
        "default_account": "gmail",
        "accounts": {"gmail": account},
    }))
    return path, account


def test_config_resolves_and_env_password(tmp_path, monkeypatch):
    path, account = _config(tmp_path)
    cfg = mconfig.load_config(str(path))
    name, resolved = mconfig.resolve_account(cfg, None)
    assert name == "gmail"
    monkeypatch.setenv("MAIL_PW", "secret")
    assert mconfig.password_for(name, resolved) == "secret"


def test_missing_config_has_clear_error(tmp_path):
    with pytest.raises(mconfig.ConfigError) as exc:
        mconfig.load_config(str(tmp_path / "missing.json"))
    assert "mail.json.example" in str(exc.value)


def test_html_to_text_drops_scripts_and_tags():
    out = mtext.html_to_text("<p>Hello <b>world</b></p><script>x()</script>")
    assert "Hello world" in out
    assert "x()" not in out


def test_message_text_prefers_plain_and_skips_attachments():
    msg = EmailMessage()
    msg["Subject"] = "Hi"
    msg.set_content("plain body")
    msg.add_alternative("<p>html body</p>", subtype="html")
    msg.add_attachment(
        b"data", maintype="application", subtype="octet-stream", filename="a.bin"
    )
    out = mtext.message_text(msg)
    assert "plain body" in out
    assert "html body" not in out
    assert "data" not in out


def test_build_draft_sets_thread_headers():
    original = {
        "from": "Sender <s@example.com>",
        "subject": "Question",
        "message_id": "<abc@example.com>",
        "references": "<root@example.com>",
    }
    draft = mimap.build_draft(original, {"user": "me@example.edu"}, "Reply body")
    assert draft["To"] == "Sender <s@example.com>"
    assert draft["Subject"] == "Re: Question"
    assert draft["In-Reply-To"] == "<abc@example.com>"
    assert "<root@example.com>" in draft["References"]


def test_save_draft_writes_eml(tmp_path):
    draft = EmailMessage()
    draft["To"] = "a@b"
    draft["Subject"] = "Re: x"
    draft.set_content("body")
    path = mimap.save_draft(draft, tmp_path, "42")
    assert path.exists() and path.suffix == ".eml"
    assert "body" in path.read_text()


def test_fake_imap_list_returns_newest_first(monkeypatch):
    raw = b"From: A <a@b>\r\nTo: me@c\r\nSubject: Hello\r\nDate: today\r\n\r\n"

    class Fake:
        def __init__(self, host, port, ssl_context=None):
            pass

        def login(self, user, password):
            return ("OK", [b""])

        def select(self, mailbox, readonly=False):
            assert readonly is True
            return ("OK", [b"1"])

        def uid(self, command, *args):
            if command == "search":
                return ("OK", [b"1 2"])
            return ("OK", [(b"1 (BODY[HEADER.FIELDS ...] {10}", raw), b")"])

        def logout(self):
            return ("BYE", [b""])

    monkeypatch.setattr(mimap.imaplib, "IMAP4_SSL", Fake)
    monkeypatch.setattr(mimap, "password_for", lambda *args: "x")
    rows = mimap.list_messages("gmail", {"host": "h", "user": "u"}, "INBOX", 2)
    assert [row["uid"] for row in rows] == ["2", "1"]
    assert rows[0]["subject"] == "Hello"


def test_no_send_or_write_calls():
    root = Path(__file__).resolve().parents[1] / "mailctl"
    everything = "\n".join(path.read_text() for path in root.glob("*.py"))
    for forbidden in ("smtplib", "sendmail"):
        assert forbidden not in everything, forbidden
    # Only the IMAP path is checked for write methods: text.py uses list.append.
    wire = "\n".join(
        (root / name).read_text() for name in ("imap.py", "cli.py")
    )
    for forbidden in (
        ".store(",
        ".copy(",
        ".move(",
        ".expunge(",
        ".append(",
    ):
        assert forbidden not in wire, forbidden

"""Command line for mailctl."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .config import ConfigError, load_config, resolve_account
from .imap import (
    MailError,
    build_draft,
    list_messages,
    read_message,
    save_draft,
    search_messages,
)

DRAFTS_DIR = Path(__file__).resolve().parents[1] / "projects" / "mail" / "drafts"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mailctl",
        description="Read-only IMAP mail for Magnolia. Drafts only; no send, delete or move.",
    )
    parser.add_argument("--config", default=None, help="path to mail.json")
    sub = parser.add_subparsers(dest="command", required=True)

    accounts = sub.add_parser("accounts", help="list configured accounts")
    accounts.add_argument("--json", action="store_true")

    listing = sub.add_parser("list", help="list recent messages")
    listing.add_argument("--account")
    listing.add_argument("--mailbox", default="INBOX")
    listing.add_argument("--limit", type=int, default=20)
    listing.add_argument("--json", action="store_true")

    read = sub.add_parser("read", help="read one message as plain text")
    read.add_argument("--account")
    read.add_argument("--uid", required=True)
    read.add_argument("--mailbox", default="INBOX")
    read.add_argument("--json", action="store_true")

    search = sub.add_parser("search", help="search headers and body")
    search.add_argument("--account")
    search.add_argument("--query", required=True)
    search.add_argument("--mailbox", default="INBOX")
    search.add_argument("--limit", type=int, default=20)
    search.add_argument("--json", action="store_true")

    draft = sub.add_parser("draft", help="write a local .eml draft; never sends")
    draft.add_argument("--account")
    draft.add_argument("--uid", required=True)
    draft.add_argument("--mailbox", default="INBOX")
    draft.add_argument("--body-file", required=True, help="path, or - for stdin")
    draft.add_argument("--to")
    draft.add_argument("--subject")
    draft.add_argument("--out-dir", default=str(DRAFTS_DIR))

    return parser


def _body(path: str) -> str:
    if path == "-":
        return sys.stdin.read()
    return Path(path).expanduser().read_text(encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        config = load_config(args.config)
        if args.command == "accounts":
            print(json.dumps({
                "accounts": sorted(config["accounts"]),
                "default": config.get("default_account"),
            }, indent=2))
            return 0

        name, account = resolve_account(config, getattr(args, "account", None))

        if args.command == "list":
            messages = list_messages(name, account, args.mailbox, args.limit)
            print(json.dumps({
                "account": name, "mailbox": args.mailbox, "messages": messages,
            }, indent=2))
        elif args.command == "search":
            messages = search_messages(
                name, account, args.query, args.mailbox, args.limit
            )
            print(json.dumps({
                "account": name, "mailbox": args.mailbox,
                "query": args.query, "messages": messages,
            }, indent=2))
        elif args.command == "read":
            message = read_message(name, account, args.uid, args.mailbox)
            print(json.dumps({"account": name, "message": message}, indent=2))
        elif args.command == "draft":
            original = read_message(name, account, args.uid, args.mailbox)
            body = _body(args.body_file)
            if not body.strip():
                raise ConfigError("empty draft body")
            draft = build_draft(
                original, account, body, to=args.to, subject=args.subject
            )
            path = save_draft(draft, Path(args.out_dir).expanduser(), args.uid)
            print(json.dumps({
                "account": name, "uid": args.uid, "draft": str(path),
            }, indent=2))
        return 0
    except (ConfigError, MailError, OSError) as exc:
        print(f"mailctl: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

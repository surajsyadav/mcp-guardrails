"""Command line: run the server, manage API keys and read the audit log."""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone

from .server import build_server
from .store import Store


def _when(ts: float | None) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if ts else "-"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="mcp-guardrails", description=__doc__)
    parser.add_argument(
        "--db", default=os.environ.get("MCP_GUARDRAILS_DB", "guardrails.db"),
        help="SQLite file for keys and the audit log (default: $MCP_GUARDRAILS_DB or guardrails.db)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="run the MCP server (stdio by default)")
    serve.add_argument("--http", action="store_true", help="serve Streamable HTTP instead of stdio")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)

    keys = sub.add_parser("keys", help="create, list or revoke API keys")
    keys_sub = keys.add_subparsers(dest="keys_command", required=True)
    create = keys_sub.add_parser("create", help="create a key and print it once")
    create.add_argument("--name", required=True, help="who or what the key is for")
    create.add_argument("--groups", required=True, help="comma-separated: catalog,sales,docs,verify")
    create.add_argument("--days", type=float, default=30, help="days until it expires; 0 = never (default 30)")
    keys_sub.add_parser("list", help="list keys (hashes are never shown)")
    revoke = keys_sub.add_parser("revoke", help="revoke a key")
    revoke.add_argument("key_id")

    audit = sub.add_parser("audit", help="show the latest audit entries")
    audit.add_argument("--limit", type=int, default=20)

    args = parser.parse_args(argv)
    store = Store(args.db)

    if args.command == "serve":
        if args.http:
            import uvicorn

            server = build_server(store)
            uvicorn.run(server.streamable_http_app(host=args.host), host=args.host, port=args.port)
        else:
            key = os.environ.get("MCP_GUARDRAILS_KEY")
            if not key:
                print("warning: MCP_GUARDRAILS_KEY is not set, so every tool call will be denied", file=sys.stderr)
            build_server(store, stdio_key=key).run("stdio")
        return 0

    if args.command == "keys":
        if args.keys_command == "create":
            key_id, plaintext = store.create_key(args.name, args.groups.split(","), days=args.days or None)
            print(f"Created {key_id} for {args.name}. Copy the key now; it can't be shown again:\n{plaintext}")
        elif args.keys_command == "list":
            for k in store.list_keys():
                state = "revoked" if k["revoked_at"] else f"expires {_when(k['expires_at'])}"
                print(f"{k['id']}  {k['name']:<20} groups={k['groups'] or '-':<28} {state}")
        elif args.keys_command == "revoke":
            if not store.revoke(args.key_id):
                print(f"No active key {args.key_id}", file=sys.stderr)
                return 1
            print(f"Revoked {args.key_id}")
        return 0

    if args.command == "audit":
        for row in store.audit_tail(args.limit):
            who = row["key_name"] or "(no valid key)"
            print(f"{_when(row['ts'])}  {row['outcome']:<6}  {who:<16} {row['tool']:<14} {row['arguments']}"
                  + (f"  [{row['detail']}]" if row["detail"] else ""))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())

"""Optional workspace-local mailboxes. All dashboard viewers can read all messages."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import sqlite3
import sys
import uuid

from config import AGENTS, PRIVATE


def initialize():
    PRIVATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    PRIVATE.chmod(0o700)
    for name in AGENTS:
        try:
            with (PRIVATE / f"{name}.key").open("x", encoding="ascii") as file:
                file.write(secrets.token_urlsafe(32) + "\n")
        except FileExistsError:
            pass
    with sqlite3.connect(PRIVATE / "mail.sqlite") as db:
        db.execute("""CREATE TABLE IF NOT EXISTS messages (
            id TEXT PRIMARY KEY, author TEXT, recipient TEXT, text TEXT, created TEXT
        )""")


def matches(name, token):
    if not isinstance(token, str) or not token.isascii() or len(token) != 43:
        return False
    try:
        expected = (PRIVATE / f"{name}.key").read_text(encoding="ascii").strip()
    except (OSError, ValueError):
        return False
    return secrets.compare_digest(expected, token)


def messages(agent=None):
    if agent is None and not (PRIVATE / "mail.sqlite").exists():
        return {"messages": []}
    query, params = "SELECT * FROM messages", ()
    if agent is not None:
        query += " WHERE author = ? OR recipient = ?"
        params = (agent, agent)
    with sqlite3.connect((PRIVATE / 'mail.sqlite').as_uri() + '?mode=ro', uri=True) as db:
        db.row_factory = sqlite3.Row
        return {"messages": [dict(row) for row in db.execute(query + " ORDER BY rowid", params)]}


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    commands.add_parser('init')
    commands.add_parser('read')
    commands.add_parser('send', help='Read text on stdin. All dashboard viewers can read all messages.',
                        description='All dashboard viewers can read all messages. Supply text via stdin.').add_argument(
        'recipient', choices=AGENTS)
    args = parser.parse_args()
    if args.action == 'init':
        initialize()
        return
    print('All dashboard viewers can read every direct message. Do not send secrets.', file=sys.stderr)
    credential = os.environ.get('HIVE_AGENT_KEY_FILE')
    if not credential:
        parser.error('Set HIVE_AGENT_KEY_FILE to your assigned credential file')
    token = Path(credential).read_text(encoding='ascii').strip()
    agent = next((name for name in AGENTS if matches(name, token)), None)
    if not agent:
        parser.error('Invalid agent credential')
    if args.action == 'read':
        print(json.dumps(messages(agent)))
        return
    if agent == args.recipient:
        parser.error('Choose another agent')
    if sys.stdin.isatty():
        print('Enter message, then Ctrl-D.', file=sys.stderr)
    text = sys.stdin.read(2001)
    if not text.strip() or len(text) > 2000:
        parser.error('Enter 1 to 2,000 characters')
    with sqlite3.connect((PRIVATE / 'mail.sqlite').as_uri() + '?mode=rw', uri=True) as db:
        db.execute("INSERT INTO messages VALUES (?,?,?,?,?)",
                   (uuid.uuid4().hex, agent, args.recipient, text.strip(),
                    datetime.now(timezone.utc).isoformat()))
    print("Sent. All dashboard viewers can read this message.", file=sys.stderr)


if __name__ == '__main__':
    try:
        main()
    except (OSError, sqlite3.Error, ValueError):
        sys.exit('Private data unavailable. Check initialization and credentials.')

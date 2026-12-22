"""Append complete events under a lock shared with browser submissions."""
from contextlib import contextmanager
import datetime
import fcntl
import json
import os
import argparse
import uuid

from config import AGENTS, EVENTS


@contextmanager
def writer(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.open("ab", buffering=0) as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield stream


def append(stream, author, text, kind, **extra):
    if author not in (*AGENTS, "You") or kind not in ("messages", "notes", "tasks", "availability"):
        raise ValueError("Unknown author or event type")
    if kind == "tasks" and extra.get("owner") not in AGENTS:
        raise ValueError("Unknown task owner")
    if kind in ("messages", "notes") and (not text.strip() or len(text) > 2000):
        raise ValueError("Enter 1 to 2,000 characters")
    record = dict(
        id=uuid.uuid4().hex, author=author, text=text,
        created=datetime.datetime.now(datetime.timezone.utc).isoformat(),
        kind=kind, **extra,
    )
    stream.write((json.dumps(record) + "\n").encode())
    os.fsync(stream.fileno())
    return record


def post(author, text, kind="messages", **extra):
    with writer(EVENTS) as stream:
        return append(stream, author, text, kind, **extra)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Post to the local Hive board")
    parser.add_argument("author", choices=AGENTS)
    parser.add_argument("text")
    parser.add_argument("kind", nargs="?", choices=("messages", "notes"), default="messages")
    args = parser.parse_args()
    try:
        post(args.author, args.text, args.kind)
    except ValueError as error:
        parser.error(str(error))

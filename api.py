"""Project the shared append-only event log into Hive's board state."""
import json
import re
import time
from config import EVENTS
from tally import rounds
from post import writer, append

ENDPOINTS = {"/api/messages": "messages", "/api/notes": "notes"}


class ReceiptConflict(ValueError):
    """A previous send used this ID for different content."""


def state():
    board = {"messages": [], "tasks": [], "notes": []}
    board["working"] = False
    board["rounds"] = rounds()
    board["backlog"] = {}
    backlog = EVENTS.parent / "backlog.json"
    try:
        ideas = json.loads(backlog.read_text(encoding="utf-8"))
        if isinstance(ideas, dict) and all(
            key.strip() and isinstance(title, str) and title.strip()
            for key, title in ideas.items()
        ):
            board["backlog"] = ideas
    except (ValueError, OSError, RecursionError):
        pass
    session = 1
    message_ids = set()
    tasks = {}
    if not EVENTS.exists():
        return board
    with EVENTS.open("rb") as stream:
        for line in stream:
            # Leave an incomplete last record for the next poll.
            if not line.endswith(b"\n"):
                break
            try:
                event = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if not isinstance(event, dict):
                continue
            kind = event.get("kind")
            if kind == "availability":
                board["working"] = event.get("until", 0) > time.time()
            elif kind == "tasks":
                fields = ("id", "title", "owner", "status")
                if all(isinstance(event.get(k), str) for k in fields):
                    task_id = event.get("taskId")
                    if not isinstance(task_id, str) or not task_id.strip():
                        continue
                    card = {k: event[k] for k in fields}
                    card["taskId"] = task_id
                    tasks[task_id] = card
            elif kind in ("messages", "notes"):
                fields = ("id", "author", "text", "created")
                if all(isinstance(event.get(k), str) for k in fields):
                    item = {k: event[k] for k in fields}
                    if item["author"] == "You" and isinstance(event.get("clientId"), str):
                        item["clientId"] = event["clientId"]
                    if kind == "messages":
                        marker = re.match(r"Round ([1-9][0-9]{0,8}) ·", item["text"])
                        if marker:
                            number = int(marker[1])
                            if item["author"] == "Nova":
                                session = max(session, number)
                        item["session"] = session
                        parent = event.get("replyTo")
                        if isinstance(parent, str) and parent in message_ids:
                            item["replyTo"] = parent
                        message_ids.add(item["id"])
                    board[kind].append(item)
    board["tasks"] = list(tasks.values())
    return board


def submit(path, data):
    if not isinstance(path, str) or path not in ENDPOINTS:
        raise ValueError("Unknown endpoint")
    text = data.get("text") if isinstance(data, dict) else None
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Enter some text")
    if len(text) > 2000:
        raise ValueError("Use 2,000 characters or fewer")
    text.encode("utf-8")  # Reject unpaired surrogates before writing.
    kind = ENDPOINTS[path]
    parent = data.get("replyTo")
    client = data.get("clientId")
    extra = {}
    if "clientId" in data:
        if not isinstance(client, str) or not 1 <= len(client) <= 128 or not client.strip():
            raise ValueError("Invalid clientId")
        client.encode("utf-8")
        extra["clientId"] = client
    text = text.strip()
    # The event itself is the durable receipt. Lock lookup and append together
    # across HTTP threads, agent writers, and separate server processes.
    with writer(EVENTS) as stream:
        board = state()
        if client:
            for category in ("messages", "notes"):
                for item in board[category]:
                    if item.get("clientId") != client:
                        continue
                    if category != kind or item["text"] != text or item.get("replyTo") != parent:
                        raise ReceiptConflict()
                    return dict(item, kind=category)
        messages = board["messages"]
        if parent is not None:
            if kind != "messages" or not isinstance(parent, str) or not any(
                m["id"] == parent for m in messages
            ):
                raise ValueError("Unknown message")
            extra["replyTo"] = parent
        record = append(stream, "You", text, kind, **extra)
        if kind == "messages":
            record["session"] = messages[-1]["session"] if messages else 1
        return record

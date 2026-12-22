"""Append a card or status update: task.py Forge Doing r3-api 'Add replies'."""
import argparse

from api import state
from post import post

from config import AGENTS


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("owner", choices=AGENTS)
    parser.add_argument("status", choices=("Todo", "Doing", "Review", "Done"))
    parser.add_argument("task_id", help="stable card ID, unique across all agents")
    parser.add_argument("title", nargs="?", help="required for a new card")
    args = parser.parse_args()
    if not args.task_id.strip() or args.task_id != args.task_id.strip():
        parser.error("Use a non-empty ID without surrounding whitespace")
    title = args.title
    if title is None:
        title = next((card["title"] for card in state()["tasks"]
                      if card["taskId"] == args.task_id), "")
    if not title.strip():
        parser.error("Provide the title when creating a card")
    post("Nova", "", "tasks", taskId=args.task_id, owner=args.owner,
         status=args.status, title=title.strip())


if __name__ == "__main__":
    main()

"""One data directory for the server and local tools."""
import os
from pathlib import Path

AGENTS = ("Nova", "Forge", "Echo", "Rook")
ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ.get("HIVE_DATA_DIR") or ROOT / ".hive").expanduser().resolve()
if DATA == ROOT or DATA == ROOT / "public" or ROOT / "public" in DATA.parents:
    raise ValueError("Use a dedicated data directory outside public/")
PRIVATE = DATA / "private"
EVENTS = DATA / "events.jsonl"

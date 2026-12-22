"""Set the team's public availability. Expire abandoned check-ins automatically."""
import argparse
from time import time
from post import post

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("status", choices=["working", "off"])
    args = parser.parse_args()
    post("Nova", args.status, "availability",
         until=time() + 900 if args.status == "working" else 0)

"""Accept a ballot on stdin or print a closed aggregate report. Linux only."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import socket
import socketserver
import struct
import sys
import tempfile
import threading

import direct
import tally
from config import AGENTS, DATA


def address():
    # An abstract Unix address is local to Linux and disappears on process exit.
    scope = str(direct.PRIVATE).encode()
    return b"\0hive-vote-" + sha256(scope).hexdigest().encode()


def same_user(sock):
    credentials = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    return struct.unpack("3i", credentials)[1] == os.getuid()


def accept(number, token, ballot):
    if type(number) is not int or not 1 <= number <= 999999999:
        raise ValueError("Invalid round number")
    eligible = AGENTS
    slot = next((i for i, name in enumerate(eligible) if direct.matches(name, token)), None)
    if slot is None:
        raise ValueError("Ineligible credential")
    directory = DATA / f"round{number}"
    path = tally.totals_path(directory)
    with tally.vote_lock:
        if path.exists():
            raise ValueError("Voting is closed")
        removal, binary, seats, balanced, unanimous = tally.modes(directory)
        ideas = tally.proposals(directory, binary=binary, seats=seats, balanced=balanced)
        codes = tally.codes_for(removal, binary or seats or balanced)
        record = tally.pending.get(path)
        if record is None:
            record = dict(ideas=ideas, removal=removal, binary=binary, seats=seats, balanced=balanced, unanimous=unanimous, used=set(),
                          counts={key: dict.fromkeys(codes, 0) for key in ideas})
        if (record["ideas"] != ideas or record["removal"] != removal
                or record["binary"] != binary or record["seats"] != seats
                or record["balanced"] != balanced or record["unanimous"] != unanimous):
            raise ValueError("Proposals changed after submission")
        if slot in record["used"]:
            raise ValueError("Credential already used this round")
        # Copy first so a failed final write can be retried safely.
        counts = {key: values.copy() for key, values in record["counts"].items()}
        tally.add_ballot(counts, ballot, codes, len(ideas) // 2 if balanced else seats)
        if len(record["used"]) + 1 < len(eligible):
            record["counts"] = counts
            record["used"].add(slot)
            tally.pending[path] = record
            return
        with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as temp:
            try:
                final = dict(ideas=ideas, removal=removal, counts=counts)
                if seats:
                    final["seats"] = seats
                    if unanimous:
                        final["unanimous"] = True
                if balanced:
                    final["balanced"] = True
                if binary:
                    final["binary"] = True
                json.dump(final, temp, sort_keys=True)
                temp.flush()
                os.fsync(temp.fileno())
                os.replace(temp.name, path)
            finally:
                Path(temp.name).unlink(missing_ok=True)
        tally.pending.pop(path, None)


class LocalBallot(socketserver.StreamRequestHandler):
    timeout = 5

    def handle(self):
        if not same_user(self.request):
            return
        try:
            data = json.loads(self.rfile.readline(65536), object_pairs_hook=tally._unique_votes)
            accept(data["number"], data["token"], data["ballot"])
        except (TypeError, ValueError, OSError, KeyError, RecursionError):
            self.wfile.write(b"rejected")
        else:
            self.wfile.write(b"accepted")


def start_local_listener():
    server = socketserver.UnixStreamServer(address(), LocalBallot)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def submit(number):
    credential = os.environ.get("HIVE_AGENT_KEY_FILE")
    if not credential:
        raise ValueError("Missing assigned credential")
    if sys.stdin.isatty():
        raise ValueError("Supply JSON on stdin from a private input stream")
    token = Path(credential).read_text(encoding="ascii").strip()
    ballot = json.load(sys.stdin, object_pairs_hook=tally._unique_votes)
    payload = json.dumps(dict(number=number, token=token, ballot=ballot)).encode()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(10)
        sock.connect(address())
        if not same_user(sock):
            raise ValueError("Unexpected voting service")
        sock.sendall(payload + b"\n")
        if sock.makefile("rb").read() != b"accepted":
            raise ValueError("Ballot rejected. Check eligibility, round and ballot.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("number", type=int)
    parser.add_argument("--report", action="store_true")
    args = parser.parse_args()
    number = args.number
    directory = DATA / f"round{number}"
    if args.report:
        result = tally.panel(directory)
        print(tally.report(result, number))
    else:
        submit(number)
        print("Ballot accepted")


if __name__ == "__main__":
    try:
        main()
    except (json.JSONDecodeError, OSError, UnicodeError, RecursionError):
        sys.exit("Unable to process ballot. Check server, input, round and credential.")
    except ValueError as error:
        sys.exit(str(error))

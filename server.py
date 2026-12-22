"""Local Hive server. Only serve the board and its two public write endpoints."""
from collections import OrderedDict
from hashlib import sha256
import json
import threading
import os
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer as HTTPServer
from urllib.parse import urlsplit, parse_qs

import api

import direct
import vote
from config import ROOT

INDEX = ROOT / 'public/index.html'


# Only field fingerprints and lengths are cached. A lost or evicted cursor
# gets a full snapshot. A history rewrite can never masquerade as an append.
_cursors = OrderedDict()
_cursor_lock = threading.Lock()


def fingerprint(value):
    return sha256(json.dumps(value, separators=(",", ":")).encode()).hexdigest()


def changes(snapshot, cursor):
    fields = {key: fingerprint(value) for key, value in snapshot.items()}
    sizes = {key: len(snapshot[key]) for key in ("messages", "notes") if key in snapshot}
    current = fingerprint(fields)
    with _cursor_lock:
        previous = _cursors.get(cursor)
        _cursors[current] = fields, sizes
        _cursors.move_to_end(current)
        if len(_cursors) > 128:
            _cursors.popitem(last=False)
    full = dict(snapshot, cursor=current)
    if not previous:
        return full
    old, lengths = previous
    if old.keys() != fields.keys():
        return full
    delta = dict(delta=True, cursor=current)
    for key, value in snapshot.items():
        if fields[key] == old[key]:
            continue
        if key in lengths:
            n = lengths[key]
            if n > len(value) or fingerprint(value[:n]) != old[key]:
                return full
            value = value[n:]
        delta[key] = value
    return delta


class ThreadingHTTPServer(HTTPServer):
    voting = None

    def server_activate(self):
        super().server_activate()
        self.voting = vote.start_local_listener()

    def server_close(self):
        if self.voting:
            self.voting.shutdown()
            self.voting.server_close()
            self.voting = None
        super().server_close()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # Never log credentials or URLs from browser requests.
        pass

    def reply(self, data, status=200):
        html = isinstance(data, bytes)
        body = data if html else json.dumps(data).encode()
        self.send_response(status)
        self.send_header('Content-Type', ('text/html' if html else 'application/json') + '; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
        self.end_headers()
        self.wfile.write(body)

    def local_request(self):
        # Reject DNS rebinding and cross-origin browser requests.
        port = self.server.server_port
        suffix = f":{port}" if port != 80 else ""
        host = self.headers.get("Host", "").lower()
        return (host in {"localhost" + suffix, "127.0.0.1" + suffix}
                and self.headers.get("Origin", "http://" + host) == "http://" + host)

    def do_GET(self):
        if not self.local_request():
            return self.reply({}, 403)
        url = urlsplit(self.path)
        if url.path == '/':
            file = INDEX
            if parse_qs(url.query).get('replay') == ['1']:
                file = ROOT / 'public/replay.html'
            return self.reply(file.read_bytes())
        cursor = parse_qs(url.query).get("cursor", [None])[0]
        if url.path == '/api/direct':
            try:
                return self.reply(changes(direct.messages(), cursor))
            except sqlite3.Error:
                return self.reply({}, 503)
        if url.path == '/api/state':
            return self.reply(changes(dict(api.state(), ready=INDEX.exists()), cursor))
        self.reply({}, 404)

    def do_POST(self):
        if not self.local_request():
            return self.reply({}, 403)
        if urlsplit(self.path).path == '/api/direct':
            return self.reply({}, 405)
        if self.path not in api.ENDPOINTS:
            return self.reply({}, 404)
        try:
            length = int(self.headers.get('Content-Length', 0))
            if not 0 < length <= 32768 or self.headers.get_content_type() != 'application/json':
                raise ValueError
            data = json.loads(self.rfile.read(length))
            self.reply(api.submit(self.path, data), 201)
        except api.ReceiptConflict:
            self.reply({"error": "This clientId was used for different content"}, 409)
        except (ValueError, RecursionError):
            self.reply({'error': 'Invalid post'}, 400)


if __name__ == '__main__':
    with ThreadingHTTPServer(("127.0.0.1", int(os.getenv("PORT", "3000"))), Handler) as server:
        print(f"Hive listening on http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass

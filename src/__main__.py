"""Run the repair service or the cabinet's local HTTP receiver."""

import argparse
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import sqlite3
from threading import Lock
from urllib.error import URLError
from urllib.request import Request, urlopen

import store


ORDER = r"[A-Za-z0-9_-]{1,40}"
STATUSES = ("accepted", "ready")


def send_event(url, event):
    """Return true only for the cabinet's positive acknowledgement of this event."""
    request = Request(url, json.dumps(event).encode(), {"Content-Type": "application/json"}, method="POST")
    try:
        with urlopen(request, timeout=3) as response:
            if response.status not in (200, 201):
                return False
            reply = json.loads(response.read(4096))
    except (HTTPException, URLError, OSError, ValueError):
        return False
    return isinstance(reply, dict) and type(reply.get("event_id")) is int and reply["event_id"] == event["event_id"]


def deliver(path, url):
    """Deliver pending events while skipping later events of each unacknowledged repair."""
    blocked = set()
    delivered = []
    for event in store.pending(path):
        order = event["order_id"]
        if order in blocked:
            continue
        if send_event(url, event):
            store.acknowledge(path, event["event_id"])
            delivered.append(event["event_id"])
        else:
            blocked.add(order)
    return {"delivered": delivered, "blocked_orders": sorted(blocked)}


def is_event(data):
    """Recognize a cabinet event with a complete and valid identity and status."""
    return (
        isinstance(data, dict)
        and set(data) == {"event_id", "order_id", "sequence", "status"}
        and type(data["event_id"]) is int and 0 < data["event_id"] < 2**63
        and type(data["sequence"]) is int and 0 < data["sequence"] < 2**63
        and isinstance(data["order_id"], str) and re.fullmatch(ORDER, data["order_id"])
        and data["status"] in STATUSES
    )


class Api(BaseHTTPRequestHandler):
    """Expose sender and cabinet operations through local JSON routes."""

    def reply(self, status, value):
        """Write one complete JSON response."""
        body = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_body(self):
        """Decode a bounded JSON request or raise an input error."""
        size = int(self.headers.get("Content-Length", "0"))
        if not 0 < size <= 8192:
            raise ValueError("invalid content length")
        return json.loads(self.rfile.read(size))

    def do_GET(self):
        """Show a repair's ordered history from the cabinet database."""
        match = re.fullmatch(rf"/history/({ORDER})", self.path)
        if self.server.config.role != "cabinet" or not match:
            self.reply(404, {"error": "route not found"})
            return
        self.reply(200, store.history(self.server.config.db, match[1]))

    def do_POST(self):
        """Publish, attempt delivery, or accept an event according to the server role."""
        try:
            if self.server.config.role == "sender":
                self.post_sender()
            elif self.path == "/events":
                self.post_cabinet()
            else:
                self.reply(404, {"error": "route not found"})
        except (ValueError, UnicodeError):
            self.reply(400, {"error": "invalid JSON request"})
        except sqlite3.Error:
            self.reply(503, {"error": "status store unavailable"})

    def post_sender(self):
        """Append a status or run one serialized pass of the sender's pending queue."""
        config = self.server.config
        if self.path == "/deliver":
            with self.server.delivery_lock:
                self.reply(200, deliver(config.db, config.receiver.rstrip("/") + "/events"))
            return
        match = re.fullmatch(rf"/orders/({ORDER})/status", self.path)
        if not match:
            self.reply(404, {"error": "route not found"})
            return
        body = self.read_body()
        if not isinstance(body, dict) or set(body) != {"status"} or body["status"] not in STATUSES:
            self.reply(400, {"error": "expected status accepted or ready"})
            return
        self.reply(201, store.publish(config.db, match[1], body["status"]))

    def post_cabinet(self):
        """Persist the event before optionally dropping its first acknowledgement."""
        event = self.read_body()
        if not is_event(event):
            self.reply(400, {"error": "invalid event"})
            return
        config = self.server.config
        matched, created = store.receive(config.db, event)
        if not matched:
            self.reply(409, {"error": "event identity conflicts with cabinet history"})
            return
        if created and event["order_id"] == config.drop_first_order and event["sequence"] == 1:
            self.close_connection = True
            return
        self.reply(201 if created else 200, {"event_id": event["event_id"]})


def main():
    """Initialize a SQLite-backed local server and print its URL when ready."""
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="role", required=True)
    sender = commands.add_parser("sender")
    sender.add_argument("--receiver", required=True, help="cabinet HTTP origin")
    cabinet = commands.add_parser("cabinet")
    cabinet.add_argument("--drop-first-order", help="drop the first acknowledgement for this order")
    for command in (sender, cabinet):
        command.add_argument("--db", type=Path, required=True)
        command.add_argument("--port", type=int, default=0)
    args = parser.parse_args()
    store.initialize(args.db, store.SENDER if args.role == "sender" else store.CABINET)
    with ThreadingHTTPServer(("127.0.0.1", args.port), Api) as server:
        server.config = args
        server.delivery_lock = Lock()
        print(f"http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()

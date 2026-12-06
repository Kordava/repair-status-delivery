"""Test ordered repair status delivery across separate installed HTTP processes."""

import json
import os
from pathlib import Path
import selectors
import subprocess
import sys
import tempfile
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import zipapp


ROOT = Path(__file__).resolve().parents[1]


def stop(process):
    """Stop a local test process and release its streams."""
    if process.poll() is None:
        process.terminate()
    try:
        process.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate(timeout=5)


def request(url, method="GET", body=None):
    """Perform one HTTP call and return its status and decoded JSON payload."""
    payload = None if body is None else json.dumps(body).encode()
    call = Request(url, payload, {"Content-Type": "application/json"}, method=method)
    try:
        response = urlopen(call, timeout=8)
    except HTTPError as error:
        response = error
    with response:
        return response.status, json.load(response)


class DeliveryTest(unittest.TestCase):
    """Run each scenario with its own sender and cabinet databases."""

    def setUp(self):
        """Install the executable or use the clean README installation."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        self.app = os.environ.get("DELIVERY_APP")
        if not self.app:
            self.app = self.work / "repair-status-delivery"
            zipapp.create_archive(ROOT / "src", self.app, interpreter=sys.executable)

    def start(self, role, *args):
        """Start one installed service and return its process and readiness URL."""
        process = subprocess.Popen(
            [str(self.app), role, "--db", f"{role}.sqlite", *args], cwd=self.work,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        self.addCleanup(stop, process)
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            self.assertTrue(selector.select(timeout=5), f"{role} readiness timed out")
            address = process.stdout.readline().strip()
        self.assertRegex(address, r"^http://127\.0\.0\.1:[0-9]+$")
        return process, address

    def test_lost_ack_and_restart(self):
        """Let another repair progress, then restart and finish the first repair in order."""
        _, cabinet = self.start("cabinet", "--drop-first-order", "A")
        process, sender = self.start("sender", "--receiver", cabinet)
        a1 = request(sender + "/orders/A/status", "POST", {"status": "accepted"})
        a2 = request(sender + "/orders/A/status", "POST", {"status": "ready"})
        b1 = request(sender + "/orders/B/status", "POST", {"status": "accepted"})
        self.assertEqual((a1[0], a2[0], b1[0]), (201, 201, 201))
        self.assertEqual(request(sender + "/deliver", "POST"), (200, {"delivered": [b1[1]["event_id"]], "blocked_orders": ["A"]}))
        self.assertEqual(request(cabinet + "/history/A"), (200, [a1[1]]))
        self.assertEqual(request(cabinet + "/history/B"), (200, [b1[1]]))

        stop(process)
        _, sender = self.start("sender", "--receiver", cabinet)
        self.assertEqual(request(sender + "/deliver", "POST"), (200, {"delivered": [a1[1]["event_id"], a2[1]["event_id"]], "blocked_orders": []}))
        self.assertEqual(request(cabinet + "/history/A"), (200, [a1[1], a2[1]]))
        self.assertEqual(request(cabinet + "/history/B"), (200, [b1[1]]))
        self.assertEqual(request(sender + "/deliver", "POST"), (200, {"delivered": [], "blocked_orders": []}))

    def test_cabinet_keeps_original_event(self):
        """Reject an event ID used with a different payload and keep the first receipt."""
        _, cabinet = self.start("cabinet")
        first = {"event_id": 9, "order_id": "R-8", "sequence": 1, "status": "accepted"}
        self.assertEqual(request(cabinet + "/events", "POST", first), (201, {"event_id": 9}))
        self.assertEqual(request(cabinet + "/events", "POST", {**first, "status": "ready"})[0], 409)
        self.assertEqual(request(cabinet + "/events", "POST", first), (200, {"event_id": 9}))
        self.assertEqual(request(cabinet + "/history/R-8"), (200, [first]))

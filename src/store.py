"""Persist repair status changes, delivery acknowledgements, and cabinet history."""

from contextlib import closing, contextmanager
import sqlite3


SENDER = """
CREATE TABLE IF NOT EXISTS repairs (
    order_id TEXT PRIMARY KEY, sequence INTEGER NOT NULL, status TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS outbox (
    event_id INTEGER PRIMARY KEY, order_id TEXT NOT NULL,
    sequence INTEGER NOT NULL, status TEXT NOT NULL, delivered INTEGER NOT NULL DEFAULT 0,
    UNIQUE (order_id, sequence)
);
CREATE INDEX IF NOT EXISTS pending_events ON outbox (order_id, sequence) WHERE delivered = 0;
"""
CABINET = """
CREATE TABLE IF NOT EXISTS history (
    event_id INTEGER PRIMARY KEY, order_id TEXT NOT NULL,
    sequence INTEGER NOT NULL, status TEXT NOT NULL,
    UNIQUE (order_id, sequence)
);
"""
FIELDS = "event_id, order_id, sequence, status"


@contextmanager
def connect(path):
    """Open a SQLite transaction and release its connection after the operation."""
    with closing(sqlite3.connect(path)) as db, db:
        db.row_factory = sqlite3.Row
        yield db


def initialize(path, schema):
    """Create the required tables for a local service if they do not exist."""
    with connect(path) as db:
        db.executescript(schema)


def publish(path, order, status):
    """Save the new repair state and its next outbox event in one transaction."""
    with connect(path) as db:
        sequence = db.execute(
            "INSERT INTO repairs VALUES (?, 1, ?) "
            "ON CONFLICT(order_id) DO UPDATE SET sequence = sequence + 1, status = excluded.status "
            "RETURNING sequence",
            (order, status),
        ).fetchone()[0]
        event_id = db.execute(
            "INSERT INTO outbox (order_id, sequence, status) VALUES (?, ?, ?)",
            (order, sequence, status),
        ).lastrowid
        return {"event_id": event_id, "order_id": order, "sequence": sequence, "status": status}


def pending(path):
    """Read only unacknowledged events in order within each repair."""
    with connect(path) as db:
        rows = db.execute(f"SELECT {FIELDS} FROM outbox WHERE delivered = 0 ORDER BY order_id, sequence")
        return [dict(row) for row in rows]


def acknowledge(path, event_id):
    """Mark an event delivered after the cabinet acknowledges its ID."""
    with connect(path) as db:
        db.execute("UPDATE outbox SET delivered = 1 WHERE event_id = ?", (event_id,))


def receive(path, event):
    """Insert a cabinet event once and accept replays only for the same payload."""
    with connect(path) as db:
        changed = db.execute(
            f"INSERT INTO history ({FIELDS}) VALUES (:event_id, :order_id, :sequence, :status) "
            "ON CONFLICT DO NOTHING",
            event,
        ).rowcount
        stored = db.execute(f"SELECT {FIELDS} FROM history WHERE event_id = ?", (event["event_id"],)).fetchone()
        return stored is not None and dict(stored) == event, changed == 1


def history(path, order):
    """Return the recorded events for one repair in their sequence order."""
    with connect(path) as db:
        rows = db.execute(f"SELECT {FIELDS} FROM history WHERE order_id = ? ORDER BY sequence", (order,))
        return [dict(row) for row in rows]

# Repair Status Delivery

A repair shop can deliver updates to a customer portal even when an acknowledgement is lost. In the synthetic demo, the portal saves repair A's `accepted` event and loses the reply. A's `ready` event waits while repair B reaches the portal. After the sender restarts and retries, A's portal history contains `accepted` followed by `ready`, once each.

[Run and verify the demo](#run-and-verify-the-demo)

## Run and verify the demo

Use CPython 3.12.x with SQLite enabled and a POSIX shell. The demo and tests were verified with CPython 3.12.3 and SQLite 3.45.1 on Linux. Start in the `repair-status-delivery` source directory.

```bash
work_dir=$(mktemp -d)
python3.12 -m zipapp src -p '/usr/bin/env python3.12' -o "$work_dir/repair-status-delivery"
DELIVERY_APP="$work_dir/repair-status-delivery" python3.12 -m unittest discover -s tests -k lost_ack -v
DELIVERY_APP="$work_dir/repair-status-delivery" python3.12 -m unittest discover -s tests -v
```

Expect the lost-acknowledgement scenario and both full-suite tests to pass. The test drives two real HTTP servers from outside the source directory, restarts the sender with its existing SQLite file, and checks each order's history through the cabinet endpoint. Both processes are stopped after the run.

For manual operation start `repair-status-delivery cabinet --db cabinet.sqlite --port 8081 --drop-first-order A` and `repair-status-delivery sender --db sender.sqlite --port 8080 --receiver http://127.0.0.1:8081`. Each prints its URL when ready. Publish JSON such as `{"status":"accepted"}` to `POST /orders/A/status` on the sender, trigger a pass with `POST /deliver`, and query `GET /history/A` on the cabinet. Press Ctrl+C in each server terminal to stop it.

## Retry the head of each order

Sending later events after an unacknowledged status can leave a gap in one order's history. Stopping every order on one lost reply would also delay independent repairs. The [sender](src/__main__.py) moves past a repair only when its pending head has a matching acknowledgement. The [SQLite store](src/store.py) records both the status and its event in one transaction, and the cabinet deduplicates by event ID. The [process integration tests](tests/test_delivery.py) show the other repair progressing while the first remains queued across a sender restart. The demo uses one sender instance and one cabinet.

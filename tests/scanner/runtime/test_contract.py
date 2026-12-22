"""Ordered evidence captured on 639599b before extracting runtime detectors."""

from dataclasses import asdict
import json
from pathlib import Path

from deepdoc.scanner.runtime import discover_runtime_surfaces

SNAPSHOT = Path(__file__).parents[2] / "fixtures" / "runtime_contract.json"


def mixed_runtime():
    files = {
        "orders/tasks.py": (
            "from celery import shared_task\n"
            "@shared_task(queue='critical')\n"
            "def sync_orders(): pass\n"
        ),
        "orders/views.py": "from orders.tasks import sync_orders\nsync_orders.delay()",
        "app/Jobs/Ship.php": (
            "<?php\nnamespace App\\Jobs;\n"
            "use Illuminate\\Contracts\\Queue\\ShouldQueue;\n"
            "class Ship implements ShouldQueue {}"
        ),
        "workers/orders.ts": (
            "import { Worker } from 'bullmq';\n"
            "new Worker('orders', async job => ship(job));"
        ),
        "ui/orders.vue": (
            "<script setup>import { Queue } from 'bullmq';\n"
            "const q = new Queue('orders'); q.add('ship', {});</script>"
        ),
        "jobs/cron.js": (
            "const cron = require('node-cron');\n"
            "cron.schedule('*/5 * * * *', () => syncInventory());"
        ),
        "events/socket.py": (
            "from channels.generic.websocket import AsyncWebsocketConsumer\n"
            "class OrdersConsumer(AsyncWebsocketConsumer): pass"
        ),
        "cmd/main.go": "package main\nfunc main() { go processOrders() }",
        "guide.py": "from orders.tasks import sync_orders\nsync_orders.delay()",
        "tests/example.js": "const cron = require('node-cron'); cron.schedule('* * * * *', run);",
    }
    return discover_runtime_surfaces(
        {}, files, doc_role_by_file={"guide.py": "authored_docs"}
    )


def test_mixed_language_runtime_contract():
    actual = json.loads(json.dumps(asdict(mixed_runtime())))
    assert actual == json.loads(SNAPSHOT.read_text(encoding="utf-8"))


def test_unproven_dispatch_is_excluded():
    scan = discover_runtime_surfaces(
        {},
        {
            "unused.py": "# from orders.tasks import sync_orders\n# sync_orders.delay()",
            "workers.js": (
                "import { Queue } from 'bullmq';\n"
                "const queue = new Queue('orders');\n"
                "function dormant() { queue.add('ship', {}); }\n"
                "const uncertain = flag ? queue : other; uncertain.add('ship', {});"
            ),
        },
    )
    assert scan.dispatch_evidence == []

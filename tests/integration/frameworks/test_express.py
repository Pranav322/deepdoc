from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from deepdoc.config import DEFAULT_CONFIG
from deepdoc.parser.api_detector import detect_endpoints
from deepdoc.planner import scan_repo


def test_express_detects_mounted_router_prefixes_and_chained_routes():
    content = """
const express = require('express')
const app = express()
const router = express.Router()
const adminRouter = express.Router()

router.route('/users').get(auth, listUsers).post(createUser)
adminRouter.get('/stats', requireAdmin, statsHandler)
router.use('/admin', adminRouter)
app.use('/api/v1', router)
"""

    endpoints = detect_endpoints(Path("server.js"), content, "javascript")
    method_paths = {(ep.method, ep.path, ep.handler) for ep in endpoints}

    assert method_paths == {
        ("GET", "/api/v1/users", "listUsers"),
        ("POST", "/api/v1/users", "createUser"),
        ("GET", "/api/v1/admin/stats", "statsHandler"),
    }


def test_express_scan_keeps_chains_and_mounts_separate(tmp_path):
    source = """
const express = require('express')
const app = express()
const router = express.Router()
router.route('/users')
  .get(listUsers)
  /* COMMENT */
  .patch(editUser)
router.post('/orders', createOrder)
app.use('/v1', router)
app.use('/v2', router)
"""
    (tmp_path / "server.js").write_text(source.replace("COMMENT", "x" * 850))
    endpoints = scan_repo(tmp_path, {}).api_endpoints
    expected = [
        ("GET", "/users", "listUsers"),
        ("PATCH", "/users", "editUser"),
        ("POST", "/orders", "createOrder"),
    ]
    assert sorted(
        (ep["method"], ep["path"], ep["handler"]) for ep in endpoints
    ) == sorted(
        (method, prefix + path, handler)
        for method, path, handler in expected
        for prefix in ("/v1", "/v2")
    )


def test_scan_repo_resolves_express_mounts_across_files(tmp_path):
    repo_root = tmp_path / "sync-app"
    routes_dir = repo_root / "src" / "api" / "routes"
    controllers_dir = repo_root / "src" / "api" / "controllers"
    routes_dir.mkdir(parents=True)
    controllers_dir.mkdir(parents=True)

    (repo_root / "index.js").write_text(
        """
const express = require('express');
const apiRoutes = require('./src/api/routes');
const app = express();

app.use('/api/v1', apiRoutes);
""",
        encoding="utf-8",
    )
    (routes_dir / "index.js").write_text(
        """
const express = require('express');
const webhookRoutes = require('./webhookRoutes');
const router = express.Router();

router.use('/webhook', webhookRoutes);
module.exports = router;
""",
        encoding="utf-8",
    )
    (routes_dir / "webhookRoutes.js").write_text(
        """
const express = require('express');
const webhookController = require('../controllers/webhookController');
const router = express.Router();

router.post('/orderstatus', webhookController.handleOrderStatus);
module.exports = router;
""",
        encoding="utf-8",
    )
    (controllers_dir / "webhookController.js").write_text(
        """
exports.handleOrderStatus = (req, res) => res.json({ ok: true });
""",
        encoding="utf-8",
    )

    scan = scan_repo(repo_root, deepcopy(DEFAULT_CONFIG))
    endpoint = next(
        ep
        for ep in scan.api_endpoints
        if ep["handler"] == "webhookController.handleOrderStatus"
    )

    assert endpoint["method"] == "POST"
    assert endpoint["path"] == "/api/v1/webhook/orderstatus"
    assert endpoint["route_file"] == "src/api/routes/webhookRoutes.js"
    assert endpoint["handler_file"] == "src/api/controllers/webhookController.js"
    assert endpoint["file"] == "src/api/controllers/webhookController.js"

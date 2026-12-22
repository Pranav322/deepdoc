from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from deepdoc.config import DEFAULT_CONFIG
from deepdoc.parser.api_detector import detect_endpoints
from deepdoc.planner import scan_repo


def test_go_detects_grouped_routes_and_middleware():
    content = """
package main

func main() {
    router := gin.New()
    api := router.Group("/api", auth)
    v1 := api.Group("/v1")
    admin := v1.Group("/admin", audit)

    router.GET("/health", healthHandler)
    admin.GET("/users", listUsers)
    admin.POST("/users", createUser)
}
"""

    endpoints = detect_endpoints(Path("main.go"), content, "go")
    by_key = {(ep.method, ep.path): ep for ep in endpoints}

    assert by_key[("GET", "/health")].handler == "healthHandler"
    assert by_key[("GET", "/api/v1/admin/users")].handler == "listUsers"
    assert by_key[("GET", "/api/v1/admin/users")].middleware == ["auth", "audit"]
    assert by_key[("POST", "/api/v1/admin/users")].handler == "createUser"


def test_scan_repo_resolves_go_imported_handler_files(tmp_path):
    repo_root = tmp_path / "go-app"
    handlers_dir = repo_root / "internal" / "handlers"
    handlers_dir.mkdir(parents=True)

    (repo_root / "go.mod").write_text(
        "module example.com/go-app\n\ngo 1.22\n",
        encoding="utf-8",
    )
    (repo_root / "main.go").write_text(
        """
package main

import (
    handlers "example.com/go-app/internal/handlers"
    "github.com/gin-gonic/gin"
)

func main() {
    router := gin.New()
    api := router.Group("/api", auth)
    api.GET("/users", handlers.ListUsers)
}
""",
        encoding="utf-8",
    )
    (handlers_dir / "users.go").write_text(
        """
package handlers

import "github.com/gin-gonic/gin"

func ListUsers(c *gin.Context) {}
""",
        encoding="utf-8",
    )

    scan = scan_repo(repo_root, deepcopy(DEFAULT_CONFIG))
    endpoint = next(ep for ep in scan.api_endpoints if ep["path"] == "/api/users")

    assert endpoint["handler"] == "handlers.ListUsers"
    assert endpoint["handler_file"] == "internal/handlers/users.go"

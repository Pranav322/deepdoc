from __future__ import annotations


from deepdoc.smart_update_v2 import SmartUpdater
from deepdoc.v2_models import RepoScan


def _make_updater(root):
    cfg = {
        "output_dir": "docs",
        "llm": {
            "provider": "anthropic",
            "model": "test",
            "context_window_tokens": 128000,
            "output_reserve_tokens": 16000,
        },
    }
    return SmartUpdater(root, cfg)


def _minimal_scan(*, endpoints: list[dict] | None = None) -> RepoScan:
    return RepoScan(
        file_tree={},
        file_summaries={},
        api_endpoints=endpoints or [],
        languages={},
        has_openapi=False,
        openapi_paths=[],
        total_files=0,
        frameworks_detected=[],
        entry_points=[],
        config_files=[],
    )

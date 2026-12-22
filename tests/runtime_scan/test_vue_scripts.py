from __future__ import annotations

from pathlib import Path

from deepdoc.parser.registry import parse_file
from deepdoc.scanner import (
    discover_runtime_surfaces,
)


def test_vue_queue_workers_come_from_the_script_block() -> None:
    """A Vue SFC is markup around a script block; only the script is real JS."""
    path = "src/components/JobsPanel.vue"
    content = (
        "<template><div>{{ label }}</div></template>\n"
        '<script setup lang="ts">\n'
        'import { Worker } from "bullmq";\n'
        'new Worker("send-digest", handleDigest);\n'
        "</script>\n"
    )
    parsed = parse_file(Path(path), content)
    assert parsed is not None and parsed.language == "vue"

    runtime = discover_runtime_surfaces({path: parsed}, {path: content})

    assert [
        task.name for task in runtime.tasks if task.runtime_kind == "js_worker"
    ] == ["send-digest"]


def test_vue_nonexecutable_script_type_never_creates_runtime_evidence() -> None:
    """A data/plain-text SFC script is not executable JavaScript."""
    path = "src/components/DataOnly.vue"
    content = (
        '<script type="text/plain">\n'
        "const { Worker } = require('bullmq');\n"
        "new Worker('fake-worker', handleFake);\n"
        "</script>\n"
    )
    parsed = parse_file(Path(path), content)
    assert parsed is not None and parsed.language == "vue"

    runtime = discover_runtime_surfaces({path: parsed}, {path: content})

    assert [task for task in runtime.tasks if task.runtime_kind == "js_worker"] == []


def test_vue_data_lang_cannot_authenticate_nonexecutable_typescript() -> None:
    """Only the exact SFC `lang` attribute changes an inline script grammar."""
    path = "src/components/DataLangOnly.vue"
    content = (
        '<script data-lang="ts">\n'
        'import { Worker } from "bullmq";\n'
        "const marker: number = 1;\n"
        'new Worker("fake-worker", handleFake);\n'
        "</script>\n"
    )
    parsed = parse_file(Path(path), content)
    assert parsed is not None and parsed.language == "vue"

    runtime = discover_runtime_surfaces({path: parsed}, {path: content})

    assert [task for task in runtime.tasks if task.runtime_kind == "js_worker"] == []


def test_vue_runtime_scans_every_top_level_executable_script_block() -> None:
    """A valid normal script and script setup both contribute runtime evidence."""
    path = "src/components/JobsPanel.vue"
    content = (
        "<script>\n"
        "const { Worker } = require('bullmq');\n"
        "new Worker('normal-worker', handleNormal);\n"
        "</script>\n"
        "<script setup>\n"
        "const { Worker } = require('bullmq');\n"
        "new Worker('setup-worker', handleSetup);\n"
        "</script>\n"
    )
    parsed = parse_file(Path(path), content)
    assert parsed is not None and parsed.language == "vue"

    runtime = discover_runtime_surfaces({path: parsed}, {path: content})

    assert [
        task.name for task in runtime.tasks if task.runtime_kind == "js_worker"
    ] == ["normal-worker", "setup-worker"]


def test_vue_invalid_executable_companion_script_revokes_all_runtime_evidence() -> None:
    """A Vue SFC with any invalid executable script cannot execute either block."""
    path = "src/components/InvalidJobs.vue"
    content = (
        "<script>\n"
        "const { Worker } = require('bullmq');\n"
        "new Worker('orders', handleOrders);\n"
        "</script>\n"
        "<script setup lang='ts'>\n"
        "const broken = ;\n"
        "</script>\n"
    )
    parsed = parse_file(Path(path), content)
    assert parsed is not None and parsed.language == "vue"

    runtime = discover_runtime_surfaces({path: parsed}, {path: content})

    assert [task for task in runtime.tasks if task.runtime_kind == "js_worker"] == []


def test_commented_vue_script_never_creates_runtime_evidence() -> None:
    """A literal `<script>` inside an HTML comment is not an SFC script block."""
    path = "src/components/Comment.vue"
    content = (
        "<template><!-- <script>\n"
        "const Queue = require('bullmq').Queue;\n"
        "const queue = new Queue('fake');\n"
        "queue.add('job', {});\n"
        "</script> --></template>\n"
    )
    parsed = parse_file(Path(path), content)
    assert parsed is not None and parsed.language == "vue"

    runtime = discover_runtime_surfaces({path: parsed}, {path: content})

    assert runtime.dispatch_evidence == []

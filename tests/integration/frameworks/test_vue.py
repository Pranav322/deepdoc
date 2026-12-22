from __future__ import annotations

from copy import deepcopy

from deepdoc.config import DEFAULT_CONFIG
from deepdoc.planner import scan_repo


def test_scan_repo_detects_vue_projects_and_sfc_signals(tmp_path):
    repo_root = tmp_path / "vue-app"
    component_dir = repo_root / "src" / "components"
    component_dir.mkdir(parents=True)

    (repo_root / "package.json").write_text(
        '{"dependencies": {"vue": "^3.4.0", "vue-router": "^4.3.0", "pinia": "^2.1.0"}}',
        encoding="utf-8",
    )
    (component_dir / "UserList.vue").write_text(
        """
<script setup lang="ts">
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { storeToRefs } from 'pinia'
import { useUsersStore } from '@/stores/users'
import { useFeatureFlag } from '@/composables/feature'

defineOptions({ name: 'UserList' })
const props = defineProps<{ teamId: string }>()
const emit = defineEmits(['select'])
const model = defineModel<string>('selectedId')
defineSlots<{ default: (props: { active: boolean }) => any }>()

const route = useRoute()
const router = useRouter()
const usersStore = useUsersStore()
const userRefs = storeToRefs(usersStore)
const users = computed(() => [])
</script>

<template>
  <UserCard />
  <slot name="default" />
</template>
""",
        encoding="utf-8",
    )

    cfg = deepcopy(DEFAULT_CONFIG)
    scan = scan_repo(repo_root, cfg)

    assert "vue" in scan.frameworks_detected
    assert scan.languages.get("vue") == 1

    parsed = scan.parsed_files["src/components/UserList.vue"]
    symbol_names = {symbol.name for symbol in parsed.symbols}

    assert "UserList" in symbol_names
    assert "props" in symbol_names
    assert "emit" in symbol_names
    assert "model" in symbol_names
    assert "slots" in symbol_names
    assert "components" in symbol_names
    assert "router" in symbol_names
    assert "route" in symbol_names
    assert "pinia" in symbol_names

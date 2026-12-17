<script setup>
import { onMounted, onUnmounted, ref } from 'vue';
import { listen } from '@tauri-apps/api/event';
import RecipeView from './recipe/RecipeView.vue';
import SettingsView from './views/SettingsView.vue';
import DebugView from './views/DebugView.vue';
import { watchSettings } from './lib/settings.js';

const tabs = [
    { id: 'main', label: 'Main' },
    { id: 'settings', label: 'Settings' },
    { id: 'debug', label: 'Debug' },
];
const route = ref(tabs.some((t) => t.id === location.hash.slice(1)) ? location.hash.slice(1) : 'main');
const unlisten = [];

/**
 * Switch page and keep the hash in sync.
 * @param {string} id
 */
function go(id) {
    route.value = id;
    history.replaceState(null, '', '#' + id);
}

/** Pages can switch tab by setting location.hash. */
function onHash() {
    const id = location.hash.slice(1);
    if (tabs.some((t) => t.id === id)) route.value = id;
}

onMounted(async () => {
    window.addEventListener('hashchange', onHash);
    unlisten.push(await watchSettings());
    unlisten.push(await listen('navigate', (e) => go(e.payload)));
});
onUnmounted(() => {
    window.removeEventListener('hashchange', onHash);
    unlisten.forEach((u) => u());
});
</script>

<template>
    <div class="shell">
        <nav class="tabs" role="tablist">
            <button
                v-for="t in tabs"
                :key="t.id"
                role="tab"
                :aria-selected="route === t.id"
                :class="{ active: route === t.id }"
                @click="go(t.id)"
            >{{ t.label }}</button>
        </nav>
        <main class="page">
            <RecipeView v-show="route === 'main'" :active="route === 'main'" />
            <SettingsView v-if="route === 'settings'" />
            <DebugView v-if="route === 'debug'" />
        </main>
    </div>
</template>

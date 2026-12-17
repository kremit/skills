<script setup>
import { nextTick, onMounted, onUnmounted, ref } from 'vue';
import { listen } from '@tauri-apps/api/event';
import { logClear, logGet } from '../lib/api.js';

const lines = ref([]);
const box = ref(null);
const copied = ref(false);
let unlisten = null;

/**
 * Format a log line for display and copying.
 * @param {{ts: number, level: string, msg: string}} l
 */
function fmt(l) {
    const t = new Date(l.ts).toISOString().slice(11, 23);
    return `${t} ${l.level.toUpperCase().padEnd(5)} ${l.msg}`;
}

/** Keep the view pinned to the newest line. */
async function toBottom() {
    await nextTick();
    if (box.value) box.value.scrollTop = box.value.scrollHeight;
}

async function copyAll() {
    await navigator.clipboard.writeText(lines.value.map(fmt).join('\n'));
    copied.value = true;
    setTimeout(() => (copied.value = false), 1500);
}

async function clear() {
    await logClear();
    lines.value = [];
}

onMounted(async () => {
    lines.value = await logGet();
    toBottom();
    unlisten = await listen('app-log', (e) => {
        lines.value.push(e.payload);
        if (lines.value.length > 500) lines.value.shift();
        toBottom();
    });
});
onUnmounted(() => unlisten && unlisten());
</script>

<template>
    <section class="debug">
        <div class="bar">
            <span class="muted">{{ lines.length }} lines, last 500 kept</span>
            <span class="spacer"></span>
            <button class="btn" @click="clear">Clear</button>
            <button class="btn primary" @click="copyAll">{{ copied ? 'Copied' : 'Copy all' }}</button>
        </div>
        <pre ref="box" class="log"><span
            v-for="(l, i) in lines"
            :key="i"
            :class="['ln', l.level]"
        >{{ fmt(l) }}
</span></pre>
    </section>
</template>

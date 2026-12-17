<script setup>
import { onMounted, reactive, ref } from 'vue';
import { appInfo, logEvent, notify, secretDelete, secretHas, secretSet, settingsSet } from '../lib/api.js';
import { allFields, loadSettings, secretKeyOf, settings } from '../lib/settings.js';

const form = reactive({ ...settings });
const info = ref(null);
const status = ref('');
const hasSecret = reactive({});
const typed = reactive({});

onMounted(async () => {
    await loadSettings();
    Object.assign(form, settings);
    info.value = await appInfo();
    for (const f of allFields) {
        if (f.type === 'password') hasSecret[f.key] = await secretHas(secretKeyOf(f)).catch(() => false);
    }
});

/** Save plain fields to the store, typed passwords to the keyring. */
async function save() {
    try {
        for (const f of allFields) {
            if (f.type === 'password' && typed[f.key]) {
                await secretSet(secretKeyOf(f), typed[f.key]);
                hasSecret[f.key] = true;
                typed[f.key] = '';
            }
        }
        const plain = {};
        for (const f of allFields) {
            if (f.type !== 'password') plain[f.key] = f.type === 'number' ? Number(form[f.key]) : form[f.key];
        }
        await settingsSet(plain);
        status.value = 'Saved';
    } catch (e) {
        status.value = 'Error: ' + e;
        logEvent('error', 'settings save failed: ' + e);
    }
    setTimeout(() => (status.value = ''), 2500);
}

/**
 * Remove a stored password.
 * @param {object} f field
 */
async function clearSecret(f) {
    await secretDelete(secretKeyOf(f));
    hasSecret[f.key] = false;
}

function testNotify() {
    notify(info.value?.name ?? 'Test', 'Notifications work.');
}
</script>

<template>
    <form class="settings" @submit.prevent="save">
        <div v-for="f in allFields" :key="f.key" :class="['field', f.type]">
            <template v-if="f.type === 'checkbox'">
                <label class="check"><input type="checkbox" v-model="form[f.key]" /> {{ f.label }}</label>
            </template>
            <template v-else>
                <label :for="'f-' + f.key">{{ f.label }}</label>
                <select v-if="f.type === 'select'" :id="'f-' + f.key" v-model="form[f.key]">
                    <option v-for="o in f.options" :key="o" :value="o">{{ o }}</option>
                </select>
                <textarea
                    v-else-if="f.type === 'textarea'"
                    :id="'f-' + f.key"
                    v-model="form[f.key]"
                    rows="4"
                    spellcheck="false"
                    :placeholder="f.placeholder"
                ></textarea>
                <div v-else-if="f.type === 'password'" class="secret">
                    <input
                        :id="'f-' + f.key"
                        type="password"
                        v-model="typed[f.key]"
                        autocomplete="new-password"
                        :placeholder="hasSecret[f.key] ? 'stored in keyring, type to replace' : 'not set'"
                    />
                    <button v-if="hasSecret[f.key]" type="button" class="btn" @click="clearSecret(f)">Remove</button>
                </div>
                <input
                    v-else
                    :id="'f-' + f.key"
                    :type="f.type === 'number' ? 'number' : 'text'"
                    v-model="form[f.key]"
                    spellcheck="false"
                    :placeholder="f.placeholder"
                />
            </template>
            <p v-if="f.help" class="help">{{ f.help }}</p>
        </div>

        <div class="actions">
            <button type="submit" class="btn primary">Save</button>
            <button type="button" class="btn" @click="testNotify">Test notification</button>
            <span class="muted">{{ status }}</span>
        </div>
        <p v-if="info" class="muted foot">
            {{ info.name }} {{ info.version }}<br />
            Settings file: <code>{{ info.settings_file }}</code>
        </p>
    </form>
</template>

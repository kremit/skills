import { reactive } from 'vue';
import { listen } from '@tauri-apps/api/event';
import { settingsGet } from './api.js';
import recipeFields from '../recipe/settings.js';

/**
 * Settings field schema: {key, label, type, default?, options?, help?, placeholder?, secretKey?}
 * type: text | number | checkbox | select | textarea | password
 * password fields are stored in the OS keyring under `secretKey` (default: key), not in the store.
 */
export const templateFields = [
    { key: 'start_on_login', label: 'Start on login', type: 'checkbox', default: false },
    { key: 'start_hidden', label: 'Start hidden in tray', type: 'checkbox', default: false },
    { key: 'always_on_top', label: 'Always on top', type: 'checkbox', default: false },
];

export const allFields = [...recipeFields, ...templateFields];

/** Secret name for a password field. */
export function secretKeyOf(field) {
    return field.secretKey || field.key;
}

/** Defaults for every non-password field. */
export function defaults() {
    const out = {};
    for (const f of allFields) {
        if (f.type !== 'password') out[f.key] = f.default ?? (f.type === 'checkbox' ? false : '');
    }
    return out;
}

/** Shared live settings object, defaults filled in. */
export const settings = reactive(defaults());

/** Load saved settings from Rust into the shared object. */
export async function loadSettings() {
    const saved = await settingsGet();
    Object.assign(settings, defaults(), saved);
}

/** Keep `settings` fresh when another window or the Settings page saves. */
export async function watchSettings() {
    await loadSettings();
    return listen('settings-changed', (e) => Object.assign(settings, defaults(), e.payload));
}

import { invoke } from '@tauri-apps/api/core';

/**
 * Thin wrappers over the template's Rust commands.
 * Recipes can use these directly: `import { httpRequest, notify, logEvent } from '../lib/api.js'`.
 */

/**
 * Write a line into the Debug log.
 * @param {'info'|'warn'|'error'|'debug'} level
 * @param {string} msg
 */
export function logEvent(level, msg) {
    return invoke('log_write', { level, msg }).catch(() => {});
}

/**
 * Show an OS desktop notification.
 * @param {string} title
 * @param {string} body
 */
export function notify(title, body = '') {
    return invoke('notify_cmd', { title, body });
}

/**
 * Authenticated HTTP request run in Rust. The password comes from the keyring.
 * @param {{method: string, url: string, headers?: Object, body?: string,
 *   auth?: {user: string, secret_key: string, scheme?: 'auto'|'basic'|'digest'},
 *   insecure?: boolean, timeout_ms?: number}} req
 * @returns {Promise<{status: number, headers: Object, body: string, truncated: boolean}>}
 */
export function httpRequest(req) {
    return invoke('http_request', { req });
}

export const secretSet = (key, value) => invoke('secret_set', { key, value });
export const secretHas = (key) => invoke('secret_has', { key });
export const secretDelete = (key) => invoke('secret_delete', { key });
export const settingsGet = () => invoke('settings_get');
export const settingsSet = (values) => invoke('settings_set', { values });
export const appInfo = () => invoke('app_info');
export const logGet = () => invoke('log_get');
export const logClear = () => invoke('log_clear');

//! Settings persisted as JSON through tauri-plugin-store, plus template-level side effects.
//! Passwords are not stored here, see secrets.rs.

use crate::applog::log_event;
use serde_json::{json, Value};
use tauri::{AppHandle, Emitter, Manager};
use tauri_plugin_autostart::ManagerExt;
use tauri_plugin_store::StoreExt;

const FILE: &str = "settings.json";
const KEY: &str = "settings";

/// Saved settings object, `{}` when nothing was saved yet.
pub fn load(app: &AppHandle) -> Value {
    app.store(FILE)
        .ok()
        .and_then(|s| s.get(KEY))
        .filter(Value::is_object)
        .unwrap_or_else(|| json!({}))
}

/// Read a bool flag from a settings object.
pub fn flag(settings: &Value, key: &str) -> bool {
    settings.get(key).and_then(Value::as_bool).unwrap_or(false)
}

/// Apply template-level settings: always on top, start on login.
pub fn apply(app: &AppHandle, settings: &Value) {
    if let Some(w) = app.get_webview_window("main") {
        if let Err(e) = w.set_always_on_top(flag(settings, "always_on_top")) {
            log_event(app, "warn", format!("always_on_top: {e}"));
        }
    }
    let want = flag(settings, "start_on_login");
    let auto = app.autolaunch();
    match auto.is_enabled() {
        Ok(have) if have != want => {
            let r = if want { auto.enable() } else { auto.disable() };
            match r {
                Ok(()) => log_event(app, "info", format!("start on login: {want}")),
                Err(e) => log_event(app, "warn", format!("start on login: {e}")),
            }
        }
        Err(e) => log_event(app, "warn", format!("autostart state: {e}")),
        _ => {}
    }
}

#[tauri::command]
pub fn settings_get(app: AppHandle) -> Value {
    load(&app)
}

/// Replace the whole settings object, apply side effects, notify listeners.
#[tauri::command]
pub fn settings_set(app: AppHandle, values: Value) -> Result<(), String> {
    if !values.is_object() {
        return Err("settings must be an object".into());
    }
    let store = app.store(FILE).map_err(|e| e.to_string())?;
    store.set(KEY, values.clone());
    store.save().map_err(|e| e.to_string())?;
    apply(&app, &values);
    log_event(&app, "info", "settings saved");
    let _ = app.emit("settings-changed", &values);
    Ok(())
}

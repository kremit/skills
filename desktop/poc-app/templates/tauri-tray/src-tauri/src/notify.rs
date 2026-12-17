//! Desktop notifications through the OS notification service.

use crate::applog::log_event;
use tauri::AppHandle;
use tauri_plugin_notification::NotificationExt;

/// Show a notification. Failures are logged, not returned.
pub fn notify(app: &AppHandle, title: &str, body: &str) {
    let r = app.notification().builder().title(title).body(body).show();
    match r {
        Ok(()) => log_event(app, "debug", format!("notify: {title}")),
        Err(e) => log_event(app, "warn", format!("notify failed: {e}")),
    }
}

/// JS side: `notify(title, body)` in src/lib/api.js.
#[tauri::command]
pub fn notify_cmd(app: AppHandle, title: String, body: String) {
    notify(&app, &title, &body);
}

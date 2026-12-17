//! OS keyring access (Secret Service on Linux, Credential Manager on Windows).
//! Passwords never go into the settings store, and no command returns one to JS.

use tauri::AppHandle;

fn entry(app: &AppHandle, key: &str) -> Result<keyring::Entry, String> {
    let service = app.config().identifier.clone();
    keyring::Entry::new(&service, key).map_err(|e| format!("keyring: {e}"))
}

/// Read a secret. `Ok(None)` when it does not exist.
pub fn read(app: &AppHandle, key: &str) -> Result<Option<String>, String> {
    match entry(app, key)?.get_password() {
        Ok(v) => Ok(Some(v)),
        Err(keyring::Error::NoEntry) => Ok(None),
        Err(e) => Err(format!("keyring read '{key}': {e}")),
    }
}

/// Store a secret; an empty value deletes it.
pub fn write(app: &AppHandle, key: &str, value: &str) -> Result<(), String> {
    let e = entry(app, key)?;
    if value.is_empty() {
        return match e.delete_credential() {
            Ok(()) | Err(keyring::Error::NoEntry) => Ok(()),
            Err(err) => Err(format!("keyring delete '{key}': {err}")),
        };
    }
    e.set_password(value)
        .map_err(|err| format!("keyring write '{key}': {err} (Linux needs a Secret Service such as gnome-keyring or KeePassXC)"))
}

#[tauri::command]
pub async fn secret_set(app: AppHandle, key: String, value: String) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || write(&app, &key, &value))
        .await
        .map_err(|e| e.to_string())?
}

#[tauri::command]
pub async fn secret_has(app: AppHandle, key: String) -> Result<bool, String> {
    tauri::async_runtime::spawn_blocking(move || read(&app, &key).map(|v| v.is_some()))
        .await
        .map_err(|e| e.to_string())?
}

#[tauri::command]
pub async fn secret_delete(app: AppHandle, key: String) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || write(&app, &key, ""))
        .await
        .map_err(|e| e.to_string())?
}

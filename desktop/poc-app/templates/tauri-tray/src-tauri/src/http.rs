//! `http_request` command: authenticated HTTP from the frontend.
//! The password is read from the keyring here and never reaches JS.

use crate::applog::log_event;
use crate::httpcore::{perform, HttpReq, HttpRes};
use crate::secrets;
use tauri::AppHandle;

/// Args: `req: {method, url, headers?, body?, auth?: {user, secret_key, scheme}, insecure?, timeout_ms?}`.
#[tauri::command]
pub async fn http_request(app: AppHandle, req: HttpReq) -> Result<HttpRes, String> {
    let password = match &req.auth {
        Some(a) => {
            let (h, key) = (app.clone(), a.secret_key.clone());
            tauri::async_runtime::spawn_blocking(move || secrets::read(&h, &key))
                .await
                .map_err(|e| e.to_string())??
        }
        None => None,
    };
    let label = format!("{} {}", req.method.to_ascii_uppercase(), req.url);
    let out = perform(&req, password).await;
    match &out {
        Ok(r) => log_event(&app, "info", format!("http {label} -> {}", r.status)),
        Err(e) => log_event(&app, "error", format!("http {label} failed: {e}")),
    }
    out
}

//! Tray POC app shell: tray, single instance, window state, autostart,
//! notifications, settings store, keyring secrets, debug log, authenticated HTTP.
//! App-specific code lives in recipe.rs.

#[macro_use]
mod recipe;
mod applog;
mod http;
mod httpcore;
mod notify;
mod secrets;
mod settings;
mod tray;

use applog::log_event;
use tauri::{Manager, WindowEvent};
use tauri_plugin_autostart::MacosLauncher;
use tauri_plugin_window_state::StateFlags;

/// App entry, called from main.rs.
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            log_event(app, "info", "second launch, showing existing window");
            tray::show_main(app);
        }))
        .plugin(
            tauri_plugin_window_state::Builder::default()
                .with_state_flags(StateFlags::all() & !StateFlags::VISIBLE)
                .build(),
        )
        .plugin(tauri_plugin_autostart::init(
            MacosLauncher::LaunchAgent,
            None,
        ))
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_store::Builder::new().build())
        .manage(applog::LogBuffer::default())
        .setup(|app| {
            let handle = app.handle().clone();
            let info = app.package_info();
            log_event(
                &handle,
                "info",
                format!("{} {} starting", info.name, info.version),
            );
            let saved = settings::load(&handle);
            settings::apply(&handle, &saved);
            tray::build(app)?;
            recipe::setup(app)?;
            if settings::flag(&saved, "start_hidden") {
                log_event(&handle, "info", "start hidden, window stays in tray");
            } else {
                tray::show_main(&handle);
            }
            Ok(())
        })
        .on_window_event(|window, event| {
            if window.label() == "main" {
                if let WindowEvent::CloseRequested { api, .. } = event {
                    api.prevent_close();
                    tray::hide_main(window.app_handle());
                }
            }
        })
        .invoke_handler(recipe_commands![
            applog::log_get,
            applog::log_clear,
            applog::log_write,
            secrets::secret_set,
            secrets::secret_has,
            secrets::secret_delete,
            http::http_request,
            settings::settings_get,
            settings::settings_set,
            notify::notify_cmd,
            app_info,
        ])
        .run(tauri::generate_context!())
        .expect("error while running tauri application");
}

/// Name, version and file locations for the Settings and Debug pages.
#[tauri::command]
fn app_info(app: tauri::AppHandle) -> serde_json::Value {
    let dir = app.path().app_data_dir().ok();
    serde_json::json!({
        "name": app.package_info().name,
        "version": app.package_info().version.to_string(),
        "data_dir": dir.as_ref().map(|d| d.display().to_string()),
        "settings_file": dir.map(|d| d.join("settings.json").display().to_string()),
    })
}

//! In-memory ring buffer of app events, streamed to the Debug page.

use serde::Serialize;
use std::collections::VecDeque;
use std::sync::Mutex;
use std::time::{SystemTime, UNIX_EPOCH};
use tauri::{AppHandle, Emitter, Manager};

const CAPACITY: usize = 500;

/// One log line. `ts` is unix epoch milliseconds.
#[derive(Clone, Serialize)]
pub struct LogLine {
    pub ts: u64,
    pub level: String,
    pub msg: String,
}

/// Managed state holding the last `CAPACITY` lines.
#[derive(Default)]
pub struct LogBuffer(Mutex<VecDeque<LogLine>>);

/// Record an event: buffer it, emit `app-log` to the frontend, echo to stderr.
/// Levels used by the UI: info, warn, error, debug.
pub fn log_event(app: &AppHandle, level: &str, msg: impl AsRef<str>) {
    let line = LogLine {
        ts: SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_millis() as u64)
            .unwrap_or(0),
        level: level.to_string(),
        msg: msg.as_ref().to_string(),
    };
    eprintln!("[{}] {}", line.level, line.msg);
    if let Some(buf) = app.try_state::<LogBuffer>() {
        let mut q = buf.0.lock().unwrap_or_else(|e| e.into_inner());
        if q.len() >= CAPACITY {
            q.pop_front();
        }
        q.push_back(line.clone());
    }
    let _ = app.emit("app-log", &line);
}

/// Current buffer contents, oldest first.
#[tauri::command]
pub fn log_get(buf: tauri::State<'_, LogBuffer>) -> Vec<LogLine> {
    let q = buf.0.lock().unwrap_or_else(|e| e.into_inner());
    q.iter().cloned().collect()
}

/// Empty the buffer.
#[tauri::command]
pub fn log_clear(buf: tauri::State<'_, LogBuffer>) {
    buf.0.lock().unwrap_or_else(|e| e.into_inner()).clear();
}

/// Let the frontend write into the same log.
#[tauri::command]
pub fn log_write(app: AppHandle, level: String, msg: String) {
    log_event(&app, &level, msg);
}

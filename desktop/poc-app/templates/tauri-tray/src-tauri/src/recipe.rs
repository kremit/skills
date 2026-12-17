//! Recipe hook. A recipe overlay replaces this file whole.
//!
//! `setup` runs once at startup, after the tray exists.
//!
//! `recipe_commands!` wraps `tauri::generate_handler!`. lib.rs passes the template
//! commands in; the macro appends the recipe's own. A recipe adds commands like so:
//!
//! ```ignore
//! macro_rules! recipe_commands {
//!     ($($tmpl:path),* $(,)?) => {
//!         tauri::generate_handler![$($tmpl,)* crate::recipe::my_command]
//!     };
//! }
//! ```
//!
//! With zero recipe commands it expands to the template list alone, as below.

/// Recipe startup hook.
pub fn setup(_app: &tauri::App) -> tauri::Result<()> {
    Ok(())
}

macro_rules! recipe_commands {
    ($($tmpl:path),* $(,)?) => {
        tauri::generate_handler![$($tmpl),*]
    };
}

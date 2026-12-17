# __APP_NAME__

Tauri 2 tray app: Vue 3 + Vite frontend, Rust backend. Runs on Linux and Windows.

## Run and build

```bash
npm install
npx tauri dev
npx tauri build
```

Bundles land in `src-tauri/target/release/bundle/` (deb, rpm, AppImage on Linux; NSIS `.exe` and `.msi` on Windows). Tauri builds only the targets the host supports.

Linux build deps (Fedora): `webkit2gtk4.1-devel gtk3-devel libappindicator-gtk3-devel librsvg2-devel openssl-devel`.
Ubuntu: `libwebkit2gtk-4.1-dev libayatana-appindicator3-dev librsvg2-dev libxdo-dev libssl-dev patchelf`.

The Windows installer is built by `.github/workflows/windows.yml` (manual run or a `v*` tag). Build it from the Windows VM with `poc.sh windows-vm` if you do not want to use CI.

Quick frontend check without Rust: `npx vite build`.

## What the shell gives you

- Tray icon: menu has Show/Hide, Settings, Debug log, Quit. On Windows a left click toggles the window. Linux only delivers the menu, and GNOME needs the AppIndicator extension to show a tray at all.
- Closing the window hides it to the tray. Quit from the tray menu.
- Single instance: a second launch shows the existing window.
- Window size and position are remembered.
- Settings page: start on login, start hidden, always on top, plus the recipe's fields.
- Debug page: last 500 log lines, live, with Copy all.
- `notify(title, body)` from JS (`src/lib/api.js`) and `notify::notify(&app, title, body)` from Rust.
- `http_request` command: HTTP with basic or digest auth from Rust. The password is read from the keyring and never sent to JS.

## Where things live

- Settings: `settings.json` in the app data dir, shown at the bottom of the Settings page. Linux: `~/.local/share/<identifier>/`. Windows: `%APPDATA%\<identifier>\`.
- Passwords: OS keyring, service name = the app identifier. Linux needs a Secret Service provider (gnome-keyring, KeePassXC). Windows uses Credential Manager.
- Logs: in memory only. Dev runs also echo to the terminal. Use the Debug page to copy them out.

## Recipe hooks

- `src-tauri/src/recipe.rs`: `setup` plus extra Rust commands via `recipe_commands!`.
- `src/recipe/RecipeView.vue`: the main window body.
- `src/recipe/settings.js`: extra settings fields. Shape is documented in the file and in `src/lib/settings.js`.
- `# recipe-deps` in `src-tauri/Cargo.toml`: extra crates go right after it.

The webview CSP is off (`app.security.csp` is `null`) so a recipe can load arbitrary stream and page URLs. Tighten it before sharing the app.

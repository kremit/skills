---
name: poc-app
description: Scaffold, build and test small proof-of-concept apps fast. Desktop tray apps and widgets for Linux and Windows with Tauri 2 + Vue, and native Android apps with Kotlin, Compose and a Glance home screen widget. Use when the user wants to whip up a test app, a desktop widget, a system tray tool, a camera or stream viewer, a notification pusher, or a quick Android app, or wants to build a POC for Windows from Linux.
---

# POC apps

`poc.sh` in this folder scaffolds projects from templates, applies recipes, checks toolchains and builds. Projects land in `${POC_HOME:-~/dev/projects/poc}/<slug>`.

```bash
poc.sh check [--android] [--windows]        report missing toolchain pieces, installs nothing
poc.sh new <slug> [--recipe NAME] [--template tauri-tray|android-compose] [--title "Name"]
poc.sh dev [dir]                            npx tauri dev, hot reload
poc.sh build linux|windows|android [dir]
poc.sh emu [--avd NAME] [--apk PATH] --yes  boot emulator, install, launch
poc.sh windows-vm --image ID --yes [...]    throwaway Windows Server on Atlantic.net
```

## Pick the stack

| Need | Use |
|---|---|
| Tray app, widget window, settings page, desktop notifications on Linux/Windows | `tauri-tray` |
| Same UI on a phone | `tauri-tray` with Tauri Android, needs the NDK, not set up yet |
| Android home screen widget, background polling, Android notifications | `android-compose` |
| Wraps a page we already host | `tauri-tray`, point the main view at the URL |

GTK on Windows and egui were ruled out: GTK needs MSYS2 and a pile of DLLs, egui is weak at video and tray. Flutter is planned as a third template later.

## tauri-tray template

Tray icon toggles the window, close hides to tray, single instance, window state, autostart, notifications, a settings store, OS keyring for secrets, a live debug log page and an `http_request` Rust command with basic/digest auth. Credentials never reach the webview.

Recipes are overlays that replace the hook files `src-tauri/src/recipe.rs`, `src/recipe/RecipeView.vue` and `src/recipe/settings.js`. See `CONTRACT.md` for details.

- notifier: planned, see `recipes/notifier-ntfy.md`.

## Building for Windows

DigitalOcean has no Windows images, so:

1. **Build:** each project ships `.github/workflows/windows.yml`. Push to a private repo, run `gh workflow run windows.yml`, then `gh run download`. Or cross-build locally with `cargo-xwin` and NSIS when `poc.sh check --windows` passes.
2. **Test:** `poc.sh windows-vm` creates a Windows Server VM through the atlanticnet skill. No bootstrap script, since that runs bash over SSH. RDP in, copy the installer over, then terminate or `reap` it.

For untrusted dependencies or a clean Linux build, use the digitalocean skill with `--image ubuntu-24-04-x64 --user-data presets/tauri-rig-ubuntu.yaml` and no `--preset`, since the shipped presets are Rocky/dnf. The rig builds as root, writes `/root/RIG_READY` when cloud-init finishes, and has cargo-xwin for Windows cross-builds. The exact command is in the preset's header.

## Android

SDK at `~/dev/androiddev/sdk`. AGP builds use Android Studio's bundled JDK, since the system JDK may be too new; `poc.sh check --android` prints the path. Open the project in Android Studio, or use `poc.sh build android`.

## Rules

- Never start an emulator, droplet or VM, even for a smoke test, without the user's OK. `emu` and `windows-vm` refuse without `--yes`. Show the dry run, ask, then pass `--yes`.
- Builds and `cargo check` are fine to run without asking.
- `check` never installs anything. Give the user the install line it prints.
- Keep POCs light: no test suites unless asked, a quick light review at the end.
- Don't push or create GitHub repos for a project without asking.

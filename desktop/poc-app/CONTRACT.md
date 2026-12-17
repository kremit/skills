# poc-app layout contract

Maintainer reference for how `poc.sh`, templates and recipes fit together. SKILL.md is the user-facing doc.

## Layout

```
desktop/poc-app/
  SKILL.md
  CONTRACT.md
  poc.sh                      new | check | dev | build | emu | windows-vm
  templates/
    tauri-tray/               Tauri 2 + Vue 3 + Vite tray app (Linux, Windows)
    android-compose/          Kotlin + Compose + Glance widget stub
  recipes/
    <name>/                   overlay for tauri-tray, e.g. a stream viewer
      template                one line: the template this recipe applies to
      README.md               what it adds, how to use it
      overlay/                files copied over the generated project
      cargo-deps.toml         optional: lines inserted after the `# recipe-deps` marker in src-tauri/Cargo.toml
      npm-deps.json           optional: {"dependencies": {...}, "devDependencies": {...}} merged into package.json
    notifier-ntfy.md          design notes only for now
  presets/
    tauri-rig-ubuntu.yaml     cloud-init for the digitalocean skill (--user-data)
```

## Placeholders

`poc.sh new` copies a template, applies a recipe overlay, then replaces these tokens in every text file and in path names:

| Token | Example | Rule |
|---|---|---|
| `__APP_SLUG__` | `my-app` | kebab-case, from the `new` argument |
| `__APP_NAME__` | `My App` | title-cased slug, or `--title` |
| `__APP_ID__` | `dev.poc.myapp` | `${POC_ID_PREFIX:-dev.poc}.` + slug without hyphens |
| `__APP_PKG_DIR__` | `dev.poc.myapp` | `__APP_ID__` with dots as slashes; used as a directory name in the android template |
| `__APP_RUST__` | `my_app` | slug with hyphens as underscores; Rust crate/lib name |

Projects are created under `${POC_HOME:-$HOME/dev/projects/poc}/<slug>`.

## tauri-tray recipe hooks

The template ships no-op defaults that an overlay replaces whole:

- `src-tauri/src/recipe.rs`: `pub fn setup(app: &tauri::App) -> tauri::Result<()>` and any `#[tauri::command]` fns. `lib.rs` calls `recipe::setup` and registers commands listed in the `recipe_commands!` macro defined in `recipe.rs`.
- `src/recipe/RecipeView.vue`: main window body. Settings and Debug log are template pages.
- `src/recipe/settings.js`: exports default settings fields for the recipe, merged into the template's settings form.

## Safety

`poc.sh emu` and `poc.sh windows-vm` never start an emulator or VM unless called with `--yes`. The skill must get the user's go-ahead before passing it.

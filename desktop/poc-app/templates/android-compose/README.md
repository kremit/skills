# __APP_NAME__

Native Android POC: Kotlin, Jetpack Compose (Material 3), DataStore, WorkManager, and a Glance home screen widget.

- Main tab: placeholder card and a "Send test notification" button. On Android 13+ it asks for the notification permission first.
- Settings tab: URL and poll interval, stored in DataStore. Saving a URL enqueues the periodic `PollWorker` and runs one poll now.
- `Notifier.show(title, body)`: posts to the default channel from anywhere.
- `PollWorker`: GETs the URL, logs and records the status. Android runs periodic work no more often than every 15 minutes. Use a foreground service or push (ntfy, FCM) for faster updates.
- Widget: add "__APP_NAME__" from the launcher widget picker. It shows the last poll time and a Refresh action.

Cleartext HTTP is allowed by `res/xml/network_security_config.xml` so LAN cameras and dev servers work. POC only; remove it for anything real.

## Open in Android Studio

File > Open and pick this folder. Studio writes `local.properties` with the SDK path. That file is gitignored and not part of the template.

## Build from the command line

The Gradle wrapper needs a JDK 17 and the SDK location. Use Android Studio's bundled JBR and the SDK directory:

```bash
JAVA_HOME=<studio>/jbr ANDROID_HOME=$HOME/dev/androiddev/sdk ./gradlew assembleDebug
```

For example `<studio>` is `$HOME/dev/androiddev/android-studio-2023.3`. A system JDK newer than 21 may fail with this AGP version. Without `ANDROID_HOME`, create `local.properties` containing `sdk.dir=/path/to/sdk`.

The APK lands at `app/build/outputs/apk/debug/app-debug.apk`.

## Install

```bash
adb devices
adb install -r app/build/outputs/apk/debug/app-debug.apk
adb shell am start -n __APP_ID__/.MainActivity
adb logcat -s PollWorker
```

`adb` lives in `$HOME/dev/androiddev/sdk/platform-tools`. Emulators start from Android Studio's Device Manager or `$HOME/dev/androiddev/sdk/emulator/emulator -avd <name>`.

## Layout

```
app/src/main/java/<package>/
  MainActivity.kt, PocApp.kt   entry points
  Notifier.kt                  channel and show()
  SettingsStore.kt             DataStore settings
  PollWorker.kt                WorkManager stub
  ui/                          theme, bottom nav, Main and Settings screens
  widget/                      Glance widget and receiver
gradle/libs.versions.toml      versions (AGP 8.10.1, Kotlin 2.1.21, Compose BOM 2025.05.01)
```

# Notifier recipe (planned)

Goal: webhooks or polled sources show up as native notifications on Linux (Cinnamon/GNOME via the freedesktop notification service), Windows (toasts) and Android.

## Recommended: ntfy as the hub

```
webhook / cron poller --> ntfy server (self-hosted, small droplet) --SSE--> tauri-tray notifier (desktop)
                                                                  \-------> ntfy Android app (phone, day one)
```

- The desktop sits behind NAT, so it subscribes outbound instead of accepting webhooks. Keep the inbound side on the server.
- Desktop client: `GET https://ntfy.example/<topic>/sse` or `/json` stream in Rust, reconnect with backoff, `since=<last id>` to catch up after sleep. Call the template's `notify()`, and log to the debug page.
- Auth: ntfy access tokens (`Authorization: Bearer tk_...`), stored in the keyring.
- Pollers that have no webhook: run them server side as a cron job that POSTs to the topic, so every client benefits.

## Alternatives

| Option | Good | Weak |
|---|---|---|
| ntfy | Self-host, Android app, SSE/WebSocket, simple HTTP publish | One more service to run |
| Gotify | Self-host, Android app | No iOS, WebSocket only |
| Apprise | Fans out to 100+ services | A sender, not a receiver |
| Pushover | Polished apps, no server | Paid, third party |
| Local webhook listener in the app | No server | NAT, port forwarding, laptop asleep |

## Settings page fields

Server URL, topics (list), token, quiet hours, a "click opens URL" toggle, and a test button that publishes to the topic.

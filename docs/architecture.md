# Architecture

Stillwatch has a Python recorder/inbox and an optional GNOME Shell extension. The components communicate through a private user session's D-Bus.

```mermaid
flowchart LR
    A[Desktop notification] --> B[Read-only D-Bus monitor]
    B --> R{Presentation enabled and app allowed?}
    P[Optional agent signals] --> R
    R -->|No| C[Local SQLite history]
    R -->|Yes| T[Shared capture]
    T --> C
    C --> D[GTK inbox]
    T --> E{Explicit prompt or direct ping?}
    E -->|Yes| G
    E -->|No| F[Authoritative AI classifier]
    F --> G{Important and timely?}
    G -->|No or error| C
    G -->|Yes| H[Persistent issue cooldown]
    H -->|Repeat| C
    H -->|New or severe escalation| I[Authenticated controller]
    I --> J[GNOME system modal]
    J -->|Dismiss, answer or Later| C
    C -->|Answer| W[Waiting agent]
```

The monitor observes `org.freedesktop.Notifications.Notify` and `org.gtk.Notifications.AddNotification` without replacing the notification daemon. Public-service ownership is tracked so Ubuntu's forwarding call to Shell is not archived twice. The controller connection is separate from the monitoring connection because a D-Bus monitoring connection cannot make ordinary calls.

The worker pool performs model calls off the GLib event loop. It evaluates typed choices for interruption, category and severity. Raw content never selects a shell command or action. Errors are recorded as a local status, without notification contents or credentials in the journal.

The GNOME extension subscribes to the well-known controller owner. A separate `Filtering` bus name is acquired only after the recorder becomes a D-Bus monitor in AI or satellite mode. The extension suppresses banners while this name is present. When the name disappears, GNOME resumes normal banner handling. This keeps apps that respect Do Not Disturb able to deliver notifications.

The extension uses GNOME's installed `ModalDialog` API, with severe requests ahead of ordinary attention requests. Modals wait behind existing system modals and retry if the initial grab fails. The recorder resends outstanding cards after the gate reconnects. Dismissal is written back to SQLite. A GTK modal fallback runs before the extension loads. It cannot enforce desktop-wide modality on Wayland.

## Agent and chat signals

The `agent` rule matches explicit request templates from known terminal and agent app labels. The `direct` rule recognizes direct messages and mentions from chat apps and Slack browser notifications with a matching origin line. These labels and text patterns are hints. They cannot authorize an action. The rules can request amber attention only. Messages that fail to match still receive normal triage.

Passive hooks translate selected agent events into synthetic notifications. The optional Codex listener uses the existing Unix socket and never resumes a thread. It requests the list of loaded threads and reads their metadata with `includeTurns=false`, then follows status changes. A two-second delay gives terminal notifications time to arrive and lets very short waits resolve. The recorder associates a nearby matching terminal prompt with at most one waiting session. It can withdraw only its own synthetic requests when the wait ends. The local `codex_waits` table prevents reconnects from recreating handled cards.

The Claude Code hook links its card to the waiting session’s record and the time that wait began. The recorder checks linked records every two seconds and withdraws a card when that wait ends, the process exits or its ID is reused. The local `claude_waits` table holds only unfinished waits.

The `ping` command writes through the same recorder path, including when launched over SSH without a graphical session. It serializes concurrent retries using SQLite. A local scope digest links an open request to its agent, reason, and session. Only the originating host can use `resolve` with that event's receipt. A user can still dismiss a card from any paired device.

Request details travel as an optional `request` object on the `event` operation, and an answer as an optional `response` on an ordinary `dismiss` operation. No operation kind was added, so an older peer ignores and relays both. The receiver validates them again. Malformed details are dropped and the event kept; a malformed answer still dismisses. The first valid answer to reach the originating device wins. `stillwatch wait` polls that device's database once a second.

An answered or closed ping stays in the originating database for up to seven days after it closed, even when ordinary retention would remove it. A waiting agent can then still read the result.

**Later** writes to the local `attention_snoozes` table. The `ACTIVE` filter leaves out rows until they are due, so the recorder withdraws the card and shows it again.

The recorder formats tagged agent requests at display time. The stored title and short request ID remain searchable. Optional task and action lines are plain text. A compatible desktop can resolve batches of up to 50 Codex and Claude Code event digests using `local.AgentAttention` on the session bus. The local title and location are presentation data. Neither notification text nor a project name can select a destination. An older shell can display the keyboard instructions in the ordinary card fields.

The extension owns the bus name `io.github.difflabai.Stillwatch.Cards` when it can draw request details and send `Action` signals. The recorder then shows it every card. An extension loaded before an upgrade owns only `Gate`. It keeps ordinary cards, while agent cards open in the GTK window. Without either name, the window shows everything. The recorder checks each action against the stored request and shows the card again if nothing was saved.

GNOME imports an extension's `extension.js` once per login. That file is therefore a small loader, and the card code lives in `gate.js`. The loader imports a fresh copy each time the extension is enabled, so the installer can disable and enable it to load an upgrade. The first upgrade from an extension without the loader needs a sign-out.

Both card types ignore input for a moment after a card appears, or after its main button changes. A key press during that pause extends it. The corner reminder ignores a second click on **Done** or **Dismiss** when the item under it changes.

**Open conversation** releases the modal grab and signals `OpenRequested` with the notification ID. The recorder verifies the active request and current destination, then uses the Go Mode picker and `local.SmartSwap` to navigate. A successful focus check dismisses the active card across the mesh, unless the agent is waiting for an answer. Then the recorder emits `Opened` and the request stays open. A refusal, timeout or changed target leaves the alert available. The history window can revisit an already dismissed card while the matching session is still available.

Synthetic requests carry an `agent_wait` flag across the mesh. The authority validates the app and fixed request title, then keeps a pending request eligible for presentation across offline intervals. An opt-out keeps the synthetic locator out of the model. The standard age cutoff continues to apply to ordinary desktop notifications. A resolution or dismissal received during reconciliation prevents replay of handled requests.

Cooldown identity is a normalized app/category/topic hash, with body context for generic titles and model-classified agent requests. Explicit agent prompts use the complete normalized fingerprint to distinguish two approvals with different request numbers. Repetitions are suppressed for 300 seconds. An outstanding issue keeps one modal, with severe escalation able to bypass the cooldown.

The installer copies only package files into an XDG application directory, writes a user systemd unit and launcher, and records owned files. GNOME settings changes have a separate undo ledger. Notification triage and the compact desktop profile are separate opt-ins. Uninstallation restores managed files/settings where unchanged and keeps private configuration/history.

## Shared state

Each device has a random private identity. Capture creates a UUID event and an idempotent operation. A separate pairing service exchanges ordered batches over an existing SSH login, saving per-peer cursors only after a successful transaction. Lost replies and retries cannot duplicate operations. Imported operations keep their IDs, so bidirectional replication has no echo loop.

App/title/body fingerprints use Unicode and whitespace normalization with a few explicit app-ID aliases. Matching content within 300 seconds links multiple deliveries to one inbox row. Numbers and bodies are preserved. A reminder-aware peer may supply an occurrence key so two meetings with identical text stay separate. Local-only captures have no event or operation in the shared log. Dismissal covers linked deliveries and survives reconnection through event-ID tombstones.

A satellite may mark its own fresh prompt `immediate_local` while awaiting the server. This local state cannot be sent as a classification. The authority independently applies its policy and publishes the shared decision. A successful exchange with the pinned authority records a timestamp for `sync status` and `doctor`. Failed and unrelated peer exchanges cannot refresh it.

The loaded GNOME gate observes explicit native notification dismissal before GNOME removes its source, and ignores expiration, replacement, and source shutdown. Shared handling removes matching native notifications without generating an echo acknowledgement. This hook targets the [GNOME Shell 50 notification API](https://github.com/GNOME/gnome-shell/blob/50.1/js/ui/messageTray.js); mocked tests verify hook behavior, while full session integration remains a manual check.

## Authority and delivery checks

The chosen server pins its device identity as the authority and stamps decision operations with that producer. Replicas accept only that authority's classifications; capture and monotonic dismissal remain available on either device. Changing the authority requires explicit pairing. The server recorder runs under the user manager's default target with no graphical-session PartOf dependency; user lingering keeps it alive after logout. Its D-Bus monitor handles notification-service ownership appearing again when a desktop logs in.

On the model path, a popup requires an explicit interrupt choice. Agent requests use a 0.65 probability threshold. The general threshold stays at 0.85 and severity still requires 0.85 severe probability. The GTK alert constructor obtains a Python `Gio.DBusConnection` with `Gio.bus_get_sync`. A headless constructor test exercises the real close-to-dismiss path on an isolated bus.

## Optional mobile bridge

An opt-in HTTPS service runs on the authority, bound to loopback by default. Each phone receives an independent bearer credential and pins the exact TLS certificate from a private pairing file. The server stores token hashes and accepts only capture/dismiss operations from phones; phones cannot classify. Stable operation IDs and a private Android SQLite outbox support lost-reply retries.

Phone events carry explicit per-app cloud consent, false by default. Non-consenting events receive a replicated excluded decision atomically with ingestion. Changed shared state returns as canonical snapshots so linked events share an alert and acknowledgement. Timely important decisions generate ordinary Android notifications which a watch can mirror. See [mobile setup](mobile.md) for platform limits and required real-device checks.

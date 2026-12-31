# Stillwatch

**Protect your attention. Direct it to what matters.**

Stillwatch keeps desktop notifications in a searchable inbox. In AI mode, explicit agent requests and direct chat pings can open a persistent amber card immediately. A decision model checks other notifications for events that need attention. Routine activity stays in history.

![Stillwatch history with severe events first and colored attention categories](docs/screenshots/history.png)

## What it does

- Saves notifications locally, including transient banners, with search and seven-day history.
- Puts severe events first, then other important items, then routine activity.
- Uses amber for ordinary attention requests and red for drop-everything incidents.
- Suppresses repeat interruptions for five minutes per issue. Severe escalation can break cooldown.
- Keeps one outstanding modal per issue until you dismiss or mark it handled.
- Shows what an agent needs, step by step, with a button for the right page or conversation. Your answer goes back to the waiting agent.
- Shares deduplicated events and dismissals between paired devices over SSH. Handle an event once to handle it everywhere.
- Offers an Android companion for phone capture and filtered alerts mirrored to a Pixel Watch. Phone cloud triage is off until you select apps.
- Treats Slack pings, agents needing input, downtime, and meetings within 15 minutes as examples of important events. The policy is editable.
- Offers an optional compact desktop profile: small technical fonts, a left dock, window previews, app-supplied badges, Alt+Tab window switching, and small tiling gaps.

### Attention, not alarm

An agent waiting for a sudo step gets amber. A serious active outage gets red. Neither has a timeout.

| Needs your attention | Drop everything |
| --- | --- |
| ![Amber fictional request with numbered steps, a link button, Done, Later and Can’t do this](docs/screenshots/attention.png) | ![Red fictional production outage](docs/screenshots/severe.png) |

These are actual GTK previews rendered with fictional data. Once the GNOME extension loads, attention alerts become desktop-wide system modals with a dimmed background and keyboard/input grab. The screenshots never capture other applications or a real notification database.

## Install

Linux, Python 3.10+, GTK 4, libadwaita, Python GObject bindings, Python D-Bus, and a user session bus are required. Displaying alerts requires a graphical session. The system-modal extension currently targets **GNOME Shell 50**. Release 0.4.0 is an alpha; other shell versions are not advertised as supported.

On Debian/Ubuntu, install the system dependencies:

```sh
sudo apt install python3 python3-gi python3-dbus gir1.2-gtk-4.0 gir1.2-adw-1
```

Then install as your desktop user, without sudo:

```sh
git clone https://github.com/difflabai/stillwatch.git
cd stillwatch
./install.sh --dry-run
./install.sh
~/.local/bin/stillwatch view
```

The default installation records **local history only** and leaves existing notification banners alone. It creates a user service and an application launcher. It does not read another application's credentials or notification history.

### Opt into AI triage

```sh
~/.local/bin/stillwatch enable-ai
```

Enter your NanoGPT API key at the hidden prompt. Alternatively, supply `NANOGPT_API_KEY` through your own environment. A service copy is stored in `~/.config/stillwatch/nanogpt.env` with mode `0600`; the key is never printed. NanoGPT API usage is paid from that key's account.

Stillwatch checks `excluded_apps` first. By default, two local rules recognize explicit agent requests and direct Slack or Mattermost pings. For example, a WezTerm notification titled `Question: Choose a target` opens an amber card without a model call. A browser message needs a matching Slack origin on its first body line to qualify for the direct chat rule. Ordinary channel updates and completion reports go through normal triage.

For other **new** notifications, AI mode sends the app, title, and up to 3,000 body characters to [NanoGPT's Decisions API](https://docs.nano-gpt.com/api-reference/endpoint/decisions), using `typesafe/jev-1.13` by default. The model must explicitly choose to interrupt, with a probability of at least 0.85 for most categories or 0.65 for an agent request. Red requires a severe probability of at least 0.85. Local-only history stays private when you enable AI.

### Upgrade

```sh
git pull
./install.sh
stillwatch agents status
```

Your settings and history are kept. The installer says whether you need to sign out. Coming from a version before answer buttons, sign out and back in once. Until then, agent requests open in a Stillwatch window with the same buttons. Later upgrades reload the extension without a sign-out.

If you use ping instructions, the installer also lists any agents that still have an older copy and the command to update them. Start a new agent session to pick up the change. Paired devices can be upgraded one at a time, but upgrade each one that runs agents or shows cards to get steps and answers there.

### Check desktop delivery

Run `stillwatch doctor` in your GNOME session. In AI or satellite mode, look for `recorder_filtering`, `gnome_gate`, and `app_delivery_outside_dnd`. On a satellite, `recent_server_sync` checks for a successful exchange with the pinned server during the last minute.

If you see duplicate browser banners, run `stillwatch repair` and check again. Repair re-enables the Stillwatch extension, removes its explicit GNOME disable flag, restores the inbox shortcut, and turns off Do Not Disturb. Some apps stop sending notifications in Do Not Disturb. Leave desktop delivery enabled in the browser and on sites you want to hear from.

The extension filters GNOME banners only while the recorder is listening in presentation mode. When the recorder stops, GNOME can show native banners again. If the extension hasn't loaded, log out and back in. Until then native banners can appear alongside the GTK fallback, which cannot block the entire Wayland desktop. In-page popups, browser permission prompts, and application sounds are outside GNOME's notification channel.

### Connect agents

Native desktop prompts work without installing hooks. For clients that can wait silently, install just the integrations you use on **each machine that runs agents**.

```sh
stillwatch agents install codex claude grok cursor opencode
stillwatch agents status
stillwatch doctor
stillwatch agents remove cursor  # Disconnect one client
```

| Client | What opens a card | How Stillwatch listens |
| --- | --- | --- |
| Codex | A loaded session waits for approval or input for two seconds | Read-only status events from the existing local app-server socket |
| Claude Code | Permission prompts and questions as soon as they appear, elicitation dialogs, and requests for input | `PermissionRequest` and `Notification` hooks in `~/.claude/settings.json` |
| Grok Build | Permission notifications, including plan review | `Notification` hook in `~/.grok/hooks/stillwatch.json` |
| Cursor | An explicit request to decide, confirm, or unblock work in the last response line | `afterAgentResponse` hook in `~/.cursor/hooks.json` |
| OpenCode | `permission.asked` and `question.asked` | Local plugin in `~/.config/opencode/plugins/stillwatch.js` |

A Claude Code card closes on every paired device within a few seconds once you answer the prompt in its terminal or end the session. The recorder checks the status Claude Code keeps in `~/.claude/sessions` for sessions that opened a card. Requests it can’t match to a waiting session stay until you dismiss them.

Codex needs `websockets>=15` in the Python environment running the recorder (the `codex` package extra). Check `codex_status_connected` in `stillwatch doctor`. The listener reconnects automatically and withdraws its own card when the wait ends. A terminal prompt can cover the same wait. Sessions outside the connected daemon still need desktop notifications.

Upgrading from a version without the `PermissionRequest` hook? Run `stillwatch agents install claude` once. Without it, cards wait for Claude Code's own notification, which comes at least six seconds after the prompt.

The other integrations take effect when the client loads its configuration. Start a new session if needed. `agents status` checks the files and policy. It cannot confirm a running client has loaded them. The hooks never approve, reject, or respond to a request.

Agent cards show the next step, the source device and, when available, the project and pane. A ping can also add why it matters, numbered steps, a page to open and choices.

![A fictional Cursor card asks the user to turn on a nightly backup, lists three steps and offers a link button and Done](docs/screenshots/agent-request.png)

| Button | What it does |
| --- | --- |
| **Open example.com** | Opens the page the agent linked. The button names the site. |
| **Open conversation** | Goes to the agent's terminal. See below. |
| **Done** or a choice | Answers the waiting agent and closes the card on every paired device |
| **Can’t do this** | Tells the agent to find another way |
| **Later** | Brings the card back in 15 minutes or an hour |
| **Dismiss** | Closes the card without an answer |

The answer buttons need an agent that is waiting for one, so most requests from hooks don't have them. Approvals never do.

**Enter** presses the highlighted button. On the GNOME card, **Esc** moves the request to a corner reminder, as does opening its page or conversation. It stays there until you answer it, dismiss it, choose **Later**, or the agent withdraws it. In the Stillwatch window, use the buttons. Closing the window brings the request back in 15 minutes. Cards ignore clicks and keys for a moment after they appear or change, so typing in another window can't answer one.

A request with no details, such as the one Claude Code's own prompt sends, never takes the screen or the keyboard. It goes straight to the corner with who is waiting, where, the question and choices if Claude Code asked one, and **Open conversation** when the task is known. While an older copy of the GNOME extension is still loaded, it doesn't open the Stillwatch window either. The request stays in history and still reaches paired devices.

**Open conversation** needs [Go Mode](https://github.com/255BITS/agent-attention) on the same desktop and works for Codex and Claude Code. It appears when Go Mode can match the request to one reachable session, usually in a tab opened through Go Mode. If a jump fails, the card stays available with directions.

Find closed requests in history with **Super+Shift+N**. Search for the supplied task, action, or short request ID. A live match also lets you search by conversation title, account or pane. See [agent privacy](docs/privacy.md#optional-agent-inputs).

### Ask for attention from a remote agent

Sometimes an agent asks for a sign-in or a decision in the conversation without opening a permission dialog. To teach it to ping you in that case, run this on each computer that runs agents. Choose just the clients you use.

```sh
stillwatch agents install --guidance codex claude grok cursor opencode
stillwatch agents status
```

The optional `--guidance` flag adds a marked section to each selected client's user instructions. The instructions ask the agent to explain the request in its own conversation, ping once, and close the ping when the issue is resolved. They skip routine updates and automatic permission dialogs. `stillwatch agents remove CLIENT` removes the integration and its unchanged guidance.

For a choice with two to four public options, the Codex instructions ask the agent to use one Stillwatch card and confirm the choice in chat. A click sends the answer to the waiting command. It cannot fill in a separate Codex question. If a Codex question is already open, or the answer needs free text or private details, the agent should keep it in Codex. To refresh older instructions, run `stillwatch agents install --guidance codex` where Codex runs. Existing sessions may need to reload their instructions.

An agent with shell access can also use these commands directly. Run both on the machine where it is working.

```sh
stillwatch ping codex manual --wait \
  --action "Connect the watch to its dock" --task "Set up the watch app" \
  --detail "The app can't be tested until the watch is charging." \
  --step "Put the watch on its dock" --step "Unlock the watch" \
  --link "https://example.com/watch-setup"
```

The first line is a receipt. `--wait` keeps the command running until you respond, then prints one more line:

| Output | Meaning |
| --- | --- |
| `done` | You say the step is finished. The agent should check. |
| `cannot` | You can't do it. The agent should find another way or explain. |
| `option: TEXT` | You picked one of the choices |
| `dismissed` | The alert was closed without an answer |
| `resolved` | The agent withdrew the ping or replaced it with a new one |
| `timeout` | `--timeout SECONDS` ran out first. The card stays open. Exit status 3. |

An answer only reports what you clicked. It never grants approval or permission. Approval requests have no reply buttons; decide those in the agent's own window.

Without `--wait`, the card can't send an answer. Use `stillwatch wait RECEIPT` to pick up waiting again after a timeout. `stillwatch resolve RECEIPT` closes the card when the request no longer matters, and prints the answer if there was one.

Use `approval`, `question`, `decision`, `sign-in`, or `manual` for the reason. The command accepts the five client names above, plus `chatgpt`, `grok-bot`, and `other`. If multiple headless sessions share a directory and lack session or pane identifiers, give each a separate, non-sensitive `--session` label. Repeated pings with the same client, session, and reason share a card while it is open. A ping with different details replaces it, and the earlier `--wait` ends with `resolved`.

Every detail is optional:

| Option | Use |
| --- | --- |
| `--action` | The one thing to do next, up to 96 characters |
| `--task` | A short name for the work, up to 64 characters |
| `--detail` | Why it matters or what is blocked, up to 240 characters |
| `--step` | One thing to do, in order. Up to five, 140 characters each |
| `--link` | The `https` page to open. No sign-in details, port, query or `#` part |
| `--option` | One choice for a `question` or `decision`. Two to four, 40 characters each |

These details appear on paired devices. Leave out commands, codes, credentials and private details. Stillwatch rejects text that looks like one of those and names the option at fault. If a detail is sensitive, omit it. A card without steps, a link or choices sends you to the conversation instead.

The receipt confirms local capture. Delivery to another computer requires a working [pairing](#shared-events-across-devices). An outstanding request can still alert after reconnecting. Dismissing the card on either desktop closes it on both. Dismissal never authorizes the underlying action.

**Later** hides a card for 15 minutes or an hour on this desktop only. The agent keeps waiting, and paired devices still show the card. Severe alerts can't be put off.

To check the route, run `stillwatch ping codex test` on the remote host. Look for one **Stillwatch delivery test** card on the laptop, then dismiss it. Check `stillwatch sync status` on the laptop if the card doesn't arrive.

## Use

```sh
stillwatch view                  # Search history
stillwatch demo                  # Fictional amber alert; no model call
stillwatch demo --severe         # Fictional red alert; no model call
stillwatch doctor                # Live recorder, extension, sync and Codex checks
stillwatch repair                # Restore the GNOME filter and inbox shortcut
stillwatch config               # Policy, never the API key
stillwatch disable-ai            # Local history and restore native banners
stillwatch uninstall             # Remove managed install; retain private data
```

AI mode adds **Super+Shift+N** for the inbox. **Mark handled** acknowledges an important item without deleting its history. Dismissing an attention modal acknowledges its current item. Closing the Stillwatch window does the same, except that agent requests come back in 15 minutes. A card opens a page or conversation only when you press its button. It never approves a request or runs a command.

The inbox displays 50 notifications per page to keep large archives responsive. Use **Previous** and **Next** to browse; search still covers the full retained history.

Edit `~/.config/stillwatch/config.json`, then run `systemctl --user restart stillwatch.service` (or `stillwatch-server.service` on the authority). XDG overrides are honored for configuration, application files, and history. Set `attention_rules` to `[]` for model-only triage of desktop notifications. Removing `agent` also stops synthetic agent cards. Apply the same preferences on all paired devices.

Set `"show_cards": false` on a device whose screen you don't watch. It shows no cards, windows or banners there, but still records, classifies and shares, so paired devices and the phone alert as usual. This setting is for that device only. It includes severe alerts, so keep cards on somewhere.

Set `"share_questions": true` on a device to include Claude Code's question and choices with its alerts, so paired devices can show them. It is off by default. Without it, paired devices only see that there is a question. See [privacy](docs/privacy.md).

```json
{
  "enabled": false,
  "model": "typesafe/jev-1.13",
  "threshold": 0.85,
  "category_thresholds": {"agent": 0.65},
  "attention_rules": ["agent", "direct"],
  "codex_status": false,
  "timeout_seconds": 5,
  "max_delay_seconds": 10,
  "cooldown_seconds": 300,
  "excluded_apps": []
}
```

### Shared events across devices

Install Stillwatch on each GNOME 50 device. Choose a server as the source of truth and classifier; other devices keep synced inboxes and use its decisions. An existing SSH login with verified host keys is required.

On the server:

```sh
stillwatch sync authority --label Server
loginctl enable-linger  # Keep your user server running after desktop logout
```

On each desktop replica:

```sh
stillwatch sync satellite --label Laptop
stillwatch sync pair server --authority --label Laptop  # Your existing SSH alias
stillwatch sync status
```

Both inboxes show the same events and attention state. Exact normalized app/title/body matches within five minutes merge into one item, with device labels showing where it arrived. Different bodies, numbers, and later occurrences remain separate. Each unique event is classified once on the AI device. Dismiss or mark handled on either device to close the matching attention cards on both. Offline changes catch up after reconnection; handled events are not revived by a retry.

The server owns shared classifications. A satellite can show a local amber card for a new, explicit request even while offline. Only the capture and any dismissal travel to the server. Its decision replaces the provisional state without opening a second card. Only an explicit `--authority` re-pair can replace the pinned server. With lingering enabled, `stillwatch-server.service` can classify even while its desktop is logged out.

The replica pairing service polls every two seconds over SSH. Notification content travels only between your paired devices and, when AI is enabled, from the server to NanoGPT. No public port or third-party sync server is created, and model credentials are not part of replication. Pre-existing history is not broadcast automatically. Pairing files and machine addresses remain in private runtime configuration.

Once the extension loads after logout/login, matching notifications in GNOME's native history also clear when handled, and explicit native dismissals propagate. Banner expiry and app shutdown do not count as handling. App-owned unread counts are controlled by each app and are separate from notification dismissal. Until the extension loads, shared Stillwatch history and GTK cards work; native-history dismissal integration is pending. Compatibility depends on the desktop shell: GNOME 50 is supported; COSMIC and older GNOME releases are not yet supported.

#### Accounts that only send agent alerts

Agents may run on an account that shouldn't receive your notifications. Set it up as a source instead of pairing it. On that account:

```sh
./install.sh --agent-source "Build box"
stillwatch agents install claude
```

On the desktop that should show the alerts:

```sh
stillwatch sync source user@build-box  # Your existing SSH access
```

The desktop collects that account's agent alerts and passes them to its paired devices. The account gets back only dismissals and answers for alerts it sent. It never receives other notifications or history, runs no services, and keeps its desktop settings. The desktop accepts nothing else from it.

### Android, GrapheneOS and Pixel Watch

The [Android companion](docs/mobile.md) forwards phone notifications to your authoritative server and receives selected alerts from the shared inbox. Phone content stays out of the decision model until you opt individual apps in. The companion itself needs no Google Play services.

To put Stillwatch before your watch, enable watch mirroring for **Stillwatch** and disable mirroring for the original apps. Keep their phone notifications enabled for capture. A shared acknowledgement closes matching Stillwatch alerts and clearable original phone notifications.

This is an early mobile alpha. The APK builds and the TLS protocol has integration tests; phone sleep, Pixel Watch mirroring and watch dismissal require real-device validation. Android limits capture of sensitive content and other profiles. See [setup and limitations](docs/mobile.md) before replacing existing watch routing.

### Compact workspace profile

```sh
stillwatch profile apply
stillwatch profile apply --terminal  # Also adjust an existing Kitty config
stillwatch profile apply --quiet-crash-reports  # Optional Ubuntu crash-popup quieting
stillwatch profile restore
```

This is separate from notification installation. It preserves vertical space with a left-side dock and skips optional extension settings that are not installed. Changes are recorded for restoration; later user edits to GNOME settings are preserved. The Kitty option saves the prior config and requires a reload.

## Privacy and behavior

Local state is in `~/.local/state/stillwatch/history.sqlite3`, with a `0700` directory and `0600` database. Ordinary history is bounded to seven days / 1,000 entries; unhandled important items remain until acknowledged. Installation backups, keys, and policy are local runtime files, never repository assets.

The desktop recorder monitors notification interfaces and relevant service ownership changes. It avoids counting Ubuntu's forwarded notification call twice. Optional agent integrations provide additional signals. Notification text is displayed as plain text and never executed.

Classification runs asynchronously with four workers and a bounded queue. API errors and queue overload keep messages in history with a review label. Important decisions that arrive more than ten seconds late appear at the top of history without a stale popup. Cooldowns survive service restarts. Issue matching uses app, category, normalized topic, and context for generic titles; differently worded reports can be separate issues.

AI classification can be wrong. Stillwatch's AI mode deliberately suppresses native banners, so it should not be the sole channel for emergency or production-critical alerting. Local-only mode keeps existing native banners.

## Development

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -v
node --input-type=module --check < src/stillwatch/resources/extension/extension.js
node --input-type=module --check < src/stillwatch/resources/extension/gate.js
node tests/test_extension.mjs
node tests/test_loader.mjs
node tests/test_opencode.mjs
dbus-run-session -- /usr/bin/python3 tests/gui_constructor.py
dbus-run-session -- /usr/bin/python3 tests/bus_recorder.py
dbus-run-session -- /usr/bin/python3 tests/gui_history.py
dbus-run-session -- /usr/bin/python3 tests/gui_agent_cards.py
/usr/bin/python3 tests/gui_window.py  # Private headless GNOME Shell
tests/shell/run.sh                    # The same for the GNOME cards; needs GNOME Shell 50
PYTHONPATH=src python3 scripts/screenshots.py
python3 -m build
```

Tests cover typed responses, severity thresholds, privacy permissions, retention, search, priority ordering, cooldown boundaries, restart persistence, escalation, settings restoration, deduplication, bidirectional dismissal, offline recovery, lost replies, authority pinning, native dismissal hooks, and the real Python/Gio alert constructor. CI has no API key and makes no model requests. Screenshot generation uses an isolated temporary state directory and fictional fixtures. `tests/shell/run.sh` draws and drives the cards in a private GNOME Shell 50. CI doesn't run it or `gui_window.py`, so run both after changing a card. Also check the extension in a real desktop session before a release. See [architecture](docs/architecture.md) and [privacy](docs/privacy.md).

MIT licensed. Created by [mikkel](https://github.com/mikkel), published under [difflabai](https://github.com/difflabai).

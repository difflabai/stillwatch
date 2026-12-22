# Privacy

The source package contains code, fictional fixtures, screenshots of those fixtures, and public creator attribution. It contains no API keys, exported settings, real notifications, private account identifiers, or machine-specific configuration.

## Local-only mode

Local-only installation does not call a model or upload history. The recorder stores desktop notification app/title/body text in the user's local state directory. This can include sensitive notification content, so the directory is mode `0700` and the database is mode `0600`. Ordinary records expire after seven days or the 1,000-entry bound. Important, unhandled records are retained until handled. The app's Clear History action removes saved messages.

## AI mode

AI mode is explicit opt-in. The authority first checks exclusions and the configured attention rules. Matching rule-based requests need no cloud call. For other new events, the app, title, body, local clock context, and configured criteria are sent to `https://nano-gpt.com/api/v1/decisions`. Bodies are capped at 3,000 characters for classification. Provider retention depends on NanoGPT and the upstream model.

`excluded_apps` accepts case-insensitive shell-style patterns matching the notification's app label or GTK app ID. Desktop events excluded at capture and local-only history have no shared delivery record. They cannot be queued for a future peer or model. An event that reaches the server from a peer is already shared. An exclusion on the server prevents classification there. Configure sensitive apps on each device where they run.

## Optional agent inputs

The Claude Code, Grok, and Cursor hooks read agent-supplied JSON on standard input. The Cursor hook checks the last line of a response for a specific request. The OpenCode plugin passes the event type, session and request identifiers, and directory. Stillwatch discards the raw hook payload, apart from Claude Code questions, described below. The recorder keeps a display label, request kind, source device, short digest, and when available a project directory basename and tmux pane. These labels can identify a project. They appear on cards and replicate to paired devices. For Claude Code, the hook and recorder also read the session’s status record in `~/.claude/sessions`, never its transcript. The path to that record and the start time of the wait stay in a local table until the wait ends. A digest of the session identifier also stays local so Go Mode can find the conversation.

When Claude Code asks a multiple-choice question, the hook also keeps the first question and its choice labels, shortened, so the card can show them. They stay in a local table and reach the GNOME card over that user's session bus. They are never searchable in history or sent to a model, and are deleted when the card closes. They stay on the device where the question was asked unless you set `share_questions` there. That adds them to the shared event, so all paired devices receive them. Each device removes them from its table and its sync log when the card closes. A paired device running an older version ignores them but keeps its log entry until the notification expires. Commands, plans and permission details are not kept.

The optional Codex listener reads loaded session metadata through the local Unix socket. Metadata can include a preview, which is discarded. The listener does not request turns, resume threads, or answer approval requests. Its local wait table contains hashed thread identifiers and references to the corresponding events. `stillwatch agents remove codex` stops the listener.

Synthetic requests use the local agent rule. An updated server with this rule disabled excludes tagged requests from classification. A separate native terminal or app notification can contain actual prompt text. It follows ordinary desktop capture, sharing, and classification rules. Disabling an integration leaves previously recorded history intact.

The explicit `ping` command accepts a fixed client name and reason. It never requires the original prompt. It chooses a local session identifier from an optional `--session` label, a known client environment variable, the tmux pane, or the current directory. The local database stores a deduplication digest. The raw identifier and digest stay out of the shared event. The receipt is a Stillwatch event ID and cannot grant agent permissions.

Optional `--action` and `--task` labels are part of the searchable notification body. `--detail`, `--step`, `--link` and `--option` are stored beside it and shown on the card. All of them can appear in shell history and replicate to paired devices, but these four details are never sent to the decision model. Use short, public descriptions. The format checks cannot detect every secret. Omit the labels and details for private requests. Stillwatch does not extract the next step from a conversation.

A link must be a plain `https` page address. Stillwatch never opens it without a click.

When you answer a card, the choice, its option number and the time are stored and shared with paired devices so the waiting agent can read them. An answer reports a click. It cannot approve a request or grant a permission. **Later** is stored on this desktop only.

On desktops with compatible Go Mode support, Stillwatch can ask the local Agent Attention service to match a digest of a Codex or Claude Code event to a task. Go Mode can supply the conversation title, account and pane for display on this desktop. Stillwatch does not add that lookup result to history or sync it to other devices. Choosing **Open conversation** can focus the terminal and reattach a tab to an existing remote session. It cannot send a reply or grant approval.

Installing hooks alone leaves agent instructions untouched. `agents install --guidance` also updates the selected clients' instruction files. The default paths are `~/.codex/AGENTS.md`, `~/.claude/CLAUDE.md`, `~/.grok/AGENTS.md`, `~/.config/opencode/AGENTS.md`, and `~/.cursor/rules/stillwatch.mdc`. The installer preserves existing instructions and refuses to replace a symlink or an unrelated Cursor rule.

## Credentials and diagnostics

The API key is read from `NANOGPT_API_KEY` or Stillwatch's own private credential file. The installer never scans unrelated environment files, processes, keyrings or applications to find a key. Keys are not placed in command arguments, notification text, screenshot fixtures, logs or repository assets.

Diagnostics log error types rather than notification contents. Both screenshot generation and automated tests use isolated, temporary state directories. Screenshot generation renders only the app's own widget tree and never captures the user's entire desktop.

Uninstallation retains local history, policy and credentials. Remove those files yourself after closing the apps if you also want to remove private state. XDG environment overrides determine the exact directories; the default locations are `~/.config/stillwatch` and `~/.local/state/stillwatch`.

## Paired devices

Pairing explicitly shares notifications recorded after installation, their classifications, device labels, and dismissal state over an existing authenticated SSH connection. Both devices keep their own local SQLite copy. The AI key is read only by the chosen authoritative server and is never part of replication. Only that device makes model requests; satellites do not require a cloud key. Moving an existing deployment's authority requires a separate, explicit credential setup on the new server.

Private `pairing.json` contains SSH host aliases or addresses; it is never a repository asset. SSH runs with batch authentication and strict host-key checking, without a public listener or third-party relay. The shared operation log obeys notification retention. Small event-ID dismissal tombstones remain to prevent old offline deliveries from reviving an acknowledged event; they contain no message text. Old unshared history is not exported automatically when pairing.

An account added with `stillwatch sync source` is not a paired device. It sends agent alerts and receives only the dismissals and answers for alerts it sent. The collecting device starts every connection, pins the account's device ID, and discards anything other than that device's agent alerts and their dismissals.

## Optional Android companion

Phone capture requires Android notification access. Its app-private SQLite outbox contains notification text. Each captured event records per-app cloud consent; the initial allowlist is empty. Non-consenting content is synced only to paired private computers and excluded from model classification. Selecting an app allows new content to use the server's existing NanoGPT policy.

The optional mobile API binds only to loopback by default. Using a private network address is explicit configuration. Pairing JSON contains an independent bearer credential and exact TLS certificate fingerprint; it is private runtime data, never an APK or repository asset. The server stores token hashes, Android encrypts its token with a Keystore key, and app backup is disabled. HTTPS pinning validates the paired server without registering a public certificate. Notification text and credentials are not logged. The app does not collect telemetry or require Google Play.

Phone cloud exclusions affect newly captured events and do not erase existing shared copies. Android can redact protected content and restrict profiles. Queued offline phone content can grow until connectivity returns; uninstalling removes phone-local state but not shared copies. See [mobile limitations](mobile.md).

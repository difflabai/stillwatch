"""Narrow, local delivery rules for prompts that already identify their purpose."""
import fnmatch
import re
import time
import unicodedata

from . import mesh

DEFAULT_RULES = ('agent', 'direct')
TERMINALS = {
    'wezterm', 'org.wezfurlong.wezterm', 'kitty', 'alacritty', 'ghostty',
    'com.mitchellh.ghostty', 'gnome terminal', 'gnome-terminal', 'org.gnome.terminal',
    'org.gnome.console', 'org.gnome.ptyxis',
}
AGENTS = {
    'codex', 'openai codex', 'chatgpt', 'com.openai.codex', 'com.openai.chatgpt',
    'claude', 'claude code', 'com.anthropic.claude', 'opencode', 'open code',
    'cursor', 'cursor agent', 'grok', 'grok bot', 'grok build',
}
BROWSERS = {'brave', 'chromium', 'google chrome', 'firefox', 'org.mozilla.firefox'}
CHAT = {'slack', 'mattermost', 'mattermost-desktop', 'mattermost desktop'}

# Match the notification templates, not mentions of agents or the word "urgent"
# in an arbitrary web page, shell command, or completion summary.
PROMPT = re.compile(
    r'^(?:(?:question|plan mode prompt)\s*:\s*\S|codex wants to edit \S'
    r'|(?:approval|permission|input|user input|decision) '
    r'(?:required|requested|needed)(?:$|[\s:!.–—-])|awaiting (?:your )?(?:approval|input)\b'
    r'|(?:waiting for|needs?) (?:your )?(?:approval|input|permission|answer|decision)\b)'
)
AGENT_WAITING = re.compile(
    r'(?:^|\s)(?:is waiting for you|needs your (?:approval|input|permission|answer|decision)'
    r'|has a question for you|is waiting for your (?:approval|input|answer|decision))[.!…]?$'
)
DIRECT = re.compile(
    r'(?:^|: )(?:direct message|new direct message|new message from \S+)(?:$|[:!\s])'
    r'|\bmentioned you(?:$| in |:|!)'
)
SLACK_ORIGIN = re.compile(r'(?:https?://)?(?:[a-z0-9-]+\.)*slack\.com/?')


def normalized(text):
    return ' '.join(unicodedata.normalize('NFKC', text).casefold().split())


def excluded(app, policy):
    return any(fnmatch.fnmatchcase(app.casefold(), pattern.casefold())
               for pattern in policy.get('excluded_apps', []))


def priority(app, title, body, policy):
    """Return an amber category or None to leave the normal classifier in charge."""
    rules = policy.get('attention_rules', DEFAULT_RULES)
    if not rules or excluded(app, policy):
        return None
    source = mesh.app_name(app)
    heading = normalized(title)
    if 'agent' in rules and source in AGENTS | TERMINALS:
        if PROMPT.match(heading):
            return 'agent'
        if source in AGENTS and (AGENT_WAITING.search(heading) or
                                 PROMPT.match(normalized(body.partition('\n')[0]))):
            return 'agent'
    if 'direct' in rules and DIRECT.search(heading):
        if source in CHAT or (source in BROWSERS and
                              SLACK_ORIGIN.fullmatch(normalized(body.partition('\n')[0]))):
            return 'slack'
    return None


def route(db, ident, app, title, body, received, policy, *, local=False):
    """Resolve an explicit prompt before queuing a model call.

    A replica can present its own new priority event while offline. That local
    state never travels as a decision and is replaced by the server's verdict.
    """
    from .decision import allow_alert, issue_key
    category = priority(app, title, body, policy)
    if not category:
        return False
    # An approval for a different session, path, or build number must not
    # disappear behind another open approval. Exact retries already coalesce.
    key = (mesh.fingerprint(app, title, body) if category == 'agent'
           else issue_key(app, title, category, body))
    if not policy.get('enabled') or not mesh.can_classify(db):
        if (local and policy.get('present_attention') and
                allow_alert(db, key, 'attention', policy.get('cooldown_seconds', 300))):
            db.execute("UPDATE notifications SET decision='immediate_local', category=?, issue_key=? "
                       "WHERE id=? AND decision='unclassified' AND attention_dismissed=0",
                       (category, key, ident))
        return False
    if time.time() - received > policy.get('max_delay_seconds', 10):
        decision = 'immediate_delayed'
    elif allow_alert(db, key, 'attention', policy.get('cooldown_seconds', 300)):
        decision = 'immediate'
    else:
        decision = 'immediate_repeat'
    mesh.publish_decision(db, ident, decision, None, category, 'attention', key)
    return True

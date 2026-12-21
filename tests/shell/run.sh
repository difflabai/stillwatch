#!/bin/bash
# Manual check: draw and drive the cards in a real, private, headless GNOME
# Shell 50. Needs gnome-shell, dbus-run-session, GTK 4 and Python GObject.
# Nothing here touches the live session, its bus or Stillwatch's own data.
#
#   tests/shell/run.sh            prints PASS and the screenshot directory
set -euo pipefail
umask 077
here="$(cd "$(dirname "$0")" && pwd)"
if [[ "${1:-}" != "--private" ]]; then
    base=$(mktemp -d "${TMPDIR:-/tmp}/stillwatch-shell-XXXXXXXX")
    # Wayland socket paths must stay short, whatever TMPDIR is.
    runtime=$(mktemp -d "${XDG_RUNTIME_DIR:-/tmp}/sw-XXXXXX")
    # The document portal mounts a folder in there and may outlive the shell.
    trap 'fusermount3 -uz "$runtime/doc" 2>/dev/null || true; rm -rf "$runtime"' EXIT
    export TEST_ROOT="$base" STILLWATCH_SHELL_TEST=private
    export HOME="$base/home" XDG_CONFIG_HOME="$base/config" XDG_STATE_HOME="$base/state" \
        XDG_CACHE_HOME="$base/cache" XDG_DATA_HOME="$base/data" XDG_RUNTIME_DIR="$runtime"
    mkdir -p "$HOME" "$XDG_CONFIG_HOME" "$XDG_STATE_HOME" "$XDG_CACHE_HOME" "$XDG_DATA_HOME" "$base/shots"
    unset DISPLAY WAYLAND_DISPLAY GNOME_SETUP_DISPLAY XAUTHORITY DBUS_SESSION_BUS_ADDRESS SESSION_MANAGER GNOME_SHELL_SESSION_MODE
    export GSETTINGS_BACKEND=keyfile LIBGL_ALWAYS_SOFTWARE=true GDK_BACKEND=wayland GSK_RENDERER=cairo \
        XDG_CURRENT_DESKTOP=GNOME XDG_SESSION_TYPE=wayland GIO_USE_VFS=local
    dbus-run-session -- "$here/run.sh" --private >"$base/driver.log" 2>&1 || { tail -40 "$base/driver.log"; }
    grep 'STILLWATCH-TEST' "$base/shell.log" || true
    cat "$base/result" 2>/dev/null || { tail -30 "$base/shell.log"; exit 1; }
    echo "Screenshots: $base/shots"
    grep -qx PASS "$base/result"
    exit
fi
[[ "$STILLWATCH_SHELL_TEST" == private && "$HOME" == "$TEST_ROOT/home" && "$GSETTINGS_BACKEND" == keyfile ]]
base=$TEST_ROOT
dest="$XDG_DATA_HOME/gnome-shell/extensions"
driver="$dest/stillwatch-test@example.com"
mkdir -p "$dest" "$driver" "$XDG_DATA_HOME/applications"
cp -R "$here/../../src/stillwatch/resources/extension" "$dest/stillwatch@difflabai"
cp "$here/driver.js" "$driver/extension.js"
echo '{"name":"Card check","description":"Local test","shell-version":["50"],"version":1,"uuid":"stillwatch-test@example.com","session-modes":["user","unlock-dialog"]}' >"$driver/metadata.json"
# A stand-in browser that writes down what it was asked to open.
cat >"$base/browser" <<APP
#!/bin/sh
printf '%s\n%s\n' "\$1" "\${XDG_ACTIVATION_TOKEN:+token}" >"$base/opened.tmp"
mv "$base/opened.tmp" "$base/opened"
exec python3 "$here/window.py" "\$1"
APP
chmod +x "$base/browser"
cat >"$XDG_DATA_HOME/applications/test-browser.desktop" <<APP
[Desktop Entry]
Type=Application
Name=Test browser
Exec=$base/browser %u
MimeType=x-scheme-handler/https;
StartupNotify=true
APP
printf '[Default Applications]\nx-scheme-handler/https=test-browser.desktop\n' >"$XDG_CONFIG_HOME/mimeapps.list"
gsettings set org.gnome.shell disable-user-extensions false
gsettings set org.gnome.shell welcome-dialog-last-shown-version "'100.0'"
gsettings set org.gnome.shell enabled-extensions "['stillwatch@difflabai','stillwatch-test@example.com']"
gnome-shell --headless --virtual-monitor "${MONITOR:-1280x800}" --wayland-display=stillwatch-test --no-x11 --mode=user >"$base/shell.log" 2>&1 &
shell=$!
export WAYLAND_DISPLAY=stillwatch-test
client=
cleanup() {
    kill $client "$shell" 2>/dev/null || true
    wait 2>/dev/null || true
}
trap cleanup EXIT
for _ in {1..900}; do
    if [[ -z "$client" && -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY" ]]; then
        python3 "$here/window.py" &
        client=$!
    fi
    [[ -f "$base/result" ]] && exit 0
    kill -0 "$shell" 2>/dev/null || break
    sleep 0.2
done
tail -30 "$base/shell.log"
exit 1

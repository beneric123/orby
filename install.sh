#!/bin/bash
set -e

# -- Colors -------------------------------------------------------------------
BOLD='\033[1m' DIM='\033[2m' RESET='\033[0m'
GREEN='\033[0;32m' CYAN='\033[0;36m' YELLOW='\033[0;33m' RED='\033[0;31m'

check() { printf "  ${GREEN}+${RESET} %s\n" "$1"; }
skip()  { printf "  ${DIM}-${RESET} ${DIM}%s${RESET}\n" "$1"; }
step()  { printf "\n${CYAN}==>${RESET} ${BOLD}%s${RESET}\n" "$1"; }
warn()  { printf "  ${YELLOW}!${RESET} %s\n" "$1"; }
fail()  { printf "  ${RED}x${RESET} %s\n" "$1"; exit 1; }

# config.env helpers: cfg_get KEY prints the current value; cfg_set KEY VALUE rewrites
# the line only when the value changed (file is created mode 600).
cfg_get() { grep -m1 "^$1=" "$ORBY_DIR/config.env" 2>/dev/null | cut -d= -f2- || true; }
cfg_set() {
    [[ "$(cfg_get "$1")" == "$2" ]] && return 0
    ( umask 077; touch "$ORBY_DIR/config.env" )
    sed -i "/^$1=/d" "$ORBY_DIR/config.env"
    printf '%s=%s\n' "$1" "$2" >> "$ORBY_DIR/config.env"
}

# Resolve repo directory (where this script lives)
REPO_DIR="$(cd "$(dirname "$0")" && pwd)"
ORBY_DIR="$HOME/.orby"

# -- Banner -------------------------------------------------------------------
clear
cat << 'BANNER'

               =================
            =======--===============
           ====-        :============
          ====:          .============
          +===.-* +-      -===========        ___         _
       +++ ===.           -==========        / _ \  _ __ | |__  _   _
       ++++ ==-.         .========== ++     | | | || '__|| '_ \| | | |
      ++++++ ===.      .============++++    | |_| || |   | |_) | |_| |
      +++++++ ===================== +++++    \___/ |_|   |_.__/ \__, |
     +++++++++ =================== ++++++                       |___/
     ++++++++++ =================+++++++++
          +++++ +================ +++++++++
                 =============== ++++++++++
                  =============  ++
                   ===========+
                    +=========
                     ========
                      =======
                        +=+
BANNER
printf "${DIM}  Slack DM bridge to Claude Code sessions in herdr${RESET}\n"
printf "${DIM}  ────────────────────────────${RESET}\n\n"

# -- Step 0: Symlink ----------------------------------------------------------
step "Installation"

if [[ "$REPO_DIR" != "$ORBY_DIR" ]]; then
    if [[ -L "$ORBY_DIR" ]]; then
        skip "~/.orby symlink exists"
    elif [[ -d "$ORBY_DIR" ]]; then
        warn "~/.orby already exists as a directory"
        printf "  ${DIM}Backing up to ~/.orby.bak${RESET}\n"
        mv "$ORBY_DIR" "$HOME/.orby.bak"
        ln -s "$REPO_DIR" "$ORBY_DIR"
        check "Symlinked $REPO_DIR -> ~/.orby"
    else
        ln -s "$REPO_DIR" "$ORBY_DIR"
        check "Symlinked $REPO_DIR -> ~/.orby"
    fi
else
    skip "Already running from ~/.orby"
fi

# -- Step 1: Python -----------------------------------------------------------
step "Python dependencies"

if ! command -v python3 &>/dev/null; then
    fail "python3 not found. Install Python 3.10+ first."
fi

PY_VER=$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')
check "Python $PY_VER"

if [[ ! -d "$ORBY_DIR/.venv" ]]; then
    python3 -m venv "$ORBY_DIR/.venv"
    check "Created virtualenv"
else
    skip "Virtualenv exists"
fi

"$ORBY_DIR/.venv/bin/pip" install -q --upgrade pip
"$ORBY_DIR/.venv/bin/pip" install -q -r "$ORBY_DIR/requirements.txt"
check "Installed dependencies"

# -- Step 2: Slack App --------------------------------------------------------
step "Slack App configuration"

SKIP_SLACK=""
if [[ -f "$ORBY_DIR/config.env" ]] && grep -q "SLACK_BOT_TOKEN" "$ORBY_DIR/config.env"; then
    skip "config.env already exists"
    printf "  "
    read -p "Reconfigure? [y/N] " reconf
    [[ "$reconf" =~ ^[Yy]$ ]] || SKIP_SLACK=true
fi

if [[ -z "$SKIP_SLACK" ]]; then
    OLD_APP="$(cfg_get SLACK_APP_TOKEN)"; OLD_BOT="$(cfg_get SLACK_BOT_TOKEN)"
    printf "\n"
    printf "  ${BOLD}Create a Slack App (one-time setup):${RESET}\n\n"
    printf "  ${DIM}1.${RESET} Go to ${CYAN}https://api.slack.com/apps${RESET}\n"
    printf "  ${DIM}2.${RESET} Create New App > From scratch > name it ${BOLD}Orby${RESET}\n"
    printf "  ${DIM}3.${RESET} Settings > ${BOLD}Socket Mode${RESET} > Enable > name token 'orby' > Generate\n"
    printf "\n"
    read -rsp "  SLACK_APP_TOKEN (xapp-...)${OLD_APP:+ [Enter keeps current]}: " APP_TOKEN
    echo
    APP_TOKEN="${APP_TOKEN:-$OLD_APP}"

    printf "  ${DIM}4.${RESET} OAuth & Permissions > add ${BOLD}Bot Token Scopes${RESET}:\n"
    printf "     ${DIM}chat:write  im:history  im:read  im:write${RESET}\n"
    printf "     ${DIM}files:read  reactions:write${RESET}\n"
    printf "  ${DIM}5.${RESET} Install App to Workspace > copy Bot User OAuth Token\n"
    printf "\n"
    read -rsp "  SLACK_BOT_TOKEN (xoxb-...)${OLD_BOT:+ [Enter keeps current]}: " BOT_TOKEN
    echo
    BOT_TOKEN="${BOT_TOKEN:-$OLD_BOT}"

    printf "  ${DIM}6.${RESET} Event Subscriptions > Enable > Subscribe to bot events:\n"
    printf "     ${DIM}message.im${RESET}\n"
    printf "  ${DIM}7.${RESET} App Home > Messages Tab > check 'Allow users to send...'\n"
    printf "\n"
    read -p "  Press Enter when done... "
    echo

    cfg_set SLACK_BOT_TOKEN "$BOT_TOKEN"
    cfg_set SLACK_APP_TOKEN "$APP_TOKEN"
    check "Saved tokens to config.env"
fi

# -- Step 3: Preferences ------------------------------------------------------
step "Preferences"

printf "\n"
CUR_CWD="$(cfg_get ORBY_DEFAULT_CWD)"; CUR_CWD="${CUR_CWD:-$HOME}"
read -p "  Default working directory [$CUR_CWD]: " DEFAULT_CWD
DEFAULT_CWD="${DEFAULT_CWD:-$CUR_CWD}"

NOTIFY_USER="$(cfg_get ORBY_NOTIFY_USER)"
while true; do
    read -p "  Your Slack member ID (ORBY_NOTIFY_USER, e.g. U0XXXXXXX; Profile > ... > Copy member ID)${NOTIFY_USER:+ [$NOTIFY_USER]}: " IN_USER
    NOTIFY_USER="${IN_USER:-$NOTIFY_USER}"
    [[ -n "$NOTIFY_USER" ]] && break
    warn "ORBY_NOTIFY_USER is required: with no owner the bot ignores every message"
done

sed -i '/^ORBY_PERMISSION_MODE=/d' "$ORBY_DIR/config.env" 2>/dev/null || true
cfg_set ORBY_DEFAULT_CWD "$DEFAULT_CWD"
cfg_set ORBY_NOTIFY_USER "$NOTIFY_USER"
chmod 600 "$ORBY_DIR/config.env"
check "Preferences saved"

# -- Step 4: Claude Code hooks ------------------------------------------------
step "Claude Code hooks"

HOOKS_FAILED=""
CLAUDE_SETTINGS="$HOME/.claude/settings.json"
HOOK_CMD="$ORBY_DIR/.venv/bin/python3 $ORBY_DIR/hooks/notify.py"

HOOKS_PY='
import json, os, sys, tempfile
settings_path, hook_cmd, mode = sys.argv[1:4]
settings_path = os.path.realpath(settings_path)
def bail(msg):
    print(f"ERROR: {settings_path}: {msg}; left untouched", file=sys.stderr)
    sys.exit(2)
try:
    with open(settings_path) as f:
        settings = json.load(f)
except FileNotFoundError:
    settings = {}
except json.JSONDecodeError as e:
    bail(f"not valid JSON ({e})")
if not isinstance(settings, dict):
    bail("top level is not a JSON object")
hooks = settings.setdefault("hooks", {})
if not isinstance(hooks, dict):
    bail("hooks is not an object")
missing = []
for event in ["Stop", "Notification", "SessionEnd", "PreToolUse"]:
    event_hooks = hooks.setdefault(event, [])
    if not isinstance(event_hooks, list):
        bail(f"hooks.{event} is not a list")
    existing_cmds = [h.get("command", "") for group in event_hooks for h in group.get("hooks", [])]
    if any("notify.py" in c for c in existing_cmds):
        continue
    missing.append(event)
    if mode == "add":
        hook_entry = {"type": "command", "command": f"{hook_cmd} --event {event}", "async": True}
        event_hooks.append({"matcher": "", "hooks": [hook_entry]})
if mode == "add" and missing:
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(settings_path) or ".", prefix=".settings.")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(settings, f, indent=2, ensure_ascii=False)
            f.write("\n")
        if os.path.exists(settings_path):
            os.chmod(tmp, os.stat(settings_path).st_mode & 0o777)
        os.replace(tmp, settings_path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
print(" ".join(missing))
'

if ! MISSING_HOOKS="$(python3 -c "$HOOKS_PY" "$CLAUDE_SETTINGS" "$HOOK_CMD" check)"; then
    HOOKS_FAILED=1
    warn "Skipping hooks: fix $CLAUDE_SETTINGS and re-run install.sh"
elif [[ -z "$MISSING_HOOKS" ]]; then
    skip "All Orby hooks already configured in settings.json"
else
    printf "  ${DIM}Add Orby hooks (missing: $MISSING_HOOKS) to ~/.claude/settings.json?${RESET}\n"
    printf "  ${DIM}(hooks post watched sessions' pings and replies to Slack)${RESET}\n\n"
    read -p "  Add hooks? [Y/n] " ADD_HOOKS
    if [[ ! "$ADD_HOOKS" =~ ^[Nn]$ ]]; then
        mkdir -p "$HOME/.claude"
        python3 -c "$HOOKS_PY" "$CLAUDE_SETTINGS" "$HOOK_CMD" add >/dev/null || { HOOKS_FAILED=1; fail "Could not update $CLAUDE_SETTINGS"; }
        check "Hooks added to settings.json: $MISSING_HOOKS"
    else
        HOOKS_FAILED=1
        warn "Hooks not added; missing events: $MISSING_HOOKS"
    fi
fi

# -- Step 5: Watch commands --------------------------------------------------
step "Watch commands"
"$ORBY_DIR/.venv/bin/python3" "$ORBY_DIR/watch.py" install-commands || \
    warn "Could not install the slash commands; run watch.py install-commands yourself"

# -- Step 6: Verify -----------------------------------------------------------
step "Verifying installation"

"$ORBY_DIR/.venv/bin/python3" -c "from slack_bolt.app.async_app import AsyncApp" && check "slack-bolt OK" || fail "slack-bolt import failed"

# -- Step 7: Service ----------------------------------------------------------
step "systemd user service"

UNIT_DIR="$HOME/.config/systemd/user"
if [[ -f "$UNIT_DIR/orby.service" ]]; then
    skip "orby.service already installed"
else
    printf "\n"
    read -p "  Install deploy/orby.service to $UNIT_DIR? [Y/n] " ADD_UNIT
    if [[ ! "$ADD_UNIT" =~ ^[Nn]$ ]]; then
        mkdir -p "$UNIT_DIR"
        cp "$REPO_DIR/deploy/orby.service" "$UNIT_DIR/orby.service"
        check "Installed orby.service"
    fi
fi

# -- Done ---------------------------------------------------------------------
printf "\n"
printf "  ${GREEN}────────────────────────────────────────${RESET}\n"
if [[ -n "$HOOKS_FAILED" ]]; then
    printf "  ${YELLOW}${BOLD}Orby is installed, but Claude Code hooks are NOT configured: fix settings.json and re-run install.sh${RESET}\n"
else
    printf "  ${GREEN}${BOLD}Orby is installed.${RESET}\n"
fi
printf "  ${GREEN}────────────────────────────────────────${RESET}\n\n"
printf "  ${BOLD}Start it:${RESET}\n"
printf "    ${GREEN}systemctl --user daemon-reload${RESET}\n"
printf "    ${GREEN}systemctl --user enable --now orby${RESET}\n"
printf "\n"
printf "  ${BOLD}Then:${RESET}\n"
printf "    ${GREEN}systemctl --user status orby${RESET}     Check if running\n"
printf "    ${GREEN}systemctl --user stop orby${RESET}       Stop the bot\n"
printf "    ${GREEN}journalctl --user -u orby${RESET}        Service log (file log: ~/.orby/orby.log)\n"
printf "\n"
printf "  ${BOLD}In Slack (DM with Orby):${RESET}\n"
printf "    a message               Start a Claude session in herdr\n"
printf "    ${CYAN}!sessions${RESET}               List watched and Orby-started sessions\n"
printf "    in a session's thread:  ${CYAN}!screen  !stop  !status  !kill${RESET}\n"
printf "\n"

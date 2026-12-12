```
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
```

# Orby

A single-user Slack bot that connects your Slack DM to Claude Code sessions running in herdr terminals. It types your replies into the session, lets sessions message you, and starts new sessions from a DM.

## How It Works

Orby runs as a Slack bot over Socket Mode (outbound TLS only, no public URL). It acts only on direct messages from the owner (`ORBY_NOTIFY_USER`) and drives terminals through `hc`, the herdr CLI. There are three flows.

**1. Reply in a watched thread.** Each watched session has a Slack thread. Your reply there is typed into the session's terminal, as if you typed it. A white check mark on your message means it was delivered; no check mark means it was not, so resend. Delivery can take up to a minute if the terminal holds a half-typed draft.

**2. A session messages you.** `/watch` (or `watch.py say -- "<text>"` from inside a session) posts to the session's thread. Replies in that thread come back as input (flow 1).

**3. A top-level DM starts a session.** Send a message that is not a command and Orby starts `claude --permission-mode auto` in a new herdr terminal named `orby-<slug>` (in the herdr space of the workspace named by `ORBY_HERDR_WORKSPACE` when it exists, else `ORBY_HERDR_SPACE`), using `ORBY_DEFAULT_CWD`. The session runs under your existing Claude Code settings (`~/.claude/settings.json`: auto-mode rules and blocked commands still apply). The thread under your DM is that session's thread; its final message of each turn is posted in full (up to 8 Slack messages). Until a just-started session's id resolves (for example while it waits on the folder-trust prompt), `!screen`, `!status`, `!stop`, `!kill` and dialog answers reach it by its terminal name; free text waits until it is running.

```
Slack DM (owner only)
        |
        v
  bot.py: gate + dedupe
        |
  core/router.py --> core/herdr.py --> hc (herdr) --> Claude Code terminal
        ^                                                    |
        +---- Slack thread <--- hooks/notify.py <-- Stop/Notification/SessionEnd hooks
```

### Commands

In a session's thread:

| Command | Effect |
|---------|--------|
| `!screen` | Post the tail of the terminal. |
| `!stop` | Interrupt the session (Ctrl+C). |
| `!status` | Session name, state, working directory. |
| `!help` | List all commands (also works at top level and in any thread). |
| `!kill` | End a terminal Orby started (`hc kill`, then `hc rm`) and drop its watch entry. Hand-started terminals are refused. |

In the DM (top level): `!help` lists every command; an unknown `!command` gets the same list. `!sessions` lists watched and Orby-started sessions with their state, then any `orby-*` terminal that has no thread (`<name> — <state> (no thread)`). Each watched session's line ends with a `thread` link to its Slack thread.

In the DM (top level): `!to <session-name> <message>` sends the message into that session exactly as if you had replied in its thread (same state checks, dialog rules and thread commands, e.g. `!to api !screen`), then answers under your message with a link to the thread. The name is matched against the names `!sessions` shows: exact match first, otherwise a unique prefix. `!to` does nothing inside a thread.

An empty message (no text, no file) is not typed and starts nothing. Text from forwarded messages and attachments is added after your message text.

When a session is blocked on a dialog, only these answers are accepted: `approve` or `reject` for a permission prompt, and a digit 1-9 for a permission or multiple-choice prompt. There are no other aliases (`yes`, `y`, `no`, `n` are not answers). `approve` presses `1` only on a tool permission prompt (`approve Bash: …`); for any other permission prompt, such as "trust this folder", check `!screen` and answer with the option's digit. Anything else is not typed; Orby posts the screen tail and what it accepts. Nothing is typed into a terminal waiting for sign-in.

### Limits

- At most 4 Orby-started sessions working and 15 open (`ORBY_MAX_WORKING`, `ORBY_MAX_OPEN`); a new DM beyond that gets a list and how to end one.
- Messages sent while the bot is down are not replayed; resend any without the check mark.
- The service is capped at 300 MB memory and 25% of one CPU; `orby.log` and `hooks.log` rotate at 5 MB x 3 files.

## Watch Mode

Run `/watch [label]` in a Claude Code session before stepping away. Orby opens a DM thread titled with your label, else the session's `/rename` name, else `<repo> @ <branch>`, and replies to it whenever the session stops (`PR ready`, `Findings`, `Done`), needs input, or ends. Run `/unwatch` when you are back.

- Entries survive session end: after `claude --resume` (same session id) the thread still steers the session. They are removed by `/unwatch`, `!kill`, or a 7-day prune that skips sessions with a live terminal. `/clear` starts a new session id and so a new thread.
- Replies in the thread are typed into the session (flow 1). From inside a session, `watch.py say -- "text"` posts to the thread mid-task, enrolling the session if needed.
- Pings are posted by the hook script, so they work even when the bot is stopped; steering replies need the bot running.
- Quiet mode: `/watch --quiet [label]` (or `watch.py quiet on|off` on an already-watched session, keeping its thread) posts only deliberate sentinels, permission prompts and session end. Idle prompts and last-message fallbacks are skipped; `watch.py say` always posts.
- A quiet watch can go 7 days without a post: suppressed Stops still refresh its prune timer.
- Message quality is hybrid: Claude writes a one-line status sentinel (`~/.orby/status/<session_id>.json`) at stopping points; without one, the hook falls back to a heuristic over the last message.

## Install

```bash
git clone https://github.com/<you>/orby.git
cd orby
bash install.sh
```

The installer symlinks the repo to `~/.orby`, creates a virtualenv, walks you through the Slack app, writes `config.env`, adds the Claude Code hooks (`Stop`, `Notification`, `SessionEnd`, `PreToolUse`) and the `/watch` and `/unwatch` commands (rendered for this machine by `watch.py install-commands`, which needs `--force` to overwrite an edited copy), and offers to install the systemd unit.

Requirements: Python 3.10+, herdr with `hc` on PATH, Claude Code (authenticated), a Slack workspace where you can create apps.

### Slack app

1. Create an app at [api.slack.com/apps](https://api.slack.com/apps).
2. Enable **Socket Mode** (generates the `xapp-` token).
3. Bot scopes: `chat:write`, `im:history`, `im:read`, `im:write`, `files:read`, `reactions:write`.
4. Subscribe to the bot event `message.im` only.
5. App Home > Messages Tab on. Install to the workspace (generates the `xoxb-` token).

### Configuration

`~/.orby/config.env` (see `config.env.example`): `SLACK_BOT_TOKEN`, `SLACK_APP_TOKEN`, `ORBY_NOTIFY_USER` (your Slack member ID, required), `ORBY_DEFAULT_CWD`, `ORBY_MAX_WORKING`, `ORBY_MAX_OPEN`, `ORBY_HERDR_SPACE`, `ORBY_HERDR_WORKSPACE` (name prefix of the herdr workspace new sessions join; takes precedence over the space id), `ORBY_OWNER_NAME` (how sessions refer to you, default "the owner").

## Running

Orby runs as a systemd user service (`deploy/orby.service`: `Restart=on-failure`, `RestartSec=30`, `MemoryMax=300M`, `CPUQuota=25%`):

```bash
cp deploy/orby.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now orby
systemctl --user status orby        # also: start, stop
journalctl --user -u orby           # service log; file log is ~/.orby/orby.log
```

## Architecture

```
~/.orby/
  bot.py              # Slack events: owner/DM gate, dedupe, file download, reply posting
  config.py           # config.env loader
  formatter.py        # message splitting for Slack limits
  watch.py            # /watch enroll, say, unwatch (writes the watch list);
                      # `install-commands` renders commands/*.tmpl into ~/.claude/commands
  core/
    gate.py           # owner-only DM check, event dedupe
    router.py         # thread replies, commands, DM session start
    herdr.py          # hc wrapper (argv lists, never a shell)
    classify.py       # Stop event -> ping text
    watchlist.py      # session -> Slack thread entries
    slack.py          # Slack Web API helper for hooks and watch.py
  hooks/notify.py     # Claude Code hooks -> Slack thread
  commands/           # /watch and /unwatch slash-command templates (*.md.tmpl)
  deploy/orby.service # systemd user unit
```

## Security

- Owner-only: the bot acts only on messages from `ORBY_NOTIFY_USER` in that user's DM with the bot. Everything else is dropped with an ID-only log line and no reply.
- Only messages you type count: a message posted as you through an app or the API (it carries an `app_id`, for example from a Slack connector or an AI assistant acting for you) is ignored, so it can neither start nor steer a session.
- Socket Mode: outbound connection only, no open ports.
- Tokens are never logged and are kept out of the environment of `hc` and the sessions Orby launches. They live in `config.env` (mode 600, gitignored), which any process running as the same user, including your Claude Code sessions, can read.
- Slack text is passed to `hc` as a single argv element after `--`, never through a shell, so text starting with `-` is typed, not parsed as a flag.
- Dialog answers are only `approve`, `reject` or a digit (see Commands); free text is never typed into a blocked dialog.
- Files are downloaded only from `files.slack.com` over https, without following redirects, and only up to 20 MB each (larger files are skipped with a `[Skipped file too large: <name>]` line).
- Sessions started from a DM run with `--permission-mode auto` under your existing Claude Code settings; Orby adds no permissions and only types what you wrote.
- Residual risk: anyone who can act as you in Slack can drive your sessions, within those sessions' permission rules.

## License

MIT

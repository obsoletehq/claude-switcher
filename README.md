# claude-switcher

A Claude Code mod that shows every Claude account and its limits above the prompt, and automatically charges each chat to the account that created it.

<img width="1344" height="336" alt="obsolete-banner2" src="https://github.com/user-attachments/assets/970f484d-d502-4449-b000-8c01f7f1fe55" />

## Features

- A bar with every known account and its 5-hour and 7-day limit percentages.
- The account actually paying for the open chat is marked with a dot and bold text.
- Per-request sign-in swap: in a chat owned by another account, the mod replaces the `Authorization` header with that account's OAuth token without changing the app login.
- Tokens come from the Claude Code sign-in and refresh automatically.
- A `+` button in the bar starts a browser sign-in for a new account.
- Chats are synced between account folders.

## Install

Copy the mod folder to:

```bash
~/.claude/skills/account-switcher
```

The mod loads automatically in every Claude Code chat. To add a terminal sign-in:

```bash
python3 ~/.claude/skills/account-switcher/bin/claude_two.py login
```

It opens the browser and adds the account. The `+` button in the bar does the same.

The path to `claude_two.py` is hardcoded in `hooks/register.tsx` (`const TOOL = ...`): if you install the mod in another folder, update it.

## Commands

```bash
python3 ~/.claude/skills/account-switcher/bin/claude_two.py status   # accounts and chats
python3 ~/.claude/skills/account-switcher/bin/claude_two.py sync     # sync chats
python3 ~/.claude/skills/account-switcher/bin/claude_two.py login    # add an account
```

Mod data (accounts, chat owners, limits) lives in `~/Library/Application Support/claude-two`.

## Checks

```bash
claude plugin validate ~/.claude/skills/account-switcher
claude plugin test ~/.claude/skills/account-switcher
```

## Two windows: modded and plain

The mod only loads when `ACCOUNT_SWITCHER_ENABLE=1` is set in the environment, so the ordinary Claude app is plain by default. A `Claude Mod.app` launcher in `~/Applications` starts a second instance with its own profile (`Claude-second`) and the mod enabled.

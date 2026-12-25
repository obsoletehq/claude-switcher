#!/usr/bin/env python3
"""Multiple Claude accounts: limits, shared Code sessions, and chats billed to their own account.

  claude_two.py status       list accounts and session counts
  claude_two.py login        sign in to another account (separate login folder)
  claude_two.py chat <id>    resume a chat in the terminal on its account
  claude_two.py sync         make sessions visible in every account

Each account signs in through Claude; chats are never deleted.
"""
import argparse
import contextlib
import fcntl
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

SUPPORT = Path.home() / "Library/Application Support"
APP = "/Applications/Claude.app/Contents/MacOS/Claude"
LOGINS = Path.home() / ".claude-accounts"  # one login folder per account
KEYCHAIN = "Claude Code-credentials"
OAUTH_URL = "https://platform.claude.com/v1/oauth/token"
USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
USAGE_TTL = 60
OAUTH_CLIENT = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"
TOKEN_MARGIN = 60_000  # ms: refresh the token slightly early
# Fields tied to one account: never copy them into another account.
PRIVATE = ("bridgeSessionIds", "remoteMcpServersConfig", "connectorKeyHolders")


def running(data_dir, main_dir):
    """Whether Claude is open with this data folder."""
    out = subprocess.run(["ps", "-axww", "-o", "command="],
                         capture_output=True, text=True, check=True).stdout
    for line in out.splitlines():
        if "/Contents/MacOS/Claude" not in line or "--type=" in line:
            continue
        if "--user-data-dir=" not in line:
            if data_dir == main_dir:
                return True
        elif line.split("--user-data-dir=", 1)[1].split(" --")[0].strip() == str(data_dir):
            return True
    return False


def account_folders(data_dir, known=()):
    """Folders <account>/<organization> with sessions, or known from another profile."""
    root = data_dir / "claude-code-sessions"
    return sorted(p for p in root.glob("*/*") if p.is_dir()
                  and (any(p.glob("local_*.json")) or p.relative_to(root) in known))


def load(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def save(path, data):
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False))
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def cwd_owner(cwd):
    """Account whose scratch workspace this path belongs to, when it names one."""
    match = re.search(r"scratch-workspaces/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})(?:/|$)", cwd or "")
    return match.group(1) if match else None


def owner_of(copies):
    """Account where the chat was created: copies lack private fields, the original has them."""
    score = {}
    for uuid, data in copies:
        score[uuid] = max(score.get(uuid, 0), sum(key in data for key in PRIVATE))
    if len(score) == 1:
        return next(iter(score))
    best = [uuid for uuid in score if score[uuid] == max(score.values())]
    if len(best) == 1:
        return best[0]
    return next((uuid for uuid in best if uuid in copies[0][1].get("cwd", "")), None)


def sync(dirs, state_dir, dry):
    main_dir = dirs[0]
    known = {f.relative_to(d / "claude-code-sessions") for d in dirs for f in account_folders(d)}
    known |= {Path(uuid, acc["org"]) for uuid, acc in accounts(dirs, state_dir).items() if acc.get("org")}
    folders = [(d, f) for d in dirs for f in account_folders(d, known)]
    state_file = state_dir / "state.json"
    seen = set(load(state_file) or [])  # "folder|file" where a copy already existed
    owners = load(state_dir / "owners.json") or {}
    found = {}
    newest = {}
    for _, folder in folders:
        for file in folder.glob("local_*.json"):
            data = load(file)
            if data is None:
                continue
            if file.name not in owners:
                found.setdefault(file.name, []).append((folder.parent.name, data))
            best = newest.get(file.name)
            if best is None or data.get("lastActivityAt", 0) > best.get("lastActivityAt", 0):
                newest[file.name] = data

    owners.update({name: who for name, copies in found.items() if (who := owner_of(copies))})
    for name, data in newest.items():
        hint = cwd_owner(data.get("cwd"))
        if hint:
            owners[name] = hint
    added = updated = waiting = 0
    backup = state_dir / "backup" / time.strftime("%Y%m%d")
    for data_dir, folder in folders:
        # The open app keeps only the current account folder in memory.
        busy = folder.parent.name == profile_account(data_dir) and running(data_dir, main_dir)
        for name, source in newest.items():
            target = folder / name
            key = f"{folder}|{name}"
            current = load(target) if target.exists() else None
            if target.exists():
                seen.add(key)
                if current is None or source.get("lastActivityAt", 0) <= current.get("lastActivityAt", 0):
                    continue
                if busy:  # the open app would overwrite the file anyway
                    waiting += 1
                    continue
                updated += 1
            else:
                if key in seen:  # the session was deleted here: do not bring it back
                    continue
                added += 1
            if dry:
                continue
            merged = {k: v for k, v in source.items() if k not in PRIVATE}
            if current is not None:
                merged.update({k: current[k] for k in PRIVATE if k in current})
                saved = backup / folder.relative_to(data_dir.parent)
                saved.mkdir(parents=True, exist_ok=True)
                if not (saved / name).exists():  # one backup per day per file
                    shutil.copy2(target, saved / name)
            save(target, merged)
            seen.add(key)

    if not dry:
        state_dir.mkdir(parents=True, exist_ok=True)
        save(state_file, sorted(seen))
        save(state_dir / "owners.json", owners)
    print(f"{'Would add' if dry else 'Added'}: {added}, updated: {updated}")
    if waiting:
        print(f"Deferred {waiting}: quit Claude (Cmd+Q) and run sync again.")


def auto_sync(dirs, state_dir):
    """Silent sync from the mod; skip if another chat is already syncing."""
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_dir / "sync.lock"
    with open(path, "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        # Many chats may be open: one sync is enough for all of them.
        if 0 <= time.time() - path.stat().st_mtime < 3:
            return
        os.utime(path)
        with contextlib.redirect_stdout(sys.stderr):
            sync(dirs, state_dir, False)


def status(dirs):
    for data_dir in dirs:
        state = "open" if running(data_dir, dirs[0]) else "closed"
        print(f"{data_dir.name} ({state})")
        folders = account_folders(data_dir)
        if not folders:
            print("  no Code sessions yet")
        for folder in folders:
            count = len(list(folder.glob("local_*.json")))
            print(f"  account {folder.parent.name[:8]}: {count} sessions")


def org_samples(dirs):
    """Latest percentages per organization from Claude's local limit history."""
    last = {}
    for data_dir in dirs:
        for row in (load(data_dir / "plan-usage-history.json") or {}).get("samples", []):
            if row["t"] > last.get(row["org"], {"t": 0})["t"]:
                last[row["org"]] = row
    return last


def left(reset, now):
    minutes = max(0, int((reset - now) // 60))
    days, hours = minutes // 1440, minutes % 1440 // 60
    if days:
        return f"{days}d {hours}h"
    return f"{hours}h {minutes % 60}m" if hours else f"{minutes}m"


def limit_window(percent, seen, saved, length, now):
    """Limit window: take the freshest of two sources; after reset count as zero."""
    reset = (saved or {}).get("reset")
    if saved and (percent is None or saved["at"] >= seen):
        percent, seen = saved["percent"], saved["at"]
    if percent is None:
        return None
    if (reset and seen < reset <= now) or now - seen > length:
        return {"percent": 0, "left": ""}
    return {"percent": round(percent), "left": left(reset, now) if reset and reset > now else ""}


def host_profile(dirs):
    """Claude window profile this chat is running inside."""
    pid = os.getpid()
    while pid > 1:
        out = subprocess.run(["ps", "-ww", "-o", "ppid=,command=", "-p", str(pid)],
                             capture_output=True, text=True).stdout.strip()
        if not out:
            return None
        parent, command = out.split(None, 1)
        if command == APP:
            return dirs[0]
        if command.startswith(APP + " --user-data-dir="):
            path = command.split("--user-data-dir=", 1)[1].split(" --")[0].strip()
            return next((d for d in dirs if str(d) == path), None)
        pid = int(parent)
    return None


def active(dirs):
    host = host_profile(dirs)
    if host:
        return host
    return next((d for d in dirs if running(d, dirs[0])), dirs[0])


def profile_account(data_dir):
    return (load(data_dir / "config.json") or {}).get("lastKnownAccountUuid")


def logins():
    """Terminal Claude login folders: {account: (folder, email, organization)}."""
    found = {}
    homes = [Path.home() / ".claude", *sorted(LOGINS.glob("*"))]
    for home in homes:
        file = Path.home() / ".claude.json" if home == homes[0] else home / ".claude.json"
        who = (load(file) or {}).get("oauthAccount") or {}
        if who.get("accountUuid"):
            found.setdefault(who["accountUuid"], (home, who.get("emailAddress"), who.get("organizationUuid")))
    return found


def keychain_read():
    out = subprocess.run(["security", "find-generic-password", "-s", KEYCHAIN, "-w"],
                         capture_output=True, text=True)
    if out.returncode != 0:
        return None
    try:
        return json.loads(out.stdout)
    except ValueError:
        return None


def keychain_write(data):
    out = subprocess.run(["security", "add-generic-password", "-U", "-a", "user",
                          "-s", KEYCHAIN, "-w", json.dumps(data, ensure_ascii=False)],
                         capture_output=True, text=True)
    return out.returncode == 0


def credential_store(home, uuid):
    """Where this account's login lives: a folder file or the macOS keychain."""
    file = home / ".credentials.json"
    data = load(file)
    if data is not None:
        if (data.get("claudeAiOauth") or {}).get("accountUuid") not in (None, uuid):
            return None, None
        return data, lambda d: save(file, d)
    data = keychain_read()
    if data is not None and (data.get("claudeAiOauth") or {}).get("accountUuid") == uuid:
        return data, keychain_write
    return None, None


def ssl_context():
    for cafile in (None, "/etc/ssl/cert.pem"):
        try:
            if cafile is None:
                import certifi
                return ssl.create_default_context(cafile=certifi.where())
            return ssl.create_default_context(cafile=cafile)
        except Exception:
            continue
    return ssl.create_default_context()


def refresh_oauth(refresh_token):
    body = json.dumps({"grant_type": "refresh_token", "refresh_token": refresh_token,
                       "client_id": OAUTH_CLIENT}).encode()
    req = urllib.request.Request(OAUTH_URL, data=body, method="POST",
                                 headers={"Content-Type": "application/json",
                                          "Accept": "application/json",
                                          "User-Agent": "claude-cli/2.1.358 (external, cli)"})
    with urllib.request.urlopen(req, timeout=15, context=ssl_context()) as response:
        return json.loads(response.read().decode())


def access_token(uuid, state_dir):
    """Fresh access token for the account, or None when it has no usable login."""
    who = logins().get(uuid)
    if not who:
        return None
    state_dir.mkdir(parents=True, exist_ok=True)
    with open(state_dir / "oauth.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        creds, save = credential_store(who[0], uuid)
        if creds is None:
            return None
        oauth = creds.get("claudeAiOauth") or {}
        now = int(time.time() * 1000)
        if oauth.get("accessToken") and (oauth.get("expiresAt") or 0) - now > TOKEN_MARGIN:
            return {"token": oauth["accessToken"], "expiresAt": oauth["expiresAt"]}
        if not oauth.get("refreshToken"):
            return None
        try:
            fresh = refresh_oauth(oauth["refreshToken"])
        except Exception:
            return None
        access = fresh.get("access_token")
        if not access:
            return None
        oauth["accessToken"] = access
        if fresh.get("refresh_token"):
            oauth["refreshToken"] = fresh["refresh_token"]
        if fresh.get("refresh_token_expires_in"):
            oauth["refreshTokenExpiresAt"] = now + int(fresh["refresh_token_expires_in"]) * 1000
        oauth["expiresAt"] = now + int(fresh.get("expires_in") or 3600) * 1000
        creds["claudeAiOauth"] = oauth
        if save:
            try:
                save(creds)
            except OSError:
                pass
        return {"token": access, "expiresAt": oauth["expiresAt"]}


def account_token(uuid, state_dir):
    if os.environ.get("CLAUDE_CODE_ACCOUNT_UUID") == uuid:
        token = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN")
        if token:
            return token
    result = access_token(uuid, state_dir)
    return result["token"] if result else None


def fetch_usage(token):
    """Current limit windows for one account, straight from Anthropic."""
    request = urllib.request.Request(USAGE_URL, headers={
        "Authorization": f"Bearer {token}", "Accept": "application/json",
        "User-Agent": "claude-cli/2.1.358 (external, cli)",
    })
    with urllib.request.urlopen(request, timeout=15, context=ssl_context()) as response:
        data = json.loads(response.read().decode())
    found = {}
    for source, target in (("five_hour", "five"), ("seven_day", "seven")):
        window = data.get(source) or {}
        percent = window.get("utilization")
        if percent is None:
            continue
        reset = None
        if window.get("resets_at"):
            reset = datetime.fromisoformat(window["resets_at"].replace("Z", "+00:00")).timestamp()
        found[target] = {"percent": percent, "reset": reset}
    return found


def update_usage(state_dir, uuids):
    """Cached per-account usage, fetched at most once a minute."""
    path = state_dir / "usage.json"
    cache = load(path) or {}
    now = time.time()
    stale = [u for u in uuids if now - (cache.get(u) or {}).get("at", 0) > USAGE_TTL]
    if not stale:
        return cache
    state_dir.mkdir(parents=True, exist_ok=True)
    with open(state_dir / "usage.lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return cache
        cache = load(path) or {}
        changed = False
        for uuid in stale:
            if now - (cache.get(uuid) or {}).get("at", 0) <= USAGE_TTL:
                continue
            token = account_token(uuid, state_dir)
            if not token:
                continue
            try:
                found = fetch_usage(token)
            except Exception:
                continue
            if found:
                found["at"] = now
                cache[uuid] = found
                changed = True
        if changed:
            save(path, cache)
    return cache


def usage_window(entry, now):
    if not entry:
        return None
    reset = entry.get("reset")
    if reset and now >= reset:
        return {"percent": 0, "left": ""}
    return {"percent": round(entry.get("percent") or 0),
            "left": left(reset, now) if reset and reset > now else ""}

def accounts(dirs, state_dir):
    """All known accounts; new ones are added automatically."""
    known = load(state_dir / "accounts.json") or {}
    before = json.dumps(known, sort_keys=True)
    for uuid, (_, email, org) in logins().items():
        acc = known.setdefault(uuid, {"email": None, "org": None})
        acc.update({"email": acc["email"] or email, "org": acc["org"] or org})
    for data_dir in dirs:
        config = load(data_dir / "config.json") or {}
        if config.get("lastKnownAccountUuid"):
            acc = known.setdefault(config["lastKnownAccountUuid"], {"email": None, "org": None})
            # The app does not store the email: it appears after a terminal login.
            if data_dir == active(dirs):
                acc["org"] = acc["org"] or config.get("lastActiveOrgUuid")
    if json.dumps(known, sort_keys=True) != before:
        state_dir.mkdir(parents=True, exist_ok=True)
        save(state_dir / "accounts.json", known)
    return known


def short_name(uuid, acc):
    name = acc["email"].split("@")[0] if acc.get("email") else f"account {uuid[:4]}"
    return name if len(name) <= 14 else name[:13] + "…"


def cli_account():
    """Account of the terminal Claude that launched this script."""
    home = os.environ.get("CLAUDE_CONFIG_DIR")
    file = Path(home) / ".claude.json" if home else Path.home() / ".claude.json"
    return ((load(file) or {}).get("oauthAccount") or {}).get("accountUuid")


def find_chat(dirs, state_dir, session):
    """Chat record by its history id, and the account where it was created."""
    owners = load(state_dir / "owners.json") or {}
    for data_dir in dirs:
        for file in (data_dir / "claude-code-sessions").glob("*/*/local_*.json"):
            data = load(file)
            if data and data.get("cliSessionId") == session:
                return data, cwd_owner(data.get("cwd")) or owners.get(file.name)
    return None, None


def is_filed(data_dir, account, session_id):
    """Whether the chat already sits in a sidebar folder, including a private one."""
    prefs = (load(data_dir / "claude_desktop_config.json") or {}).get("preferences", {})
    scopes = prefs.get("epitaxyPrefs", {}).get("dframe-group-scopes", {})
    return any(f"code:{session_id}" in view.get("assignments", {})
               for scope, view in scopes.items() if scope.split("/")[0] == account)


def clean_env(home):
    """Environment without the login the app passes to its chats."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "ANTHROPIC"))}
    if home != Path.home() / ".claude":
        env["CLAUDE_CONFIG_DIR"] = str(home)
    return env


def login(state_dir):
    """Sign in to another account in its own folder. Other logins stay untouched."""
    state_dir.mkdir(parents=True, exist_ok=True)
    lock = open(state_dir / "login.lock", "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit("A sign-in is already in progress — finish it in the browser.")
    number = 1
    while (LOGINS / str(number) / ".claude.json").exists() and \
            ((load(LOGINS / str(number) / ".claude.json") or {}).get("oauthAccount")):
        number += 1
    home = LOGINS / str(number)
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    for shared in ("projects", "skills"):  # shared chat history and the mod
        link = home / shared
        if not link.exists() and not link.is_symlink():
            link.symlink_to(Path.home() / ".claude" / shared)
    print("Opening the browser. Sign in to the account you want.", flush=True)
    subprocess.run(["claude", "auth", "login"], env=clean_env(home))
    who = (load(home / ".claude.json") or {}).get("oauthAccount") or {}
    if not who.get("accountUuid"):
        sys.exit("Sign-in was not completed.")
    print(f"Done: {who.get('emailAddress')}", flush=True)
    return who["accountUuid"]


def chat(dirs, state_dir, session):
    """Resume a chat in the terminal on the account where it was created."""
    data, owner = find_chat(dirs, state_dir, session)
    if data is None:
        sys.exit("No such chat.")
    if owner is None:
        sys.exit("Could not tell which account created this chat.")
    history = next((Path.home() / ".claude/projects").glob(f"*/{session}.jsonl"), None)
    if history is None:
        sys.exit("This chat's history was not found.")
    name = short_name(owner, accounts(dirs, state_dir).get(owner, {}))
    if owner not in logins():
        print(f"This chat belongs to {name}, but you have not signed in to it in the terminal yet.", flush=True)
        entered = login(state_dir)
        accounts(dirs, state_dir)
        if entered != owner:
            sys.exit(f"That is a different account, not {name}. Run the command again and pick the right one.")
    home, email, _ = logins()[owner]
    env = clean_env(home)
    out = subprocess.run(["claude", "auth", "status"], capture_output=True, text=True, env=env).stdout
    try:
        now_in = json.loads(out).get("email")
    except ValueError:
        now_in = None
    if now_in != email:
        sys.exit(f"This chat belongs to {email}, but the current login is {now_in}. Not starting.")
    if time.time() - history.stat().st_mtime < 20:
        sys.exit("The chat is answering in the app right now. Wait for the reply to finish and try again.")
    print(f"\"{data.get('title', '')}\" continues on {email}", flush=True)
    os.chdir(data["cwd"])
    os.execvpe("claude", ["claude", "--resume", session], env)


def group_owner(data_dir, session_id, by_name):
    """Account named by the sidebar group this chat currently sits in."""
    prefs = (load(data_dir / "claude_desktop_config.json") or {}).get("preferences", {})
    scopes = prefs.get("epitaxyPrefs", {}).get("dframe-group-scopes", {})
    for view in scopes.values():
        group_id = view.get("assignments", {}).get(f"code:{session_id}")
        if not group_id:
            continue
        for group in view.get("groups", []):
            if group.get("id") == group_id:
                name = (group.get("name") or "").strip().lower()
                if name in by_name:
                    return by_name[name]
    return None


def account_names(dirs, state_dir):
    by_name = {}
    for uuid, acc in accounts(dirs, state_dir).items():
        if acc.get("email"):
            by_name[acc["email"].split("@")[0].lower()] = uuid
        by_name[short_name(uuid, acc).lower()] = uuid
    return by_name


def info(dirs, state_dir, session=None, is_cli=False):
    now = time.time()
    here = active(dirs)
    me = cli_account() if is_cli else profile_account(here)
    samples, limits = org_samples(dirs), load(state_dir / "limits.json") or {}
    known = accounts(dirs, state_dir)
    usage = update_usage(state_dir, list(known))
    result = []
    for uuid, acc in known.items():
        row = samples.get(acc.get("org"), {"t": 0, "u": {}})
        saved, seen = limits.get(uuid, {}), row["t"] / 1000
        cached = usage.get(uuid) or {}
        result.append({
            "id": uuid, "name": short_name(uuid, acc), "isCurrent": uuid == me,
            "five": usage_window(cached.get("five"), now) or
                    limit_window(row["u"].get("fh"), seen, saved.get("five_hour"), 5 * 3600, now),
            "seven": usage_window(cached.get("seven"), now) or
                     limit_window(row["u"].get("sd"), seen, saved.get("seven_day"), 7 * 86400, now)})
    result.sort(key=lambda a: not a["isCurrent"])  # current first
    data, owner = find_chat(dirs, state_dir, session) if session else (None, None)
    if data:
        owner = group_owner(here, data.get("sessionId"), account_names(dirs, state_dir)) or owner
    can_swap = bool(owner and owner != me and owner in logins())
    foreign = None
    name = {a["id"]: a["name"] for a in result}
    if owner and owner != me and not can_swap:
        foreign = {"owner": name.get(owner, "?"), "payer": name.get(me, "?")}
    return {"accounts": result, "foreign": foreign, "owner": name.get(owner), "ownerId": owner,
            "meId": me, "swapped": can_swap, "profile": here.name,
            "isFiled": bool(data) and is_filed(here, me, data["sessionId"])}


def record(dirs, state_dir, text, is_cli=False):
    """Limits the session reported, recorded on the signed-in account."""
    uuid = cli_account() if is_cli else profile_account(active(dirs))
    if not uuid:
        return
    limits = load(state_dir / "limits.json") or {}
    for row in json.loads(text):
        if row.get("resetsAt") and row["kind"] in ("five_hour", "seven_day"):
            reset = datetime.fromisoformat(row["resetsAt"].replace("Z", "+00:00")).timestamp()
            limits.setdefault(uuid, {})[row["kind"]] = {
                "percent": row["percentUsed"], "reset": reset, "at": time.time()}
    state_dir.mkdir(parents=True, exist_ok=True)
    save(state_dir / "limits.json", limits)


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["status", "sync", "info", "chat", "login", "token"])
    parser.add_argument("--sync", action="store_true", help="sync sessions together with info")
    parser.add_argument("--limits", help="JSON with the current account's limits")
    parser.add_argument("target", nargs="?", help="chat history id")
    parser.add_argument("--session", help="chat history id of the current chat")
    parser.add_argument("--cli", action="store_true", help="the chat runs in the terminal, not the app")
    parser.add_argument("--detach", action="store_true", help="start the sign-in in the background and return at once")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--main", type=Path, default=SUPPORT / "Claude")
    parser.add_argument("--second", type=Path, default=SUPPORT / "Claude-second")
    parser.add_argument("--state", type=Path, default=SUPPORT / "claude-two")
    args = parser.parse_args()
    dirs = [args.main, args.second, *sorted(args.main.parent.glob("Claude-account-*"))]
    if args.command == "status":
        status(dirs)
        return
    if args.command == "info":
        if args.limits:
            record(dirs, args.state, args.limits, args.cli)
        if args.sync:
            auto_sync(dirs, args.state)
        print(json.dumps(info(dirs, args.state, args.session, args.cli), ensure_ascii=False))
        return
    if args.command == "login":
        if args.detach:
            args.state.mkdir(parents=True, exist_ok=True)
            with open(args.state / "login.log", "ab") as log:
                subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "login",
                                  "--state", str(args.state)],
                                 stdin=subprocess.DEVNULL, stdout=log,
                                 stderr=subprocess.STDOUT, start_new_session=True)
            print("started")
            return
        login(args.state)
        accounts(dirs, args.state)
        return
    if args.command == "token":
        if not args.target:
            sys.exit("Specify an account.")
        result = access_token(args.target, args.state)
        if not result:
            sys.exit("No usable login for this account.")
        print(json.dumps(result))
        return
    if args.command == "chat":
        chat(dirs, args.state, args.target)
        return
    sync(dirs, args.state, args.dry_run)


if __name__ == "__main__":
    main()

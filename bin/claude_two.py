#!/usr/bin/env python3
"""Несколько аккаунтов Claude: лимиты, общие сессии Code и чат за счёт своего аккаунта.

  claude_two.py status       какие аккаунты и сколько сессий
  claude_two.py login        войти в ещё один аккаунт (отдельная папка входа)
  claude_two.py chat <id>    продолжить чат в терминале за счёт его аккаунта
  claude_two.py sync         сделать сессии видимыми во всех аккаунтах

Токены не читаются: вход делает сам Claude. Чаты не удаляются.
"""
import argparse
import contextlib
import fcntl
import json
import os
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
LOGINS = Path.home() / ".claude-accounts"  # по папке входа на аккаунт
KEYCHAIN = "Claude Code-credentials"
OAUTH_URL = "https://platform.claude.com/v1/oauth/token"
OAUTH_CLIENT = "9d1c250a-e61b-44d9-88ed-5944d1962f5e"
TOKEN_MARGIN = 60_000  # мс: обновляем токен чуть заранее
# Поля, привязанные к конкретному аккаунту: в чужой аккаунт не переносим.
PRIVATE = ("bridgeSessionIds", "remoteMcpServersConfig", "connectorKeyHolders")


def running(data_dir, main_dir):
    """Открыт ли Claude с этой папкой данных."""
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
    """Папки <аккаунт>/<организация>, где есть сессии, или известные по другому профилю."""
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


def owner_of(copies):
    """Аккаунт, в котором чат создан: в копиях нет личных полей, в оригинале есть."""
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
    seen = set(load(state_file) or [])  # "папка|файл", где копия уже была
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
    added = updated = waiting = 0
    backup = state_dir / "backup" / time.strftime("%Y%m%d")
    for data_dir, folder in folders:
        # Открытое приложение держит в памяти только папку текущего аккаунта.
        busy = folder.parent.name == profile_account(data_dir) and running(data_dir, main_dir)
        for name, source in newest.items():
            target = folder / name
            key = f"{folder}|{name}"
            current = load(target) if target.exists() else None
            if target.exists():
                seen.add(key)
                if current is None or source.get("lastActivityAt", 0) <= current.get("lastActivityAt", 0):
                    continue
                if busy:  # открытое приложение всё равно перезапишет файл
                    waiting += 1
                    continue
                updated += 1
            else:
                if key in seen:  # здесь сессию удалили: не воскрешаем
                    continue
                added += 1
            if dry:
                continue
            merged = {k: v for k, v in source.items() if k not in PRIVATE}
            if current is not None:
                merged.update({k: current[k] for k in PRIVATE if k in current})
                saved = backup / folder.relative_to(data_dir.parent)
                saved.mkdir(parents=True, exist_ok=True)
                if not (saved / name).exists():  # одна копия в день на файл
                    shutil.copy2(target, saved / name)
            save(target, merged)
            seen.add(key)

    if not dry:
        state_dir.mkdir(parents=True, exist_ok=True)
        save(state_file, sorted(seen))
        save(state_dir / "owners.json", owners)
    print(f"{'Будет ' if dry else ''}добавлено: {added}, обновлено: {updated}")
    if waiting:
        print(f"Отложено {waiting}: закрой Claude (Cmd+Q) и запусти sync ещё раз.")


def auto_sync(dirs, state_dir):
    """Тихая синхронизация из мода; если её уже делает другой чат, пропускаем."""
    state_dir.mkdir(parents=True, exist_ok=True)
    path = state_dir / "sync.lock"
    with open(path, "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        # Открытых чатов может быть много: хватает одной синхронизации на всех.
        if 0 <= time.time() - path.stat().st_mtime < 3:
            return
        os.utime(path)
        with contextlib.redirect_stdout(sys.stderr):
            sync(dirs, state_dir, False)


def status(dirs):
    for data_dir in dirs:
        state = "открыт" if running(data_dir, dirs[0]) else "закрыт"
        print(f"{data_dir.name} ({state})")
        folders = account_folders(data_dir)
        if not folders:
            print("  сессий Code пока нет")
        for folder in folders:
            count = len(list(folder.glob("local_*.json")))
            print(f"  аккаунт {folder.parent.name[:8]}: сессий {count}")


def org_samples(dirs):
    """Последние проценты по организациям из локальной истории лимитов Claude."""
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
    """Окно лимита: берём свежее из двух источников, после сброса считаем нулём."""
    reset = (saved or {}).get("reset")
    if saved and (percent is None or saved["at"] >= seen):
        percent, seen = saved["percent"], saved["at"]
    if percent is None:
        return None
    if (reset and seen < reset <= now) or now - seen > length:
        return {"percent": 0, "left": ""}
    return {"percent": round(percent), "left": left(reset, now) if reset and reset > now else ""}


def host_profile(dirs):
    """Профиль окна Claude, внутри которого запущен этот чат."""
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
    """Папки входа терминального Claude: {аккаунт: (папка, почта, организация)}."""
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
    """Где лежит вход этого аккаунта: файл папки или связка ключей macOS."""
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


def token(dirs, state_dir, uuid):
    """Свежий access token аккаунта для подмены входа в его чатах."""
    who = logins().get(uuid)
    if not who:
        sys.exit("Для этого аккаунта нет отдельного входа в терминале.")
    creds, save = credential_store(who[0], uuid)
    if creds is None:
        sys.exit("Вход аккаунта не найден.")
    state_dir.mkdir(parents=True, exist_ok=True)
    with open(state_dir / "oauth.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        again, again_save = credential_store(who[0], uuid)
        if again is not None:
            creds, save = again, again_save
        oauth = creds.get("claudeAiOauth") or {}
        now = int(time.time() * 1000)
        if oauth.get("accessToken") and (oauth.get("expiresAt") or 0) - now > TOKEN_MARGIN:
            print(json.dumps({"token": oauth["accessToken"], "expiresAt": oauth["expiresAt"]}))
            return
        if not oauth.get("refreshToken"):
            sys.exit("Срок входа истёк, а обновить его нечем.")
        try:
            fresh = refresh_oauth(oauth["refreshToken"])
        except Exception as error:
            sys.exit(f"Не удалось обновить вход: {error}")
        access = fresh.get("access_token")
        if not access:
            sys.exit("Сервер не выдал новый токен.")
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
        print(json.dumps({"token": access, "expiresAt": oauth["expiresAt"]}))


def accounts(dirs, state_dir):
    """Все известные аккаунты; новые добавляются сами."""
    known = load(state_dir / "accounts.json") or {}
    before = json.dumps(known, sort_keys=True)
    for uuid, (_, email, org) in logins().items():
        acc = known.setdefault(uuid, {"email": None, "org": None})
        acc.update({"email": acc["email"] or email, "org": acc["org"] or org})
    for data_dir in dirs:
        config = load(data_dir / "config.json") or {}
        if config.get("lastKnownAccountUuid"):
            acc = known.setdefault(config["lastKnownAccountUuid"], {"email": None, "org": None})
            # Почту приложение не хранит: она появится после входа в терминале.
            if data_dir == active(dirs):
                acc["org"] = acc["org"] or config.get("lastActiveOrgUuid")
    if json.dumps(known, sort_keys=True) != before:
        state_dir.mkdir(parents=True, exist_ok=True)
        save(state_dir / "accounts.json", known)
    return known


def short_name(uuid, acc):
    name = acc["email"].split("@")[0] if acc.get("email") else f"аккаунт {uuid[:4]}"
    return name if len(name) <= 14 else name[:13] + "…"


def cli_account():
    """Аккаунт терминального Claude, из которого запущен скрипт."""
    home = os.environ.get("CLAUDE_CONFIG_DIR")
    file = Path(home) / ".claude.json" if home else Path.home() / ".claude.json"
    return ((load(file) or {}).get("oauthAccount") or {}).get("accountUuid")


def find_chat(dirs, state_dir, session):
    """Запись чата по id его истории и аккаунт, в котором он создан."""
    owners = load(state_dir / "owners.json") or {}
    for data_dir in dirs:
        for file in (data_dir / "claude-code-sessions").glob("*/*/local_*.json"):
            data = load(file)
            if data and data.get("cliSessionId") == session:
                return data, owners.get(file.name)
    return None, None


def is_filed(data_dir, account, session_id):
    """Лежит ли чат уже в какой-то папке боковой панели, в том числе в личной."""
    prefs = (load(data_dir / "claude_desktop_config.json") or {}).get("preferences", {})
    scopes = prefs.get("epitaxyPrefs", {}).get("dframe-group-scopes", {})
    return any(f"code:{session_id}" in view.get("assignments", {})
               for scope, view in scopes.items() if scope.split("/")[0] == account)


def clean_env(home):
    """Окружение без входа, который приложение передаёт своим чатам."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "ANTHROPIC"))}
    if home != Path.home() / ".claude":
        env["CLAUDE_CONFIG_DIR"] = str(home)
    return env


def login(state_dir):
    """Войти в ещё один аккаунт в его собственной папке. Остальные входы не меняются."""
    state_dir.mkdir(parents=True, exist_ok=True)
    lock = open(state_dir / "login.lock", "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit("Вход уже идёт — заверши его в браузере.")
    number = 1
    while (LOGINS / str(number) / ".claude.json").exists() and \
            ((load(LOGINS / str(number) / ".claude.json") or {}).get("oauthAccount")):
        number += 1
    home = LOGINS / str(number)
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    for shared in ("projects", "skills"):  # общая история чатов и плашка
        link = home / shared
        if not link.exists() and not link.is_symlink():
            link.symlink_to(Path.home() / ".claude" / shared)
    print("Сейчас откроется браузер. Войди в нужный аккаунт.", flush=True)
    subprocess.run(["claude", "auth", "login"], env=clean_env(home))
    who = (load(home / ".claude.json") or {}).get("oauthAccount") or {}
    if not who.get("accountUuid"):
        sys.exit("Вход не завершён.")
    print(f"Готово: {who.get('emailAddress')}", flush=True)
    return who["accountUuid"]


def chat(dirs, state_dir, session):
    """Продолжить чат в терминале за счёт аккаунта, в котором он создан."""
    data, owner = find_chat(dirs, state_dir, session)
    if data is None:
        sys.exit("Такого чата нет.")
    if owner is None:
        sys.exit("Не удалось понять, в каком аккаунте создан этот чат.")
    history = next((Path.home() / ".claude/projects").glob(f"*/{session}.jsonl"), None)
    if history is None:
        sys.exit("История этого чата не найдена.")
    name = short_name(owner, accounts(dirs, state_dir).get(owner, {}))
    if owner not in logins():
        print(f"Чат создан в {name}, а в терминале ты в него ещё не входил.", flush=True)
        entered = login(state_dir)
        accounts(dirs, state_dir)
        if entered != owner:
            sys.exit(f"Это другой аккаунт, не {name}. Запусти команду ещё раз и выбери нужный.")
    home, email, _ = logins()[owner]
    env = clean_env(home)
    out = subprocess.run(["claude", "auth", "status"], capture_output=True, text=True, env=env).stdout
    try:
        now_in = json.loads(out).get("email")
    except ValueError:
        now_in = None
    if now_in != email:
        sys.exit(f"Чат создан в {email}, а вход там сейчас: {now_in}. Не запускаю.")
    if time.time() - history.stat().st_mtime < 20:
        sys.exit("Чат сейчас отвечает в приложении. Дождись конца ответа и повтори.")
    print(f"«{data.get('title', '')}» продолжается за счёт {email}", flush=True)
    os.chdir(data["cwd"])
    os.execvpe("claude", ["claude", "--resume", session], env)


def info(dirs, state_dir, session=None, is_cli=False):
    now = time.time()
    here = active(dirs)
    me = cli_account() if is_cli else profile_account(here)
    samples, limits = org_samples(dirs), load(state_dir / "limits.json") or {}
    result = []
    for uuid, acc in accounts(dirs, state_dir).items():
        row = samples.get(acc.get("org"), {"t": 0, "u": {}})
        saved, seen = limits.get(uuid, {}), row["t"] / 1000
        result.append({
            "id": uuid, "name": short_name(uuid, acc), "isCurrent": uuid == me,
            "five": limit_window(row["u"].get("fh"), seen, saved.get("five_hour"), 5 * 3600, now),
            "seven": limit_window(row["u"].get("sd"), seen, saved.get("seven_day"), 7 * 86400, now)})
    result.sort(key=lambda a: not a["isCurrent"])  # текущий первым
    data, owner = find_chat(dirs, state_dir, session) if session else (None, None)
    can_swap = bool(owner and owner != me and owner in logins())
    foreign = None
    name = {a["id"]: a["name"] for a in result}
    if owner and owner != me and not can_swap:
        foreign = {"owner": name.get(owner, "?"), "payer": name.get(me, "?")}
    return {"accounts": result, "foreign": foreign, "owner": name.get(owner), "ownerId": owner,
            "meId": me, "swapped": can_swap, "profile": here.name,
            "isFiled": bool(data) and is_filed(here, me, data["sessionId"])}


def record(dirs, state_dir, text, session=None, is_cli=False):
    """Лимиты аккаунта, который платит за этот чат, со временем сброса."""
    uuid = cli_account() if is_cli else profile_account(active(dirs))
    data, owner = find_chat(dirs, state_dir, session) if session else (None, None)
    if owner and owner != uuid and owner in logins():
        uuid = owner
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
    parser.add_argument("--sync", action="store_true", help="вместе с info синхронизировать сессии")
    parser.add_argument("--limits", help="JSON с лимитами текущего аккаунта")
    parser.add_argument("target", nargs="?", help="id истории чата")
    parser.add_argument("--session", help="id истории текущего чата")
    parser.add_argument("--cli", action="store_true", help="чат идёт в терминале, а не в приложении")
    parser.add_argument("--detach", action="store_true", help="начать вход в фоне и сразу вернуться")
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
            record(dirs, args.state, args.limits, args.session, args.cli)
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
            sys.exit("Укажи аккаунт.")
        token(dirs, args.state, args.target)
        return
    if args.command == "chat":
        chat(dirs, args.state, args.target)
        return
    sync(dirs, args.state, args.dry_run)


if __name__ == "__main__":
    main()

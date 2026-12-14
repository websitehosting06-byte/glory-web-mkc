"""
AASHISH GLORY - Web Control System
==================================
Connects the HTML templates in templates/ to the bot engine in main.py.

Run:
    python web_app.py        -> website only (website controls the bots)
    python main.py           -> terminal bot + website on the same event loop

Website: http://localhost:20333
  /            login
  /login       login
  /index       live indexer / console
  /dashboard   guild panel
  /admin-panel admin panel
"""

import os
import re
import json
import base64
import time
import asyncio
import hashlib
import secrets
import threading
import urllib.parse
from datetime import datetime

import aiohttp
from aiohttp import web

import main as br_engine
import clan_live

# ---------------------------------------------------------------------------
# Paths / constants
# ---------------------------------------------------------------------------
CURRENT_DIR = br_engine.CURRENT_DIR

GLORY_FILE = os.path.join(CURRENT_DIR, "glory.json")
CLAN_HISTORY_FILE = os.path.join(CURRENT_DIR, "clan_history.json")
USERS_FILE = os.path.join(CURRENT_DIR, "users.json")
COUPONS_FILE = os.path.join(CURRENT_DIR, "coupons.json")
NOTICES_FILE = os.path.join(CURRENT_DIR, "notices.json")
HISTORY_FILE = os.path.join(CURRENT_DIR, "web_history.json")
SETTINGS_FILE = os.path.join(CURRENT_DIR, "web_settings.json")
WEB_STATE_FILE = os.path.join(CURRENT_DIR, "web_state.json")
SESSIONS_FILE = os.path.join(CURRENT_DIR, "web_sessions.json")

TEAMS_DIR = os.path.join(CURRENT_DIR, "teams")
TEMPLATES_DIR = os.path.join(CURRENT_DIR, "templates")
ASSETS_DIR = os.path.join(CURRENT_DIR, "assets")

ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "AASHISH65")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "AASHISH65")

# Discord OAuth (login with Discord + auto join the guild)
_DISCORD_CFG = {
    "client_id": "1582041088150216736",
    "client_secret": "AfinWgZM4ZhrNkozQf-7L0DDGSnVbpu_",
    "redirect_uri": "http://localhost:20333/auth/discord/callback",
    "guild_id": "1573612284306128917",
    "bot_token": "MTU4MjA0MTA4ODE1MDIxNjczNg.GUVxk2.wQ2kbl697_LhDeD63uAMoww5M8UXSDB4Ja1ukA",
}
try:
    with open(os.path.join(CURRENT_DIR, "discord_config.json"), "r", encoding="utf-8") as _df:
        _override = json.load(_df)
        if isinstance(_override, dict):
            _DISCORD_CFG.update(_override)
except Exception:
    pass

DISCORD_CLIENT_ID = os.environ.get("DISCORD_CLIENT_ID", _DISCORD_CFG["client_id"])
DISCORD_CLIENT_SECRET = os.environ.get("DISCORD_CLIENT_SECRET", _DISCORD_CFG["client_secret"])
DISCORD_REDIRECT_URI = os.environ.get("DISCORD_REDIRECT_URI", _DISCORD_CFG["redirect_uri"])
DISCORD_GUILD_ID = os.environ.get("DISCORD_GUILD_ID", _DISCORD_CFG["guild_id"])
DISCORD_BOT_TOKEN = os.environ.get("DISCORD_BOT_TOKEN", _DISCORD_CFG["bot_token"])
DISCORD_SCOPES = "identify guilds.join"

WEB_HOST = br_engine.WEB_HOST
WEB_PORT = br_engine.WEB_PORT

AES_KEY = br_engine.AES_KEY
AES_IV = br_engine.AES_IV

DEFAULT_SETTINGS = {
    "max_concurrent_matches": 0,
    "match_idle_timeout": 22.0,
    "match_search_timeout": 45.0,
    "token_cache_ttl": 21600,
}

_FILE_LOCK = threading.RLock()
_WEB_CTX = None
_LOG_BRIDGE_INSTALLED = False


# ---------------------------------------------------------------------------
# Safe JSON storage (atomic writes, no data loss on crash)
# ---------------------------------------------------------------------------
def _read_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return default
    except Exception as exc:  # corrupt file: keep a backup instead of losing it
        try:
            if os.path.exists(path):
                os.replace(path, path + ".corrupt." + str(int(time.time())))
        except Exception:
            pass
        print("[WEB] JSON read error", path, exc)
        return default


def _write_json(path, data):
    with _FILE_LOCK:
        tmp = path + ".web.tmp"
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2, ensure_ascii=False)
            os.replace(tmp, path)
            return True
        except Exception as exc:
            print("[WEB] JSON write error", path, exc)
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass
            return False


def _load_state():
    st = _read_json(WEB_STATE_FILE, {})
    if not isinstance(st, dict):
        st = {}
    st.setdefault("paused_accounts", [])
    st.setdefault("team_of_uid", {})
    st.setdefault("creating", False)
    st.setdefault("create_meta", {"step": 1, "total": 4, "done": 0,
                                  "stage_text": "Live · receiving account updates"})
    if not isinstance(st["paused_accounts"], list):
        st["paused_accounts"] = []
    if not isinstance(st["team_of_uid"], dict):
        st["team_of_uid"] = {}
    return st


WEB_STATE = _load_state()


def _save_state():
    _write_json(WEB_STATE_FILE, WEB_STATE)


def _save_sessions():
    _write_json(SESSIONS_FILE, SESSIONS)


# ---------------------------------------------------------------------------
# Logging bridge: mirror engine console output into the website log feed
# ---------------------------------------------------------------------------
def add_log(message, level="info"):
    try:
        logs = br_engine.bot_state.logs
        if not isinstance(logs, list):
            logs = br_engine.bot_state.logs = []
        clean = re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", str(message)).strip()
        if not clean:
            return
        logs.append({
            "time": datetime.now().strftime("%H:%M:%S"),
            "type": level,
            "level": level,
            "message": clean[:400],
        })
        if len(logs) > 400:
            del logs[:-400]
    except Exception:
        pass


def _install_log_bridge():
    global _LOG_BRIDGE_INSTALLED
    if _LOG_BRIDGE_INSTALLED:
        return
    _LOG_BRIDGE_INSTALLED = True
    for name, level in (("print_success", "info"), ("print_error", "error"),
                        ("print_warning", "warning"), ("print_info", "info"),
                        ("print_colored", "info")):
        original = getattr(br_engine, name, None)
        if not callable(original):
            continue

        def _make(orig, lvl):
            def _wrapped(*a, **k):
                try:
                    if a:
                        add_log(str(a[0]), lvl)
                except Exception:
                    pass
                return orig(*a, **k)
            return _wrapped

        setattr(br_engine, name, _make(original, level))


# ---------------------------------------------------------------------------
# Users / sessions
# ---------------------------------------------------------------------------
def _pw_hash(username, password):
    raw = "aashish-glory::{}::{}".format(str(username).lower(), str(password))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def load_users():
    data = _read_json(USERS_FILE, {})
    if not isinstance(data, dict):
        data = {}
    key = ADMIN_USERNAME.lower()
    if key not in data:
        data[key] = {
            "username": ADMIN_USERNAME,
            "password": _pw_hash(ADMIN_USERNAME, ADMIN_PASSWORD),
            "credits": 100,
            "guilds": [],
            "is_admin": True,
            "created_at": time.time(),
        }
        _write_json(USERS_FILE, data)
    for u in data.values():
        u.setdefault("guilds", [])
        u.setdefault("credits", 0)
        u.setdefault("is_admin", False)
    return data


SESSIONS = _read_json(SESSIONS_FILE, {})
if not isinstance(SESSIONS, dict):
    SESSIONS = {}


def _session_user(request):
    token = request.cookies.get("web_session", "")
    sess = SESSIONS.get(token)
    if not isinstance(sess, dict):
        return None, None
    return sess, load_users().get(str(sess.get("username", "")).lower())


def _public_user(user, session=None):
    if not user:
        return None
    return {
        "ok": True,
        "username": user.get("username"),
        "credits": int(user.get("credits") or 0),
        "guilds": user.get("guilds", []),
        "is_admin": bool(user.get("is_admin")) or bool((session or {}).get("admin")),
    }


def _write_credit(username, credits):
    users = load_users()
    u = users.get(str(username).lower())
    if not u:
        return None
    u["credits"] = max(0, int(credits))
    _write_json(USERS_FILE, users)
    return u["credits"]


# ---------------------------------------------------------------------------
# Accounts (preserve every field; real deletes really delete)
# ---------------------------------------------------------------------------
def account_records():
    recs = _read_json(br_engine.ACCOUNTS_FILE, [])
    if isinstance(recs, list) and recs:
        return recs
    try:
        return br_engine.load_accounts() or []
    except Exception:
        return []


def find_account(uid):
    uid = str(uid)
    for rec in account_records():
        if str(rec.get("uid")) == uid:
            return rec
    return None


def upsert_account(acc):
    """Add or merge an account without losing existing fields."""
    with br_engine._FILE_WRITE_LOCK:
        recs = _read_json(br_engine.ACCOUNTS_FILE, [])
        if not isinstance(recs, list):
            recs = []
        merged = False
        for i, old in enumerate(recs):
            if str(old.get("uid")) == str(acc.get("uid")):
                new = dict(old)
                new.update(acc)
                recs[i] = new
                merged = True
                break
        if not merged:
            recs.append(dict(acc))
        _write_json(br_engine.ACCOUNTS_FILE, recs)

        path = br_engine.ACCOUNTS_TXT_FILE
        lines = []
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    lines = [ln.strip() for ln in fh if ln.strip() and not ln.strip().startswith("#")]
            except Exception:
                lines = []
        out, seen = [], set()
        for ln in lines:
            uid = ln.replace("|", ":").replace(",", ":").split(":")[0].split()[0].strip()
            if uid == str(acc.get("uid")) or uid in seen:
                continue
            seen.add(uid)
            out.append(ln)
        out.append("{}:{}".format(acc.get("uid"), acc.get("password", "")))
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("\n".join(out) + "\n")
        except Exception as exc:
            print("[WEB] accounts.txt write error", exc)


def delete_account_files(uid):
    """Remove an account from every store - no ghosts left behind."""
    uid = str(uid)
    with br_engine._FILE_WRITE_LOCK:
        recs = _read_json(br_engine.ACCOUNTS_FILE, [])
        if isinstance(recs, list):
            _write_json(br_engine.ACCOUNTS_FILE,
                        [r for r in recs if str(r.get("uid")) != uid])
        path = br_engine.ACCOUNTS_TXT_FILE
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as fh:
                    lines = [ln for ln in fh if ln.strip()]
                kept = []
                for ln in lines:
                    u = ln.strip().replace("|", ":").replace(",", ":").split(":")[0].split()[0].strip()
                    if u != uid:
                        kept.append(ln.rstrip("\n"))
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write("\n".join(kept) + ("\n" if kept else ""))
            except Exception as exc:
                print("[WEB] accounts.txt delete error", exc)
    try:
        br_engine.cache_invalidate(uid)
    except Exception:
        pass
    for team in load_all_team_files():
        accs = team.get("accounts", [])
        kept = [a for a in accs if str(a.get("uid")) != uid]
        if len(kept) != len(accs):
            team["accounts"] = kept
            team["count"] = len(kept)
            save_team_file(team)
    paused = [p for p in WEB_STATE.get("paused_accounts", []) if str(p) != uid]
    WEB_STATE["paused_accounts"] = paused
    WEB_STATE.get("team_of_uid", {}).pop(uid, None)
    _save_state()


# ---------------------------------------------------------------------------
# Teams on disk
# ---------------------------------------------------------------------------
def _safe_gid(gid):
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(gid)) or "default"


def _team_path(gid):
    return os.path.join(TEAMS_DIR, "group_{}.json".format(_safe_gid(gid)))


def load_all_team_files():
    teams = []
    try:
        names = os.listdir(TEAMS_DIR)
    except Exception:
        return teams
    for name in names:
        if name.startswith("group_") and name.endswith(".json"):
            data = _read_json(os.path.join(TEAMS_DIR, name), None)
            if isinstance(data, dict) and data.get("group_id"):
                teams.append(data)
    return teams


def save_team_file(team):
    os.makedirs(TEAMS_DIR, exist_ok=True)
    _write_json(_team_path(team.get("group_id", "default")), team)


def find_team(gid):
    for team in load_all_team_files():
        if str(team.get("group_id")) == str(gid):
            return team
    return None


def delete_team_records(gid):
    try:
        path = _team_path(gid)
        if os.path.exists(path):
            os.remove(path)
    except Exception:
        pass
    users = load_users()
    changed = False
    for u in users.values():
        before = len(u.get("guilds", []))
        u["guilds"] = [g for g in u.get("guilds", [])
                       if str(g.get("guild_id") or g.get("clan_id")) != str(gid)]
        if len(u["guilds"]) != before:
            changed = True
    if changed:
        _write_json(USERS_FILE, users)
    for team in load_all_team_files():
        accs = team.get("accounts", [])
        kept = [a for a in accs if WEB_STATE.get("team_of_uid", {}).get(str(a.get("uid"))) != str(gid)]
        if len(kept) != len(accs):
            team["accounts"] = kept
            save_team_file(team)


# ---------------------------------------------------------------------------
# Live state helpers
# ---------------------------------------------------------------------------
def _canon_uid(uid):
    return str(br_engine.bot_state.auth_to_game_id.get(str(uid), str(uid)))


def _paused_set():
    return {str(x) for x in WEB_STATE.get("paused_accounts", [])}


def _set_paused(uid, paused):
    uid = str(uid)
    paused_set = _paused_set()
    if paused:
        paused_set.add(uid)
        paused_set.add(_canon_uid(uid))
    else:
        paused_set.discard(uid)
        paused_set.discard(_canon_uid(uid))
    WEB_STATE["paused_accounts"] = sorted(paused_set)
    _save_state()


def _is_paused(uid, auth=None):
    s = _paused_set()
    return str(uid) in s or str(auth or "") in s


def bot_payload(uid, include_secret=False, team=None):
    uid = str(uid)
    canon = _canon_uid(uid)
    acc = br_engine.bot_state.accounts.get(canon) or br_engine.bot_state.accounts.get(uid) or {}
    rec = find_account(uid) or {}
    if not rec and not team:
        for t in load_all_team_files():
            for a in t.get("accounts", []):
                if str(a.get("uid")) == uid:
                    team, rec = t, a
                    break
    auth = str(acc.get("auth_uid") or uid)
    gid = str(acc.get("group_id") or WEB_STATE.get("team_of_uid", {}).get(auth)
              or WEB_STATE.get("team_of_uid", {}).get(uid)
              or (team or {}).get("group_id") or "")
    clan = str(acc.get("clan_id") or (team or {}).get("clan_id") or "")
    status = str(acc.get("status") or "OFFLINE").upper()
    paused = _is_paused(uid, auth) or status == "PAUSED"
    exp = int(acc.get("exp") or rec.get("exp") or 0)
    # Authoritative live match count (guest uid and game uid share one key).
    try:
        active = int((br_engine._match_counters or {}).get(
            br_engine._canon_match_uid(uid), 0) or 0)
    except Exception:
        active = int(acc.get("active_matches") or 0)
    level = int(acc.get("level") or rec.get("level") or 2)
    out = {
        "uid": canon,
        "auth_uid": auth,
        "account_id": str(acc.get("account_id") or rec.get("account_id") or canon),
        "nickname": acc.get("nickname") or rec.get("name") or rec.get("nickname") or "Player",
        "status": "PAUSED" if paused else status,
        "region": acc.get("region") or rec.get("region") or "BD",
        "level": level,
        "exp": exp,
        "current_exp": exp,
        "likes": int(acc.get("likes") or 0),
        "active_matches": active,
        "matches_played": int(acc.get("matches_played") or 0),
        "clan_glory": int(acc.get("clan_glory") or rec.get("clan_glory") or 0),
        "progress_pct": max(4, min(100, (exp % 1000) // 10 or active * 10)),
        "group_id": gid,
        "clan_id": clan,
        "is_paused": paused,
        "last_match_time": acc.get("last_match_time") or "Ready",
    }
    if include_secret:
        out["password"] = rec.get("password", "")
        out["token"] = acc.get("token") or rec.get("jwt_token") or rec.get("token") or ""
    return out


def teams_payload():
    teams = []
    all_team_files = load_all_team_files()
    team_count = max(1, len(all_team_files))
    for team in all_team_files:
        gid = str(team.get("group_id", "default"))
        accs = team.get("accounts", [])
        bots = [bot_payload(a.get("uid"), team=team) for a in accs]
        clan_id = str(team.get("clan_id") or "")
        ci = clan_payload(clan_id, team.get("region", "BD"))
        live = sum(1 for b in bots if b["status"] not in ("OFFLINE", "ERROR", "CONNECTING", "PAUSED"))
        teams.append({
            "group_id": gid,
            "clan_id": clan_id,
            "guild_id": clan_id,
            "region": team.get("region", "BD"),
            "count": int(team.get("count") or len(accs) or 4),
            "alive_bots": live,
            "bots_live": bots,
            "uids": [b["uid"] for b in bots],
            "account_ids": [b["account_id"] for b in bots],
            "clan_name": ci.get("clan_name") or team.get("clan_name") or "Guild " + clan_id,
            "clan_info": ci,
            "active_matches": sum(b["active_matches"] for b in bots),
            "matches_played": int(team.get("matches_played") or (
                int(getattr(br_engine.bot_state, "matches_completed", 0) or 0) // team_count)),
            "group_glory": int(team.get("group_glory") or (
                int(br_engine.GLORY_COUNT) if len(all_team_files) == 1 else 0)),
            "created_at": team.get("created_at") or 0,
            "owner": team.get("owner", ""),
        })
    return teams


def stats_payload():
    bots = {}
    for uid, info in list(br_engine.bot_state.accounts.items()):
        bots[str(uid)] = bot_payload(uid)
    for team in load_all_team_files():
        for a in team.get("accounts", []):
            uid = str(a.get("uid"))
            try:
                canon = str(br_engine.bot_state.auth_to_game_id.get(uid, uid))
            except Exception:
                canon = uid
            if canon not in bots:
                bots[canon] = bot_payload(uid, team=team)
    accounts = list(bots.values())
    online = sum(1 for b in accounts if b["status"] not in
                 ("OFFLINE", "ERROR", "CONNECTING", "PAUSED"))
    started = int(getattr(br_engine.bot_state, "matches_started", 0) or 0)
    completed = int(getattr(br_engine.bot_state, "matches_completed", 0) or 0)
    uptime = max(1, int(time.time() - float(getattr(br_engine.bot_state, "started_at", time.time()))))
    glory = int(br_engine.GLORY_COUNT)
    clans = {}
    for team in teams_payload():
        cid = team["clan_id"]
        if cid and cid not in clans:
            clans[cid] = team["clan_info"]
    settings = load_settings()
    return {
        "ok": True,
        "accounts": accounts,
        "clans": clans,
        "logs": list(br_engine.bot_state.logs or []),
        "total_accounts": len(accounts),
        "total_online": online,
        "total_matches": completed,
        "total_matches_started": started,
        "matches_per_hour": round(started * 3600.0 / uptime, 2),
        "total_active_matches": sum(b["active_matches"] for b in accounts),
        "real_bots_glory": glory,
        "real_weekly_gained": max(0, glory - int(list(clans.values())[0].get("initial_weekly_glory", 0))) if clans else glory,
        "exp_per_hour": round(sum(b["exp"] for b in accounts) * 3600.0 / uptime, 1),
        "uptime": uptime,
        "team_size": int(br_engine.TEAM_SIZE),
        "max_concurrent_matches": int(settings.get("max_concurrent_matches", 0)),
        "groups_created": int(getattr(br_engine.bot_state, "groups_created", 0) or 0),
        "reconnect_cycles": int(getattr(br_engine.bot_state, "reconnect_cycles", 0) or 0),
    }


def clan_payload(clan_id, region="BD"):
    data = _read_json(CLAN_HISTORY_FILE, {})
    if not isinstance(data, dict):
        data = {}
    key = str(clan_id)
    rec = data.get(key) or {}
    bot_glory = 0
    live_bots = []
    for team in load_all_team_files():
        if str(team.get("clan_id")) == key:
            bot_glory += int(team.get("group_glory") or 0)
            live_bots.extend(team.get("accounts", []))
    if not bot_glory and live_bots:
        bot_glory = int(br_engine.GLORY_COUNT)
    weekly = int(rec.get("weekly_glory") or bot_glory or 0)
    initial = int(rec.get("initial_weekly_glory") or 0)
    captain = rec.get("captain_uid")
    if not captain and live_bots:
        first = live_bots[0]
        captain = str(first.get("account_id") or first.get("uid") or "—")
    return {
        "ok": True,
        "sync_ok": bool(rec.get("sync_ok") or live_bots),
        "clan_id": key,
        "clan_name": rec.get("clan_name") or ("Guild " + key if key else "Solo / Unassigned"),
        "region": rec.get("region") or region,
        "level": int(rec.get("level") or 1),
        "member_count": int(rec.get("member_count") or len(live_bots) or 0),
        "capacity": int(rec.get("capacity") or 55),
        "captain_uid": captain,
        "total_glory": int(rec.get("total_glory") or br_engine.GLORY_COUNT),
        "weekly_glory": weekly,
        "initial_weekly_glory": initial,
        "weekly_gained": max(0, weekly - initial),
        "history": rec.get("history", [])[-30:],
    }


def load_settings():
    s = _read_json(SETTINGS_FILE, {})
    if not isinstance(s, dict):
        s = {}
    for k, v in DEFAULT_SETTINGS.items():
        s.setdefault(k, v)
    return s


def save_settings(values):
    s = load_settings()
    for key in DEFAULT_SETTINGS:
        if key in values:
            try:
                s[key] = type(DEFAULT_SETTINGS[key])(values[key])
            except Exception:
                pass
    _write_json(SETTINGS_FILE, s)
    for key, attr in (("max_concurrent_matches", "MAX_CONCURRENT_MATCHES"),
                      ("match_idle_timeout", "MATCH_IDLE_TIMEOUT"),
                      ("match_search_timeout", "MATCH_SEARCH_TIMEOUT"),
                      ("token_cache_ttl", "TOKEN_CACHE_TTL")):
        try:
            setattr(br_engine, attr, s[key])
        except Exception:
            pass
    return s


def add_history(entry):
    hist = _read_json(HISTORY_FILE, [])
    if not isinstance(hist, list):
        hist = []
    entry.setdefault("at", int(time.time()))
    hist.append(entry)
    if len(hist) > 500:
        hist = hist[-500:]
    _write_json(HISTORY_FILE, hist)


# ---------------------------------------------------------------------------
# Worker control
# ---------------------------------------------------------------------------
def start_worker(uid, password, region=None, clan=None, gid=None):
    uid = str(uid)
    workers = br_engine.bot_state.account_workers
    old = workers.get(uid)
    if old is not None and not old.done():
        return old
    task = asyncio.create_task(br_engine.account_loop_guest(
        uid, str(password), region_override=region, clan_override=clan or "",
        group_id=gid or "default"))
    workers[uid] = task
    if gid:
        WEB_STATE.setdefault("team_of_uid", {})[uid] = str(gid)
        canon = _canon_uid(uid)
        WEB_STATE["team_of_uid"][canon] = str(gid)
        for key in (uid, canon):
            acc = br_engine.bot_state.accounts.setdefault(key, {"uid": key})
            acc["group_id"] = str(gid)
            if clan:
                acc["clan_id"] = str(clan)
        _save_state()
    add_log("Worker started: {}".format(uid), "info")
    return task


async def stop_worker(uid):
    uid = str(uid)
    task = br_engine.bot_state.account_workers.pop(uid, None)
    try:
        br_engine.cancel_matches_for_uid(uid)
    except Exception:
        pass
    if task is not None and not task.done():
        task.cancel()
        try:
            await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), timeout=3)
        except Exception:
            pass
    for key in (uid, _canon_uid(uid)):
        acc = br_engine.bot_state.accounts.get(key)
        if acc:
            acc["status"] = "OFFLINE"
            acc["active_matches"] = 0


async def restart_worker(uid, password=None, region=None, clan=None, gid=None):
    rec = find_account(uid) or {}
    await stop_worker(uid)
    try:
        br_engine.cache_invalidate(uid)
    except Exception:
        pass
    _set_paused(uid, False)
    return start_worker(uid, password or rec.get("password", ""),
                        region or rec.get("region"), clan, gid)


async def pause_account(uid, paused):
    uid = str(uid)
    _set_paused(uid, paused)
    for key in (uid, _canon_uid(uid)):
        acc = br_engine.bot_state.accounts.get(key)
        if acc:
            acc["status"] = "PAUSED" if paused else "ONLINE"
            if paused:
                acc["active_matches"] = 0
    if paused:
        try:
            br_engine.cancel_matches_for_uid(uid)
        except Exception:
            pass
    else:
        task = br_engine.bot_state.account_workers.get(uid)
        if task is None or task.done():
            await restart_worker(uid)
    add_log("{} {}".format("Paused" if paused else "Resumed", uid), "info")


async def _autoload_teams():
    teams = load_all_team_files()
    if not teams:
        return 0
    count = 0
    for team in teams:
        gid = str(team.get("group_id", "default"))
        reg = team.get("region", "BD")
        clan = str(team.get("clan_id") or "")
        for acc in team.get("accounts", []):
            uid = str(acc.get("uid") or "")
            pwd = str(acc.get("password") or "")
            if not uid or not pwd or uid in br_engine.bot_state.account_workers:
                continue
            try:
                br_engine.bot_state.register_account(
                    uid=str(acc.get("account_id") or uid),
                    nickname=acc.get("nickname") or acc.get("name") or "Player",
                    region=reg, level=int(acc.get("level") or 2),
                    exp=int(acc.get("exp") or 0), likes=0,
                    token=acc.get("jwt_token") or acc.get("token"), auth_uid=uid)
            except Exception:
                pass
            start_worker(uid, pwd, reg, clan, gid)
            count += 1
    if count:
        add_log("Auto-loaded {} squad bots".format(count), "info")
    return count


# ---------------------------------------------------------------------------
# Launch flow
# ---------------------------------------------------------------------------
async def _launch_worker(username, guild_id, count, region, gid):
    before = {str(r.get("uid")) for r in account_records()}
    WEB_STATE["creating"] = True
    WEB_STATE["create_meta"] = {
        "step": 1, "total": int(count), "done": 0,
        "stage_text": "Connecting to {} guest server...".format(region),
    }
    _save_state()
    created = 0
    try:
        created = int(await br_engine.auto_generate_accounts(int(count), region=region) or 0)
    except Exception as exc:
        add_log("Account generation failed: {}".format(exc), "error")
    WEB_STATE["create_meta"] = {
        "step": 2, "total": int(count), "done": created,
        "stage_text": "Generated {} of {} accounts".format(created, count),
    }
    _save_state()

    new = [r for r in account_records() if str(r.get("uid")) not in before]
    team = {
        "group_id": gid,
        "clan_id": str(guild_id),
        "region": region,
        "count": len(new),
        "owner": username,
        "accounts": [{
            "uid": str(r.get("uid")),
            "password": str(r.get("password") or ""),
            "account_id": str(r.get("account_id") or r.get("uid")),
            "nickname": r.get("name") or r.get("nickname") or "Player",
            "region": r.get("region") or region,
            "level": int(r.get("level") or 2),
            "exp": int(r.get("exp") or 0),
            "jwt_token": r.get("jwt_token") or r.get("token") or "",
            "server_url": r.get("server_url", ""),
            "functional_addrs": r.get("functional_addrs", ""),
            "informational_addrs": r.get("informational_addrs", ""),
            "access_token": r.get("access_token", ""),
            "aes_ak": r.get("aes_ak", ""),
            "iv_i": r.get("iv_i", ""),
            "server_time": int(r.get("server_time") or time.time()),
        } for r in new],
        "created_at": time.time(),
        "matches_played": 0,
        "group_glory": 0,
    }
    if new:
        save_team_file(team)
    for r in new:
        uid = str(r.get("uid"))
        canon = str(r.get("account_id") or uid)
        try:
            br_engine.bot_state.register_account(
                uid=canon, nickname=r.get("name") or "Player",
                region=region, level=int(r.get("level") or 2),
                exp=int(r.get("exp") or 0), likes=0,
                token=r.get("jwt_token") or r.get("token"), auth_uid=uid)
        except Exception:
            pass
        start_worker(uid, str(r.get("password") or ""), region, str(guild_id), gid)

    if created < int(count):
        users = load_users()
        u = users.get(str(username).lower())
        if u:
            u["credits"] = int(u.get("credits") or 0) + (int(count) - created)
            _write_json(USERS_FILE, users)
            add_log("Refunded {} credits ({} of {} generated)".format(
                int(count) - created, created, count), "warning")

    WEB_STATE["create_meta"] = {
        "step": 3, "total": int(count), "done": len(new),
        "stage_text": "Group ready · {} of {} active".format(len(new), count),
    }
    WEB_STATE["creating"] = False
    _save_state()
    add_log("Guild {} launched with {} bots".format(guild_id, len(new)), "success")


# ---------------------------------------------------------------------------
# HTML page serving
# ---------------------------------------------------------------------------
def _send_template(name):
    path = os.path.join(TEMPLATES_DIR, name)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            html = fh.read()
    except Exception:
        return web.Response(status=404, text="Missing template: " + name)
    return web.Response(text=html, content_type="text/html", headers={
        "Cache-Control": "no-store, no-cache, must-revalidate",
        "Pragma": "no-cache",
    })


async def serve_login(request):
    return _send_template("login.html")


async def serve_index(request):
    return _send_template("index.html")


async def serve_dashboard(request):
    sess, user = _session_user(request)
    if not user or (not user.get("is_admin") and not (sess or {}).get("admin")):
        if not user:
            return web.HTTPFound("/login")
    return _send_template("dashboard.html")


async def serve_admin(request):
    return _send_template("admin.html")


async def serve_guild_emblem(request):
    path = os.path.join(ASSETS_DIR, "guild-emblem.png")
    if os.path.exists(path):
        return web.FileResponse(path, headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
        })
    return web.Response(status=404, text="Not found")


def _json_body(data):
    return data if isinstance(data, dict) else {}


async def _body(request):
    try:
        return _json_body(await request.json())
    except Exception:
        return {}


def _ok(**extra):
    d = {"ok": True}
    d.update(extra)
    return web.json_response(d)


def _err(message, status=200):
    return web.json_response({"ok": False, "error": str(message)}, status=status)


# ---------------------------------------------------------------------------
# Generic / state APIs
# ---------------------------------------------------------------------------
async def api_ping(request):
    return _ok(pong=True, time=int(time.time()), service="AASHISH GLORY")


async def api_stats(request):
    return web.json_response(stats_payload())


async def api_state(request):
    d = stats_payload()
    d["teams"] = teams_payload()
    d["settings"] = load_settings()
    d["creating"] = bool(WEB_STATE.get("creating"))
    d["create_meta"] = WEB_STATE.get("create_meta", {})
    return web.json_response(d)


async def api_progress(request):
    return _ok(creating=bool(WEB_STATE.get("creating")),
               create_meta=WEB_STATE.get("create_meta", {}))


async def api_logs_clear(request):
    try:
        br_engine.bot_state.logs.clear()
    except Exception:
        pass
    return _ok()


# ---------------------------------------------------------------------------
# Auth APIs
# ---------------------------------------------------------------------------
async def api_register(request):
    # User accounts are created only by the Discord OAuth callback.
    return _err("Discord login only")


async def api_login(request):
    # Password login is disabled; use "Connect with Discord" on /login.
    return _err("Discord login only")


async def api_admin_login(request):
    b = await _body(request)
    if str(b.get("password") or "") != ADMIN_PASSWORD:
        add_log("Failed admin login attempt", "warning")
        return _err("Wrong password")
    token = secrets.token_urlsafe(24)
    SESSIONS[token] = {"username": ADMIN_USERNAME.lower(), "admin": True, "at": time.time()}
    _save_sessions()
    resp = _ok()
    resp.set_cookie("web_session", token, httponly=True, samesite="Lax",
                    max_age=60 * 60 * 24 * 30)
    add_log("Admin panel unlocked", "info")
    return resp


async def api_logout(request):
    token = request.cookies.get("web_session", "")
    SESSIONS.pop(token, None)
    _save_sessions()
    resp = _ok()
    resp.del_cookie("web_session")
    return resp


async def api_me(request):
    sess, user = _session_user(request)
    if not user:
        return web.json_response({"ok": False})
    return web.json_response(_public_user(user, sess))


# ---------------------------------------------------------------------------
# Discord OAuth: connect button -> authorize -> callback -> login + guild join
# ---------------------------------------------------------------------------
def _discord_error(message):
    html = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Discord Connect</title><style>
body{background:#0d1117;color:#e6edf3;font-family:system-ui,sans-serif;display:grid;
place-items:center;min-height:100vh;margin:0}.box{background:#161b22;border:1px solid #30363d;
border-radius:14px;padding:30px;max-width:440px;text-align:center}a{color:#5865f2}</style></head>
<body><div class="box"><h2>Discord Connect</h2><p>{msg}</p>
<a href="/login">Back to login</a></div></body></html>""".replace("{msg}", str(message))
    return web.Response(text=html, content_type="text/html")


async def serve_discord_auth(request):
    state = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(40)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode("utf-8")).digest()).decode("ascii").rstrip("=")
    params = {
        "client_id": DISCORD_CLIENT_ID,
        "response_type": "code",
        "redirect_uri": DISCORD_REDIRECT_URI,
        "scope": DISCORD_SCOPES,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    url = "https://discord.com/oauth2/authorize?" + urllib.parse.urlencode(params)
    resp = web.HTTPFound(url)
    resp.set_cookie("discord_oauth_state", state, httponly=True, samesite="Lax", max_age=600)
    resp.set_cookie("discord_code_verifier", verifier, httponly=True, samesite="Lax", max_age=600)
    return resp


def _bind_discord_user(profile, access_token, current_user=None):
    """One Discord ID -> one account. Existing credits/guilds/history preserved."""
    users = load_users()
    did = str(profile.get("id") or "")
    if not did:
        return None
    discord_name = str(profile.get("global_name") or profile.get("username") or "Discord User")
    tag = str(profile.get("discriminator") or "")
    display = discord_name if tag in ("", "0") else "{0}#{1}".format(discord_name, tag)

    target_key = None
    for key, value in users.items():
        if str(value.get("discord_id") or "") == did:
            target_key = key
            break

    if target_key is None and current_user and not current_user.get("discord_id"):
        target_key = str(current_user.get("username", "")).lower()

    if target_key is None:
        base = re.sub(r"[^a-z0-9_]", "", discord_name.lower())
        if len(base) < 3:
            base = "discord_" + did[-6:]
        target_key = base
        n = 1
        while target_key in users:
            target_key = "{0}_{1}".format(base, did[-4:] or n)
            n += 1
        users[target_key] = {
            "username": target_key,
            "password": _pw_hash(target_key, secrets.token_urlsafe(18)),
            "credits": 3,
            "guilds": [],
            "is_admin": False,
            "created_at": time.time(),
        }

    user = users[target_key]
    user["discord_id"] = did
    user["discord_username"] = display
    user["discord_access_token"] = access_token
    user["last_discord_login"] = time.time()
    user.setdefault("guilds", [])
    user.setdefault("credits", 0)
    _write_json(USERS_FILE, users)
    add_log("Discord connected: {}".format(display), "success")
    return user


async def serve_discord_callback(request):
    code = request.query.get("code", "")
    state = request.query.get("state", "")
    if not code:
        return _discord_error("No authorization code received.")
    if state != request.cookies.get("discord_oauth_state", ""):
        return _discord_error("Invalid OAuth state. Please try again.")

    sess, current_user = _session_user(request)
    try:
        timeout = aiohttp.ClientTimeout(total=20)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            verifier = request.cookies.get("discord_code_verifier", "")
            base_token = {
                "client_id": DISCORD_CLIENT_ID,
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": DISCORD_REDIRECT_URI,
                "scope": DISCORD_SCOPES,
            }
            attempts = [dict(base_token, client_secret=DISCORD_CLIENT_SECRET)]
            if verifier:
                attempts.append(dict(base_token, code_verifier=verifier))
            if DISCORD_BOT_TOKEN and DISCORD_BOT_TOKEN != DISCORD_CLIENT_SECRET:
                attempts.append(dict(base_token, client_secret=DISCORD_BOT_TOKEN))
            body = {}
            for index, attempt in enumerate(attempts):
                tr = await session.post("https://discord.com/api/oauth2/token", data=attempt)
                attempt_body = await tr.json(content_type=None)
                if index == 0:
                    body = attempt_body  # keep the real error (e.g. invalid_grant)
                if tr.status == 200 and attempt_body.get("access_token"):
                    body = attempt_body
                    break
                if attempt_body.get("error") in ("invalid_grant", "invalid_request"):
                    break
            access = body.get("access_token")
            if not access:
                detail = body.get("error_description") or body.get("error") or tr.status
                return _discord_error("Token exchange failed: {}. Set DISCORD_CLIENT_SECRET if needed.".format(detail))

            ur = await session.get(
                "https://discord.com/api/users/@me",
                headers={"Authorization": "Bearer " + access})
            profile = await ur.json(content_type=None)
            if not profile.get("id"):
                return _discord_error("Could not read Discord profile.")

            try:
                jr = await session.put(
                    "https://discord.com/api/guilds/{0}/members/{1}".format(
                        DISCORD_GUILD_ID, profile["id"]),
                    headers={"Authorization": "Bot " + DISCORD_BOT_TOKEN,
                             "Content-Type": "application/json"},
                    json={"access_token": access})
                if jr.status not in (200, 201, 204):
                    add_log("Discord guild join: HTTP {}".format(jr.status), "warning")
                else:
                    add_log("Discord user joined guild", "success")
            except Exception as exc:
                add_log("Discord guild join failed: {}".format(exc), "warning")
    except Exception as exc:
        return _discord_error("Discord request failed: {}".format(exc))

    user = _bind_discord_user(profile, access, current_user)
    if not user:
        return _discord_error("Could not create your account.")

    token = secrets.token_urlsafe(24)
    SESSIONS[token] = {"username": str(user.get("username", "")).lower(),
                       "discord_id": str(profile.get("id") or ""), "at": time.time()}
    _save_sessions()
    resp = web.HTTPFound("/dashboard")
    resp.set_cookie("web_session", token, httponly=True, samesite="Lax",
                    max_age=60 * 60 * 24 * 30)
    resp.del_cookie("discord_oauth_state")
    resp.del_cookie("discord_code_verifier")
    return resp


# ---------------------------------------------------------------------------
# Account APIs
# ---------------------------------------------------------------------------
async def api_account_add(request):
    sess, user = _session_user(request)
    if not user:
        return _err("Login required", 401)
    b = await _body(request)
    uid = str(b.get("uid") or "").strip()
    password = str(b.get("password") or "").strip()
    if not uid.isdigit() or len(uid) < 6 or not password:
        return _err("Valid UID and password required")
    if find_account(uid):
        return _err("Account already exists")
    rec = {
        "uid": uid, "password": password, "account_id": uid,
        "name": "ARIYAN" + uid[-4:], "region": str(b.get("region") or "BD"),
        "jwt_token": "", "server_url": "", "functional_addrs": "",
        "informational_addrs": "", "access_token": "", "aes_ak": "",
        "iv_i": "", "server_time": int(time.time()), "level": 2,
        "exp": 0, "likes": 0,
        "date_created": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    upsert_account(rec)
    bot_state = br_engine.bot_state
    bot_state.register_account(uid=uid, nickname=rec["name"], region=rec["region"],
                               level=2, exp=0, likes=0, auth_uid=uid)
    bot_state.update_status(uid, "CONNECTING", 0)
    start_worker(uid, password, rec["region"])
    add_log("Account added: {}".format(uid), "success")
    return _ok(uid=uid)


async def api_account_delete(request):
    sess, user = _session_user(request)
    if not user:
        return _err("Login required", 401)
    b = await _body(request)
    uid = str(b.get("uid") or "").strip()
    if not uid:
        return _err("UID required")
    await stop_worker(uid)
    delete_account_files(uid)
    for key in (uid, _canon_uid(uid)):
        br_engine.bot_state.accounts.pop(key, None)
        br_engine.bot_state.auth_to_game_id.pop(key, None)
        br_engine.bot_state.game_to_auth_id.pop(key, None)
    add_log("Account deleted: {}".format(uid), "warning")
    return _ok(uid=uid)


async def api_account_refresh(request):
    sess, user = _session_user(request)
    if not user:
        return _err("Login required", 401)
    b = await _body(request)
    uid = str(b.get("uid") or "").strip()
    await restart_worker(uid)
    add_log("Account refreshed: {}".format(uid), "info")
    return _ok(uid=uid)


async def api_account_restart(request):
    return await api_account_refresh(request)


async def api_account_pause(request):
    sess, user = _session_user(request)
    if not user:
        return _err("Login required", 401)
    b = await _body(request)
    uid = str(b.get("uid") or "").strip()
    paused = not _is_paused(uid)
    await pause_account(uid, paused)
    return _ok(uid=uid, paused=paused)


async def api_account_pause_all(request):
    sess, user = _session_user(request)
    if not user:
        return _err("Login required", 401)
    accounts = list(br_engine.bot_state.accounts.keys())
    if not accounts:
        accounts = [str(r.get("uid")) for r in account_records()]
    paused = not all(_is_paused(u) for u in accounts)
    for u in accounts:
        await pause_account(u, paused)
    return _ok(paused=paused, count=len(accounts))


# ---------------------------------------------------------------------------
# Team APIs
# ---------------------------------------------------------------------------
async def api_create_team(request):
    sess, user = _session_user(request)
    if not user:
        return _err("Login required", 401)
    b = await _body(request)
    clan = str(b.get("clan_id") or b.get("guild_id") or "").strip()
    count = max(1, min(4, int(b.get("count") or 4)))
    region = str(b.get("region") or "BD").upper()
    gid = "squad_" + str(int(time.time()))[-6:]
    used = set()
    for t in load_all_team_files():
        used |= {str(a.get("uid")) for a in t.get("accounts", [])}
    pool = [r for r in account_records() if str(r.get("uid")) not in used][:count]
    if not pool:
        return _err("No free accounts available")
    team = {
        "group_id": gid, "clan_id": clan, "guild_id": clan, "region": region,
        "count": len(pool), "owner": user.get("username"),
        "accounts": [{
            "uid": str(r.get("uid")), "password": str(r.get("password") or ""),
            "account_id": str(r.get("account_id") or r.get("uid")),
            "nickname": r.get("name") or "Player", "region": region,
            "level": int(r.get("level") or 2), "exp": int(r.get("exp") or 0),
            "jwt_token": r.get("jwt_token") or "", "server_url": r.get("server_url", ""),
            "functional_addrs": r.get("functional_addrs", ""),
            "informational_addrs": r.get("informational_addrs", ""),
            "access_token": r.get("access_token", ""), "aes_ak": r.get("aes_ak", ""),
            "iv_i": r.get("iv_i", ""), "server_time": int(r.get("server_time") or time.time()),
        } for r in pool],
        "created_at": time.time(), "matches_played": 0, "group_glory": 0,
    }
    save_team_file(team)
    users = load_users()
    u = users.get(str(user.get("username", "")).lower())
    if u is not None:
        u.setdefault("guilds", []).append({
            "guild_id": clan, "clan_id": clan, "group_id": gid,
            "region": region, "count": len(pool), "at": int(time.time())})
        _write_json(USERS_FILE, users)
    for r in pool:
        start_worker(str(r.get("uid")), str(r.get("password") or ""), region, clan, gid)
    add_log("Team {} created".format(gid), "success")
    return _ok(group_id=gid, count=len(pool))


async def api_teams(request):
    return _ok(teams=teams_payload())


async def api_team_action(request):
    sess, user = _session_user(request)
    if not user:
        return _err("Login required", 401)
    b = await _body(request)
    gid = str(b.get("group_id") or "").strip()
    action = str(b.get("action") or "").lower()
    team = find_team(gid)
    if not team:
        return _err("Squad not found")
    if not _owns_team(request, team):
        return _err("Not your squad", 403)
    uids = [str(a.get("uid")) for a in team.get("accounts", [])]
    if action == "delete":
        return await api_team_delete(request)
    if action in ("pause", "resume", "toggle_pause"):
        if action == "pause":
            target = True
        elif action == "resume":
            target = False
        else:
            target = not all(_is_paused(u) for u in uids)
        for uid in uids:
            await pause_account(uid, target)
    elif action in ("restart", "reconnect"):
        ts = br_engine._get_team_state(gid)
        try:
            await br_engine._trigger_squad_restart(ts, "Website restart")
        except Exception:
            pass
        for uid in uids:
            rec = find_account(uid) or {}
            await restart_worker(uid, rec.get("password"),
                                 team.get("region"), team.get("clan_id"), gid)
    else:
        return _err("Unknown action")
    add_log("Squad {} -> {}".format(gid, action), "info")
    return _ok(group_id=gid, action=action)


async def api_team_delete(request):
    sess, user = _session_user(request)
    if not user:
        return _err("Login required", 401)
    b = await _body(request)
    gid = str(b.get("group_id") or b.get("id") or "").strip()
    team = find_team(gid)
    if not team:
        return _err("Squad not found")
    if not _owns_team(request, team):
        return _err("Not your squad", 403)
    for uid in [str(a.get("uid")) for a in team.get("accounts", [])]:
        await stop_worker(uid)
        WEB_STATE.get("team_of_uid", {}).pop(uid, None)
    delete_team_records(gid)
    br_engine._team_states.pop(gid, None)
    _save_state()
    add_log("Squad deleted: {}".format(gid), "warning")
    return _ok(group_id=gid)


# ---------------------------------------------------------------------------
# Clan APIs
# ---------------------------------------------------------------------------
async def api_clan_info(request):
    clan_id = request.query.get("clan_id", "")
    region = request.query.get("region", "BD")
    force = request.query.get("refresh") == "1"
    try:
        data = await clan_live.fetch_clan_info_live(clan_id, region, force=force)
        return web.json_response(data)
    except Exception as exc:
        add_log("Clan info error: {}".format(exc), "error")
        return web.json_response(clan_payload(clan_id, region))


async def api_clan_reset_baseline(request):
    b = await _body(request)
    clan_id = str(b.get("clan_id") or "").strip()
    region = str(b.get("region") or "BD")
    data = _read_json(CLAN_HISTORY_FILE, {})
    if not isinstance(data, dict):
        data = {}
    rec = data.get(clan_id) or {}
    ci = clan_payload(clan_id, region)
    rec["initial_weekly_glory"] = ci["weekly_glory"]
    rec["weekly_glory"] = ci["weekly_glory"]
    rec.setdefault("region", region)
    data[clan_id] = rec
    _write_json(CLAN_HISTORY_FILE, data)
    add_log("Baseline reset for guild {}".format(clan_id), "info")
    return _ok(initial_weekly_glory=rec["initial_weekly_glory"])


# ---------------------------------------------------------------------------
# User APIs
# ---------------------------------------------------------------------------
async def api_redeem(request):
    sess, user = _session_user(request)
    if not user:
        return _err("Login required", 401)
    b = await _body(request)
    code = str(b.get("code") or "").strip().upper()
    coupons = _read_json(COUPONS_FILE, [])
    if not isinstance(coupons, list):
        coupons = []
    found = None
    for c in coupons:
        if str(c.get("code") or "").upper() == code:
            found = c
            break
    if not found:
        return _err("Invalid code")
    if found.get("used_by"):
        return _err("Code already used")
    amount = int(found.get("credits") or 0)
    found["used_by"] = user.get("username")
    found["used_at"] = int(time.time())
    _write_json(COUPONS_FILE, coupons)
    balance = int(user.get("credits") or 0) + amount
    balance = _write_credit(user.get("username"), balance)
    add_log("{} redeemed {}".format(user.get("username"), code), "success")
    return _ok(credits_added=amount, new_balance=balance)


async def api_start_guild(request):
    sess, user = _session_user(request)
    if not user:
        return _err("Login required", 401)
    b = await _body(request)
    guild = str(b.get("guild_id") or b.get("clan_id") or "").strip()
    count = max(1, min(4, int(b.get("count") or 1)))
    region = str(b.get("region") or "BD").upper()
    if not guild:
        return _err("Guild ID required")
    credits = int(user.get("credits") or 0)
    if credits < count:
        return _err("Insufficient credits")
    if WEB_STATE.get("creating"):
        return _err("Another launch is in progress")
    left = _write_credit(user.get("username"), credits - count)
    gid = "squad_" + str(int(time.time()))[-6:]
    users = load_users()
    u = users.get(str(user.get("username", "")).lower())
    if u is not None:
        u.setdefault("guilds", []).append({
            "guild_id": guild, "clan_id": guild, "group_id": gid,
            "region": region, "count": count, "at": int(time.time())})
        _write_json(USERS_FILE, users)
    add_history({"username": user.get("username"), "guild_id": guild,
                 "guild_name": "Guild " + guild, "count": count, "region": region})
    asyncio.create_task(_launch_worker(str(user.get("username")), guild, count, region, gid))
    return _ok(credits_left=left, group_id=gid, count=count)


async def api_change_password(request):
    sess, user = _session_user(request)
    if not user:
        return _err("Login required", 401)
    b = await _body(request)
    old = str(b.get("old_password") or "")
    new = str(b.get("new_password") or "")
    key = str(user.get("username", "")).lower()
    if user.get("password") != _pw_hash(key, old):
        return _err("Old password is incorrect")
    if len(new) < 4:
        return _err("New password must be at least 4 characters")
    users = load_users()
    users[key]["password"] = _pw_hash(key, new)
    _write_json(USERS_FILE, users)
    return _ok()


async def api_squad_info(request):
    sess, user = _session_user(request)
    if not user:
        return _err("Login required", 401)
    gid = request.query.get("group_id", "")
    team = find_team(gid)
    if not team:
        clan = request.query.get("clan_id", "")
        for t in load_all_team_files():
            if str(t.get("clan_id")) == str(clan):
                team = t
                break
    if not team:
        return _err("Squad not found")
    if not _owns_team(request, team):
        return _err("Not your squad", 403)
    bots = []
    for a in team.get("accounts", []):
        p = bot_payload(a.get("uid"), include_secret=True, team=team)
        bots.append({
            "nickname": p["nickname"], "level": p["level"], "region": p["region"],
            "account_id": p["account_id"], "auth_uid": p["auth_uid"],
            "password": p["password"], "token": p["token"],
        })
    return _ok(bots=bots)


async def api_history(request):
    sess, user = _session_user(request)
    if not user:
        return _err("Login required", 401)
    hist = _read_json(HISTORY_FILE, [])
    if not isinstance(hist, list):
        hist = []
    mine = [h for h in hist if str(h.get("username", "")).lower() ==
            str(user.get("username", "")).lower()]
    return _ok(history=mine[-100:])


async def api_notices(request):
    notices = _read_json(NOTICES_FILE, [])
    if not isinstance(notices, list):
        notices = []
    return _ok(notices=notices)


# ---------------------------------------------------------------------------
# Admin APIs
# ---------------------------------------------------------------------------
def _is_admin(request):
    sess, user = _session_user(request)
    if not user:
        return False
    return bool(user.get("is_admin")) or bool((sess or {}).get("admin"))


def _owns_team(request, team):
    """Multi-user isolation: a normal user may only touch their own squads."""
    sess, user = _session_user(request)
    if not user:
        return False
    if _is_admin(request):
        return True
    owner = str((team or {}).get("owner") or "")
    return not owner or owner.lower() == str(user.get("username", "")).lower()


async def api_admin_stats(request):
    if not _is_admin(request):
        return _err("Admin only", 403)
    users = load_users()
    coupons = _read_json(COUPONS_FILE, [])
    s = stats_payload()
    return _ok(
        total_users=len(users),
        total_credits=sum(int(u.get("credits") or 0) for u in users.values()),
        online_bots=s["total_online"],
        total_bots=s["total_accounts"],
        active_matches=s["total_active_matches"],
        total_glory=s["real_bots_glory"],
        total_coupons=sum(1 for c in (coupons if isinstance(coupons, list) else []) if not c.get("used_by")),
    )


async def api_admin_users(request):
    if not _is_admin(request):
        return _err("Admin only", 403)
    users = load_users()
    out = [{"username": u.get("username"), "credits": int(u.get("credits") or 0),
            "guilds": u.get("guilds", []), "is_admin": bool(u.get("is_admin"))}
           for u in users.values()]
    return _ok(users=out)


async def api_admin_user_action(request):
    if not _is_admin(request):
        return _err("Admin only", 403)
    b = await _body(request)
    username = str(b.get("username") or "").strip().lower()
    action = str(b.get("action") or "")
    users = load_users()
    if action == "create_user":
        if username in users:
            return _err("User already exists")
        pw = str(b.get("password") or "")
        if len(username) < 3 or len(pw) < 4:
            return _err("Username min 3 / password min 4")
        users[username] = {"username": username, "password": _pw_hash(username, pw),
                           "credits": max(0, int(b.get("credits") or 0)),
                           "guilds": [], "is_admin": False, "created_at": time.time()}
    elif username not in users:
        return _err("User not found")
    elif action == "reset_password":
        pw = str(b.get("password") or "")
        if len(pw) < 4:
            return _err("Password min 4 characters")
        users[username]["password"] = _pw_hash(username, pw)
    elif action == "delete_user":
        if username == ADMIN_USERNAME.lower():
            return _err("Cannot delete admin")
        users.pop(username, None)
        for token in list(SESSIONS):
            if SESSIONS[token].get("username") == username:
                SESSIONS.pop(token, None)
        _save_sessions()
    else:
        return _err("Unknown action")
    _write_json(USERS_FILE, users)
    add_log("Admin {} -> {}".format(action, username), "warning")
    return _ok(username=username)


async def api_admin_add_credits(request):
    if not _is_admin(request):
        return _err("Admin only", 403)
    b = await _body(request)
    username = str(b.get("username") or "").strip().lower()
    amount = int(b.get("amount") or 0)
    users = load_users()
    u = users.get(username)
    if not u:
        return _err("User not found")
    u["credits"] = max(0, int(u.get("credits") or 0) + amount)
    _write_json(USERS_FILE, users)
    return _ok(new_balance=u["credits"])


async def api_admin_create_coupon(request):
    if not _is_admin(request):
        return _err("Admin only", 403)
    b = await _body(request)
    credits = max(1, int(b.get("credits") or 1))
    count = max(1, min(20, int(b.get("count") or 1)))
    coupons = _read_json(COUPONS_FILE, [])
    if not isinstance(coupons, list):
        coupons = []
    codes = []
    for _ in range(count):
        code = "AASHISH-" + secrets.token_hex(4).upper()
        coupons.append({"code": code, "credits": credits, "used_by": None,
                        "created_at": int(time.time())})
        codes.append(code)
    _write_json(COUPONS_FILE, coupons)
    return _ok(code=codes[0], codes=codes, credits=credits)


async def api_admin_coupons(request):
    if not _is_admin(request):
        return _err("Admin only", 403)
    coupons = _read_json(COUPONS_FILE, [])
    if not isinstance(coupons, list):
        coupons = []
    return _ok(coupons=coupons)


async def api_admin_coupon_delete(request):
    if not _is_admin(request):
        return _err("Admin only", 403)
    b = await _body(request)
    coupons = _read_json(COUPONS_FILE, [])
    if not isinstance(coupons, list):
        coupons = []
    mode = str(b.get("mode") or "")
    if mode == "used":
        kept = [c for c in coupons if not c.get("used_by")]
        removed = len(coupons) - len(kept)
        coupons = kept
    else:
        code = str(b.get("code") or "").upper()
        kept = [c for c in coupons if str(c.get("code") or "").upper() != code]
        removed = len(coupons) - len(kept)
        coupons = kept
    _write_json(COUPONS_FILE, coupons)
    return _ok(removed=removed)


async def api_admin_notices(request):
    notices = _read_json(NOTICES_FILE, [])
    if not isinstance(notices, list):
        notices = []
    return _ok(notices=notices)


async def api_admin_notice_create(request):
    if not _is_admin(request):
        return _err("Admin only", 403)
    b = await _body(request)
    title = str(b.get("title") or "").strip()
    message = str(b.get("message") or "").strip()
    if not title or not message:
        return _err("Title and message required")
    notices = _read_json(NOTICES_FILE, [])
    if not isinstance(notices, list):
        notices = []
    notice = {"id": secrets.token_hex(6), "title": title, "message": message,
              "created_at": int(time.time())}
    notices.append(notice)
    _write_json(NOTICES_FILE, notices)
    return _ok(notice=notice)


async def api_admin_notice_dismiss(request):
    if not _is_admin(request):
        return _err("Admin only", 403)
    b = await _body(request)
    nid = str(b.get("id") or "")
    notices = _read_json(NOTICES_FILE, [])
    if not isinstance(notices, list):
        notices = []
    kept = [n for n in notices if str(n.get("id")) != nid]
    _write_json(NOTICES_FILE, kept)
    return _ok(removed=len(notices) - len(kept))


async def api_admin_history(request):
    if not _is_admin(request):
        return _err("Admin only", 403)
    hist = _read_json(HISTORY_FILE, [])
    if not isinstance(hist, list):
        hist = []
    return _ok(history=hist[-200:])


async def api_admin_squads(request):
    if not _is_admin(request):
        return _err("Admin only", 403)
    return _ok(teams=teams_payload())


async def api_admin_settings(request):
    if not _is_admin(request):
        return _err("Admin only", 403)
    if request.method == "POST":
        return web.json_response({"ok": True, **save_settings(await _body(request))})
    return web.json_response({"ok": True, **load_settings()})


async def api_admin_logs(request):
    if not _is_admin(request):
        return _err("Admin only", 403)
    return _ok(logs=list(br_engine.bot_state.logs or []))


async def api_admin_bulk_action(request):
    if not _is_admin(request):
        return _err("Admin only", 403)
    b = await _body(request)
    action = str(b.get("action") or "")
    synced = restarted = 0
    if action == "sync_guilds":
        data = _read_json(CLAN_HISTORY_FILE, {})
        if not isinstance(data, dict):
            data = {}
        for team in load_all_team_files():
            cid = str(team.get("clan_id") or "")
            if not cid:
                continue
            rec = data.get(cid) or {}
            rec["sync_ok"] = True
            rec.setdefault("region", team.get("region", "BD"))
            data[cid] = rec
            synced += 1
        _write_json(CLAN_HISTORY_FILE, data)
    elif action == "clear_logs":
        try:
            br_engine.bot_state.logs.clear()
        except Exception:
            pass
    elif action in ("resume_all", "pause_all"):
        accounts = list(br_engine.bot_state.accounts.keys())
        if not accounts:
            accounts = [str(r.get("uid")) for r in account_records()]
        for uid in accounts:
            await pause_account(uid, action == "pause_all")
        restarted = len(accounts)
    elif action == "restart_all":
        for uid, task in list(br_engine.bot_state.account_workers.items()):
            rec = find_account(uid) or {}
            await restart_worker(uid, rec.get("password"), rec.get("region"))
            restarted += 1
    else:
        return _err("Unknown action")
    add_log("Admin bulk: {}".format(action), "warning")
    return _ok(action=action, synced=synced, restarted=restarted)


# ---------------------------------------------------------------------------
# Application assembly
# ---------------------------------------------------------------------------
def create_web_app():
    app = web.Application(client_max_size=1024 * 1024)

    # Pages
    app.router.add_get("/", serve_login)
    app.router.add_get("/login", serve_login)
    app.router.add_get("/index", serve_index)
    app.router.add_get("/index.html", serve_index)
    app.router.add_get("/dashboard", serve_dashboard)
    app.router.add_get("/admin-panel", serve_admin)
    app.router.add_get("/admin-panel/", serve_admin)

    # Discord OAuth
    app.router.add_get("/auth/discord", serve_discord_auth)
    app.router.add_get("/auth/discord/callback", serve_discord_callback)

    # Static assets (specific file first so no-cache headers always apply)
    app.router.add_get("/assets/guild-emblem.png", serve_guild_emblem)
    if os.path.isdir(ASSETS_DIR):
        app.router.add_static("/assets/", ASSETS_DIR, name="assets")

    # Generic
    app.router.add_get("/api/ping", api_ping)
    app.router.add_get("/api/stats", api_stats)
    app.router.add_get("/api/state", api_state)
    app.router.add_get("/api/progress", api_progress)
    app.router.add_post("/api/logs/clear", api_logs_clear)

    # Accounts & squads
    app.router.add_post("/api/create_team", api_create_team)
    app.router.add_post("/api/account/add", api_account_add)
    app.router.add_post("/api/account/delete", api_account_delete)
    app.router.add_post("/api/account/refresh", api_account_refresh)
    app.router.add_post("/api/account/restart", api_account_restart)
    app.router.add_post("/api/account/pause", api_account_pause)
    app.router.add_post("/api/account/pause_all", api_account_pause_all)
    app.router.add_get("/api/teams", api_teams)
    app.router.add_post("/api/team/action", api_team_action)
    app.router.add_post("/api/team/delete", api_team_delete)
    app.router.add_get("/api/clan/info", api_clan_info)
    app.router.add_post("/api/clan/reset_baseline", api_clan_reset_baseline)

    # Auth & user
    app.router.add_post("/api/auth/register", api_register)
    app.router.add_post("/api/auth/login", api_login)
    app.router.add_post("/api/auth/logout", api_logout)
    app.router.add_get("/api/auth/me", api_me)
    app.router.add_post("/api/user/redeem", api_redeem)
    app.router.add_post("/api/user/start_guild", api_start_guild)
    app.router.add_post("/api/user/change_password", api_change_password)
    app.router.add_get("/api/user/squad_info", api_squad_info)
    app.router.add_get("/api/user/history", api_history)
    app.router.add_get("/api/notices", api_notices)

    # Admin
    app.router.add_post("/api/admin/login", api_admin_login)
    app.router.add_post("/api/admin/coupon/create", api_admin_create_coupon)
    app.router.add_post("/api/admin/coupon/delete", api_admin_coupon_delete)
    app.router.add_get("/api/admin/coupons", api_admin_coupons)
    app.router.add_get("/api/admin/users", api_admin_users)
    app.router.add_post("/api/admin/user/action", api_admin_user_action)
    app.router.add_post("/api/admin/credits/add", api_admin_add_credits)
    app.router.add_get("/api/admin/notices", api_admin_notices)
    app.router.add_post("/api/admin/notice/create", api_admin_notice_create)
    app.router.add_post("/api/admin/notice/dismiss", api_admin_notice_dismiss)
    app.router.add_get("/api/admin/stats", api_admin_stats)
    app.router.add_get("/api/admin/history", api_admin_history)
    app.router.add_get("/api/admin/squads", api_admin_squads)
    app.router.add_get("/api/admin/settings", api_admin_settings)
    app.router.add_post("/api/admin/settings", api_admin_settings)
    app.router.add_post("/api/admin/bulk", api_admin_bulk_action)
    app.router.add_get("/api/admin/logs", api_admin_logs)

    return app


async def start_web_server():
    """Start the website on the running asyncio loop. Returns (runner, site)."""
    global _WEB_CTX
    if _WEB_CTX is not None:
        return _WEB_CTX
    _install_log_bridge()
    if not getattr(br_engine.bot_state, "started_at", 0):
        br_engine.bot_state.started_at = time.time()
    app = create_web_app()
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, WEB_HOST, WEB_PORT)
    await site.start()
    _WEB_CTX = (runner, site)
    add_log("Web server online on port {}".format(WEB_PORT), "success")
    return _WEB_CTX


async def stop_web_server(ctx=None):
    global _WEB_CTX
    ctx = ctx or _WEB_CTX
    if not ctx:
        return
    runner, _site = ctx
    try:
        await runner.cleanup()
    except Exception:
        pass
    if _WEB_CTX is ctx:
        _WEB_CTX = None


async def run():
    """Standalone entry point: website controls the engine."""
    br_engine.print_colored("=" * 56, br_engine.Colors.MAGENTA)
    br_engine.print_colored("   A A S H I S H   G L O R Y   •   W E B   S Y S T E M", br_engine.Colors.CYAN)
    br_engine.print_colored("=" * 56, br_engine.Colors.MAGENTA)
    load_users()
    load_settings()
    await start_web_server()
    br_engine.print_success("Web Server Online -> http://localhost:{}".format(WEB_PORT))
    br_engine.print_info("User Portal   : http://localhost:{}/".format(WEB_PORT))
    br_engine.print_info("Guild Panel   : http://localhost:{}/dashboard".format(WEB_PORT))
    br_engine.print_info("Live Console  : http://localhost:{}/index".format(WEB_PORT))
    br_engine.print_info("Admin Panel   : http://localhost:{}/admin-panel".format(WEB_PORT))
    await _autoload_teams()
    try:
        while True:
            await asyncio.sleep(3600)
    except asyncio.CancelledError:
        await stop_web_server()


if __name__ == "__main__":
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        br_engine.print_warning("AASHISH Web System stopped.")

"""
Live guild/clan info fetcher for AASHISH GLORY.
Uses the supplied infoClan_pb2 (saved as infoClan_live_pb2.py) and the
game's GetClanMainPageInfo endpoint. Results are cached and persisted in
clan_history.json so the website always shows something, even offline.
"""

import os
import json
import time
import asyncio
import threading
import urllib.parse

import aiohttp

import main as br_engine
import infoClan_live_pb2 as clan_pb

CURRENT_DIR = br_engine.CURRENT_DIR
CLAN_HISTORY_FILE = os.path.join(CURRENT_DIR, "clan_history.json")

_CLAN_CACHE_TTL = 300.0
_clan_info_cache = {}
_clan_lock = asyncio.Lock()
_FILE_LOCK = threading.RLock()


def _load_clan_history():
    try:
        with open(CLAN_HISTORY_FILE, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_clan_history(data):
    tmp = CLAN_HISTORY_FILE + ".tmp"
    with _FILE_LOCK:
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2, ensure_ascii=False)
            os.replace(tmp, CLAN_HISTORY_FILE)
            return True
        except Exception as exc:
            print("[CLAN] history write error:", exc)
            return False


def _extract_guild_main_info(raw_bytes: bytes, cid: str, default_region: str):
    """Decode GuildInfoResponse from a raw HTTP body (user-supplied logic)."""
    if not raw_bytes or len(raw_bytes) < 10:
        return None
    for off in (0, 64, 48, 32, 16, 5, 6, 10, 8, 12, 4):
        if len(raw_bytes) <= off + 6:
            continue
        chunk = raw_bytes[off:]
        try:
            resp = clan_pb.GuildInfoResponse()
            resp.ParseFromString(chunk)
            gi = resp.guildInfo
            if gi and (gi.clanName or gi.clanId):
                info = {
                    "clan_id": str(gi.clanId or cid),
                    "clan_name": str(gi.clanName or "Guild " + str(cid)),
                    "captain_uid": int(gi.captainUid or 0),
                    "level": int(gi.clanLevel or 1),
                    "capacity": int(gi.capacity or 55),
                    "member_count": int(gi.memberNum or 0),
                    "slogan": str(gi.slogan or gi.description or ""),
                    "region": str(gi.region or default_region or "BD"),
                    "honor_points": int(gi.honorPoints or 0),
                    "total_glory": int(gi.totalActivity or 0),
                    "weekly_glory": int(gi.weeklyActivity or 0),
                    "next_reward_at": int(resp.nextRewardAt or 0),
                }
                members = {}
                for m in getattr(resp, "members", []) or []:
                    muid = str(getattr(m.basicInfo, "uid", 0) or 0)
                    if muid and muid != "0":
                        members[muid] = int(
                            getattr(m, "weeklyActivity", 0)
                            or getattr(m, "contribution", 0)
                            or getattr(m, "totalActivity", 0)
                            or 0)
                return info, members
        except Exception:
            pass
    return None


def _live_account(region="BD"):
    """Find a saved account with a usable JWT + server URL."""
    picked = None
    try:
        recs = br_engine.account_records() if hasattr(br_engine, "account_records") else []
    except Exception:
        recs = []
    try:
        if not recs:
            with open(br_engine.ACCOUNTS_FILE, "r", encoding="utf-8") as fh:
                recs = json.load(fh)
    except Exception:
        recs = []
    for rec in recs if isinstance(recs, list) else []:
        jwt = rec.get("jwt_token") or rec.get("token")
        if not jwt:
            continue
        picked = (jwt, rec.get("server_url") or "", rec.get("region") or region)
        if str(picked[2]).upper() == str(region).upper():
            break
    if not picked:
        try:
            cache = br_engine._load_token_cache() or {}
            for entry in cache.values():
                jwt = entry.get("token") or entry.get("jwt_token")
                if jwt:
                    picked = (jwt, entry.get("server_url") or "", entry.get("region") or region)
                    break
        except Exception:
            pass
    return picked


def _team_bots_for(cid):
    """Bots assigned to this guild - used as a real fallback when live HTTP fails."""
    bots = []
    folder = os.path.join(CURRENT_DIR, "teams")
    try:
        names = os.listdir(folder)
    except Exception:
        return bots
    for name in names:
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(folder, name), "r", encoding="utf-8") as fh:
                team = json.load(fh)
            if str(team.get("clan_id") or "") == str(cid):
                bots.extend(team.get("accounts", []) or [])
        except Exception:
            pass
    return bots


def _stored_payload(cid, region, ok=True):
    hist = _load_clan_history()
    rec = hist.get(str(cid)) or {}
    info = rec.get("last_info") or {}
    bots = _team_bots_for(cid)
    bot_glory = int(br_engine.GLORY_COUNT) if bots else 0
    weekly = int(rec.get("weekly_glory") or bot_glory or 0)
    initial = int(rec.get("initial_weekly_glory") or 0)
    captain = rec.get("captain_uid")
    if not captain and bots:
        captain = str(bots[0].get("account_id") or bots[0].get("uid") or "—")
    return {
        "ok": ok,
        "sync_ok": bool(rec.get("sync_ok") or bots),
        "clan_id": str(cid),
        "clan_name": rec.get("clan_name") or info.get("clan_name") or "Guild " + str(cid),
        "region": rec.get("region") or info.get("region") or region,
        "level": int(rec.get("level") or info.get("level") or 1),
        "capacity": int(rec.get("capacity") or info.get("capacity") or 55),
        "member_count": int(rec.get("member_count") or info.get("member_count") or len(bots) or 0),
        "captain_uid": captain or info.get("captain_uid") or "—",
        "slogan": rec.get("slogan") or info.get("slogan") or "",
        "honor_points": int(rec.get("honor_points") or info.get("honor_points") or 0),
        "total_glory": int(rec.get("total_glory") or info.get("total_glory") or bot_glory or 0),
        "weekly_glory": weekly,
        "initial_weekly_glory": initial,
        "weekly_gained": int(rec.get("weekly_gained") or max(0, weekly - initial)),
        "next_reward_at": int(rec.get("next_reward_at") or info.get("next_reward_at") or 0),
        "history": rec.get("history", [])[-30:],
        "member_glory": rec.get("member_glory", {}),
    }


async def fetch_clan_info_live(clan_id: str, region: str = "BD", force: bool = False):
    cid = str(clan_id or "").strip()
    if not cid or not cid.isdigit():
        return {"ok": False, "clan_id": cid, "clan_name": "Guild " + cid}

    now = time.time()
    cached = _clan_info_cache.get(cid)
    if not force and cached and (now - cached.get("ts", 0)) < _CLAN_CACHE_TTL:
        return cached["data"]

    async with _clan_lock:
        cached = _clan_info_cache.get(cid)
        if not force and cached and (now - cached.get("ts", 0)) < _CLAN_CACHE_TTL:
            return cached["data"]

        account = _live_account(region)
        if not account:
            return _stored_payload(cid, region)

        jwt, server_url, acc_region = account
        region = str(region or acc_region or "BD").upper()
        base = br_engine._normalize_server_url(server_url, region)
        url = base.rstrip("/") + "/GetClanMainPageInfo"
        host = urllib.parse.urlparse(base).netloc

        payload = bytes.fromhex(
            br_engine.encrypt_api(br_engine.create_proto({1: int(cid)}).hex()))
        headers = {
            "Authorization": "Bearer " + jwt,
            "Host": host,
            "Content-Type": "application/x-www-form-urlencoded",
            "X-Platform": "Android",
            "X-ClientVersion": "1.132.21",
            "X-Language": "en",
            "X-Region": region,
            "X-Device-Type": "android",
            "User-Agent": "Dalvik/2.1.0 (Linux; U; Android 11)",
        }

        try:
            timeout = aiohttp.ClientTimeout(total=12)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                response = await session.post(url, headers=headers, data=payload, ssl=False)
                raw = await response.read()
            parsed = _extract_guild_main_info(raw, cid, region)
            if not parsed:
                return _stored_payload(cid, region)
            info, member_glory = parsed

            hist = _load_clan_history()
            rec = hist.setdefault(cid, {
                "initial_total_glory": None,
                "initial_weekly_glory": None,
                "started_at": now,
                "history": [],
                "last_info": {},
            })
            weekly = int(info.get("weekly_glory") or 0)
            if rec.get("initial_weekly_glory") is None:
                rec["initial_weekly_glory"] = weekly
            if rec.get("initial_total_glory") is None:
                rec["initial_total_glory"] = int(info.get("total_glory") or 0)
            rec["last_info"] = info
            rec["sync_ok"] = True
            rec["region"] = info.get("region") or region
            for key in ("clan_name", "captain_uid", "level", "capacity",
                        "member_count", "slogan", "honor_points",
                        "total_glory", "weekly_glory", "next_reward_at"):
                rec[key] = info.get(key)
            rec["weekly_gained"] = max(
                0, weekly - int(rec.get("initial_weekly_glory") or 0))
            rec.setdefault("history", []).append({
                "time": time.strftime("%H:%M"),
                "weekly_glory": weekly,
                "total_glory": int(info.get("total_glory") or 0),
            })
            rec["history"] = rec["history"][-30:]
            rec["member_glory"] = member_glory
            hist[cid] = rec
            _save_clan_history(hist)

            data = _stored_payload(cid, region, ok=True)
            data["sync_ok"] = True
            data["ok"] = True
            _clan_info_cache[cid] = {"ts": now, "data": data}
            return data
        except Exception as exc:
            print("[CLAN] live fetch error:", exc)
            return _stored_payload(cid, region)

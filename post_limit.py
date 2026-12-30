"""
পোস্ট লিমিট — গ্রুপ ও চ্যানেল দুই জায়গাতেই কাজ করে

নিয়ম (২৪ ঘণ্টার rolling উইন্ডো):
  • Owner (গ্রুপ/চ্যানেলের ক্রিয়েটর)  -> সর্বোচ্চ OWNER_POST_LIMIT টি পোস্ট (ডিফল্ট ২০; 0 দিলে আনলিমিটেড)
  • Admin (আপনার বানানো অ্যাডমিন)     -> সর্বোচ্চ ADMIN_POST_LIMIT টি পোস্ট (ডিফল্ট ৩)
    লিমিটের বেশি দিলে বাড়তি পোস্ট সাথে সাথে ডিলিট।
    প্রতিটি পোস্টের ২৪ ঘণ্টা পর সেই স্লট আবার ফ্রি হয়।
  • সাধারণ মেম্বার -> এই লিমিট প্রযোজ্য না (তাদের জন্য আলাদা অ্যান্টি-স্প্যাম আছে)।
  • অ্যালবাম (একসাথে অনেক ছবি/ভিডিও) = ১টি পোস্ট। এডিট গোনা হয় না।
  • যে পোস্ট অন্য কারণে (গালি/১৮+) ডিলিট হয়, সেটা কোটা খরচ করে না।

কে পোস্ট করল — চেনার উপায়:
  • গ্রুপে সাধারণ মোডে অ্যাডমিনের user id দেখেই চেনা যায় (১০০% নির্ভুল)।
  • গ্রুপে অ্যাডমিন "Remain Anonymous" অন করলে টেলিগ্রাম user id দেয় না; শুধু Custom Title থাকলে
    সেটা (author_signature) দেয়। Custom Title মিললে চেনা যায়। না মিললে GROUP_ANON_POLICY অনুযায়ী:
        admin (ডিফল্ট) -> "anon" নামের একটা শেয়ার্ড অ্যাডমিন-বাকেট ধরে ADMIN লিমিট
        skip            -> কিছু করা হবে না
  • চ্যানেলে "Sign Messages" অন থাকলে নাম দেখে চেনা যায়। অফ থাকলে কে দিয়েছে জানার উপায় নেই,
    তাই চ্যানেলে লিমিট প্রয়োগ হয় না (শুধু লগে একবার সতর্কবার্তা)।

সেটিং (environment variable):
  ADMIN_POST_LIMIT=3          অ্যাডমিন পিছু পোস্ট সংখ্যা
  OWNER_POST_LIMIT=20         ওনার পিছু পোস্ট সংখ্যা (0 = আনলিমিটেড)
  POST_WINDOW_HOURS=24        উইন্ডো কত ঘণ্টার
  GROUP_ANON_POLICY=admin     admin | skip
  POST_LIMIT_FILE=post_limits.json   গণনা সেভ থাকার ফাইল (রিস্টার্টেও মনে থাকবে)
  (পুরনো CHANNEL_ADMIN_POST_LIMIT / CHANNEL_ADMIN_WINDOW_HOURS / CHANNEL_LIMIT_FILE-ও কাজ করবে)
"""
import asyncio
import html
import json
import logging
import os
import tempfile
import time

logger = logging.getLogger(__name__)


def _env_first(*names, default=""):
    for n in names:
        v = os.environ.get(n)
        if v is not None and str(v).strip() != "":
            return str(v).strip()
    return default


def _env_int(*names, default: int) -> int:
    try:
        return int(_env_first(*names, default=str(default)))
    except ValueError:
        return default


def _env_float(*names, default: float) -> float:
    try:
        return float(_env_first(*names, default=str(default)))
    except ValueError:
        return default


ADMIN_LIMIT = max(1, _env_int("ADMIN_POST_LIMIT", "CHANNEL_ADMIN_POST_LIMIT", default=3))
OWNER_LIMIT = max(0, _env_int("OWNER_POST_LIMIT", default=20))          # 0 = আনলিমিটেড
WINDOW_HOURS = _env_float("POST_WINDOW_HOURS", "CHANNEL_ADMIN_WINDOW_HOURS", default=24.0)
WINDOW_SECONDS = WINDOW_HOURS * 3600
STORE_FILE = _env_first("POST_LIMIT_FILE", "CHANNEL_LIMIT_FILE", default="post_limits.json")
ANON_POLICY = _env_first("GROUP_ANON_POLICY", default="admin").lower()
if ANON_POLICY not in ("admin", "skip"):
    ANON_POLICY = "admin"

ADMIN_INFO_TTL = 60          # অ্যাডমিন তালিকা ক্যাশ (সেকেন্ড)
FORCE_REFRESH_GAP = 5        # জোর করে রিফ্রেশ করার মধ্যে ন্যূনতম বিরতি (API স্প্যাম ঠেকাতে)
ALBUM_MEMORY = 120           # অ্যালবামের সিদ্ধান্ত কতক্ষণ মনে রাখা হবে
NOTICE_COOLDOWN = 120        # একই ব্যক্তিকে বারবার নোটিশ না দেওয়ার বিরতি
GROUP_NOTICE_SECONDS = 15    # গ্রুপের নোটিশ কত সেকেন্ড পর মুছবে

# ---------- ভেতরের অবস্থা ----------
_state: dict = {}            # {chat_id(str): {key: [timestamps]}}
_loaded = False
_lock = asyncio.Lock()       # গণনা/ফাইল সেভ একসাথে একটাই চলবে (রেস কন্ডিশন ঠেকাতে)
_albums: dict = {}           # (chat_id, media_group_id) -> (allowed, expire)
_info_cache: dict = {}       # chat_id -> {"exp", "at", "by_id", "by_name"}
_notice_sent: dict = {}      # (chat_id, key) -> last notice time
_warned_unsigned: set = set()
_tasks: set = set()


def _norm(name) -> str:
    return " ".join(str(name or "").split()).casefold()


def _fmt_hours() -> str:
    return str(int(WINDOW_HOURS)) if float(WINDOW_HOURS).is_integer() else f"{WINDOW_HOURS:g}"


def _fmt_wait(seconds: float) -> str:
    seconds = max(0, int(seconds))
    h, rem = divmod(seconds, 3600)
    m = rem // 60
    if h and m:
        return f"{h} ঘণ্টা {m} মিনিট"
    if h:
        return f"{h} ঘণ্টা"
    return f"{max(m, 1)} মিনিট"


# ---------- সেভ/লোড ----------
def _load_state():
    global _loaded, _state
    if _loaded:
        return
    _loaded = True
    try:
        with open(STORE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            _state = data
    except FileNotFoundError:
        _state = {}
    except Exception as exc:  # নষ্ট ফাইল হলে নতুন করে শুরু
        logger.error("পোস্ট-লিমিট ফাইল পড়া যায়নি, নতুন করে শুরু: %s", exc)
        _state = {}


def _prune(now: float):
    """মেয়াদ শেষ হওয়া টাইমস্ট্যাম্প ও খালি বাকেট ঝেড়ে ফেলে"""
    for chat_id in list(_state):
        bucket = _state[chat_id]
        for key in list(bucket):
            bucket[key] = [t for t in bucket[key] if now - t < WINDOW_SECONDS]
            if not bucket[key]:
                del bucket[key]
        if not bucket:
            del _state[chat_id]


def _save_state():
    try:
        _prune(time.time())
        folder = os.path.dirname(os.path.abspath(STORE_FILE))
        fd, tmp = tempfile.mkstemp(prefix=".postlimit-", dir=folder)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(_state, f)
        os.replace(tmp, STORE_FILE)  # অ্যাটমিক রিপ্লেস — মাঝপথে বন্ধ হলেও ফাইল নষ্ট হবে না
    except Exception as exc:
        logger.error("পোস্ট-লিমিট ফাইল সেভ করা যায়নি: %s", exc)


# ---------- অ্যাডমিন তথ্য ----------
async def _admin_info(bot, chat_id, force=False):
    """{"by_id": {uid: is_owner}, "by_name": {নাম/টাইটেল: {uid: is_owner}}}; আনা না গেলে None"""
    now = time.monotonic()
    cached = _info_cache.get(chat_id)
    if cached:
        if not force and cached["exp"] > now:
            return cached
        if force and now - cached["at"] < FORCE_REFRESH_GAP:
            return cached
    try:
        admins = await bot.get_chat_administrators(chat_id)
    except Exception as exc:
        logger.warning("অ্যাডমিন লিস্ট আনা যায়নি (%s): %s", chat_id, exc)
        return cached  # পুরনো ক্যাশ থাকলে সেটাই, নইলে None
    by_id: dict = {}
    by_name: dict = {}
    for a in admins:
        user = a.user
        if getattr(user, "is_bot", False):
            continue
        is_owner = getattr(a, "status", "") == "creator"
        by_id[user.id] = is_owner
        for k in {_norm(user.full_name), _norm(getattr(a, "custom_title", None))}:
            if k:
                by_name.setdefault(k, {})[user.id] = is_owner
    info = {"exp": now + ADMIN_INFO_TTL, "at": now, "by_id": by_id, "by_name": by_name}
    _info_cache[chat_id] = info
    return info


def invalidate_admin_cache(chat_id):
    _info_cache.pop(chat_id, None)


async def _match_signature(bot, chat_id, signature):
    """স্বাক্ষর (নাম/কাস্টম টাইটেল) থেকে অ্যাডমিন চেনা। রিটার্ন: ("owner"|"admin", key, uid) বা None (তথ্য আনা যায়নি)"""
    sig = _norm(signature)
    info = await _admin_info(bot, chat_id)
    if info is None:
        return None
    hit = info["by_name"].get(sig)
    if not hit:
        # নতুন অ্যাডমিন যোগ হয়ে থাকতে পারে -> একবার জোর করে রিফ্রেশ
        info = await _admin_info(bot, chat_id, force=True)
        if info is None:
            return None
        hit = info["by_name"].get(sig)
    if not hit:
        # তালিকায় নেই (নাম বদলেছে/অ্যাডমিন সরেছে) -> নিরাপদে সাধারণ অ্যাডমিনের মতোই লিমিট
        return ("admin", f"s{sig}", None)
    if len(hit) == 1:
        uid, is_owner = next(iter(hit.items()))
        return ("owner" if is_owner else "admin", f"u{uid}", uid)
    # একই নাম/টাইটেল একাধিক জনের -> আলাদা করা যায় না; কেউ ওনার না হলে শেয়ার্ড অ্যাডমিন বাকেট
    if all(hit.values()):
        uid = next(iter(hit))
        return ("owner", f"u{uid}", uid)
    return ("admin", f"s{sig}", None)


async def _identify(message, bot):
    """
    রিটার্ন: (role, key, uid)
      role = "owner" | "admin" | "skip"
    """
    chat = message.chat
    chat_id = chat.id
    user = message.from_user
    sig = getattr(message, "author_signature", None)

    # ---------- চ্যানেল ----------
    if chat.type == "channel":
        if not sig:
            if chat_id not in _warned_unsigned:
                _warned_unsigned.add(chat_id)
                logger.warning(
                    "চ্যানেল %s: পোস্টে স্বাক্ষর নেই। 'Sign Messages' অন না করলে পোস্ট-লিমিট কাজ করবে না।",
                    chat_id,
                )
            return ("skip", None, None)
        hit = await _match_signature(bot, chat_id, sig)
        return hit if hit else ("skip", None, None)

    # ---------- গ্রুপ ----------
    if getattr(message, "is_automatic_forward", False):
        return ("skip", None, None)
    sc = message.sender_chat
    anonymous = sc is not None and sc.id == chat_id
    if sc is not None and not anonymous:
        return ("skip", None, None)  # অন্য চ্যানেলের নামে পোস্ট = অ্যাডমিন না

    if not anonymous:
        if not user or getattr(user, "is_bot", False):
            return ("skip", None, None)
        info = await _admin_info(bot, chat_id)
        if info is None:
            return ("skip", None, None)
        if user.id not in info["by_id"]:
            info = await _admin_info(bot, chat_id, force=True)
            if info is None or user.id not in info["by_id"]:
                return ("skip", None, None)  # সাধারণ মেম্বার
        return ("owner" if info["by_id"][user.id] else "admin", f"u{user.id}", user.id)

    # অ্যানোনিমাস অ্যাডমিন
    if sig:
        hit = await _match_signature(bot, chat_id, sig)
        if hit:
            return hit
        return ("skip", None, None) if ANON_POLICY == "skip" else ("admin", f"s{_norm(sig)}", None)
    if ANON_POLICY == "skip":
        return ("skip", None, None)
    return ("admin", "anon", None)


# ---------- মূল চেক ----------
def _decide(chat_id, key, limit, media_group_id):
    """সিঙ্ক ফাংশন (লকের ভেতরে চলে)। রিটার্ন: (allowed, next_free_at বা None)"""
    now = time.time()
    for k in [k for k, v in _albums.items() if v[1] < now]:  # পুরনো অ্যালবাম-সিদ্ধান্ত ঝাড়ু
        _albums.pop(k, None)

    if media_group_id:
        prev = _albums.get((chat_id, media_group_id))
        if prev:
            return prev[0], None  # অ্যালবামের বাকি অংশে একই সিদ্ধান্ত

    _load_state()
    bucket = _state.setdefault(str(chat_id), {})
    stamps = [t for t in bucket.get(key, []) if now - t < WINDOW_SECONDS]

    if len(stamps) >= limit:
        bucket[key] = stamps
        free_at = min(stamps) + WINDOW_SECONDS
        allowed = False
    else:
        stamps.append(now)
        bucket[key] = stamps
        free_at = None
        allowed = True
        _save_state()

    if media_group_id:
        _albums[(chat_id, media_group_id)] = (allowed, now + ALBUM_MEMORY)
    return allowed, free_at


def _spawn(coro):
    task = asyncio.create_task(coro)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def _temp_notice(bot, chat_id, text, seconds):
    try:
        msg = await bot.send_message(chat_id, text, parse_mode="HTML")
        await asyncio.sleep(seconds)
        await msg.delete()
    except Exception:
        pass


async def _notify(message, bot, role, key, uid, limit, free_at):
    now = time.time()
    nkey = (message.chat_id, key)
    if now - _notice_sent.get(nkey, 0) <= NOTICE_COOLDOWN:
        return
    _notice_sent[nkey] = now
    if len(_notice_sent) > 2000:
        for k in [k for k, t in _notice_sent.items() if now - t > NOTICE_COOLDOWN]:
            _notice_sent.pop(k, None)

    role_bn = "ওনার" if role == "owner" else "অ্যাডমিন"
    wait = _fmt_wait(free_at - now) if free_at else "কিছুক্ষণ"
    body = (
        f"{role_bn} হিসেবে {_fmt_hours()} ঘণ্টায় সর্বোচ্চ <b>{limit}</b>টি পোস্ট দেওয়া যাবে। "
        f"লিমিট শেষ, তাই এই পোস্ট ডিলিট করা হয়েছে।\n⏳ আবার পোস্ট দিতে পারবেন: <b>{wait}</b> পর।"
    )
    if message.chat.type == "channel":
        # চ্যানেলে নোটিশ দেওয়া যায় না -> ইনবক্সে (শুধু যদি বটকে আগে /start করা থাকে)
        if uid:
            try:
                await bot.send_message(uid, "⛔ " + body, parse_mode="HTML")
            except Exception:
                pass
        return
    user = message.from_user
    who = user.mention_html() if (user and uid) else html.escape(getattr(message, "author_signature", None) or "অ্যাডমিন")
    _spawn(_temp_notice(bot, message.chat_id, f"⛔ {who}, {body}", GROUP_NOTICE_SECONDS))


async def enforce(message, bot) -> bool:
    """
    গ্রুপ/চ্যানেলের পোস্টে লিমিট প্রয়োগ করে।
    লিমিট পার হলে পোস্ট ডিলিট করে True রিটার্ন করে; নইলে False।
    ডিলিটের পারমিশন না থাকলে TelegramError উপরে ছেড়ে দেয় (ক্যালার ওয়ার্নিং দেখাবে)।
    """
    role, key, uid = await _identify(message, bot)
    if role == "skip":
        return False
    limit = OWNER_LIMIT if role == "owner" else ADMIN_LIMIT
    if limit <= 0:  # আনলিমিটেড
        return False

    async with _lock:
        allowed, free_at = _decide(message.chat_id, key, limit, getattr(message, "media_group_id", None))
    if allowed:
        return False

    await message.delete()
    logger.info("পোস্ট-লিমিট: ডিলিট chat=%s role=%s key=%s msg=%s", message.chat_id, role, key, message.message_id)
    await _notify(message, bot, role, key, uid, limit, free_at)
    return True

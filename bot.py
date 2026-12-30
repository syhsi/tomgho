import asyncio
import html
import inspect
import json
import logging
import os
import random
import re
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from telegram import (
    Update,
    ChatPermissions,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    BotCommand,
    ChatAdministratorRights,
    MessageEntity,
)
from telegram.constants import ParseMode, ChatMemberStatus, ChatType
from telegram.error import TelegramError, BadRequest, Forbidden
from telegram.ext import (
    ApplicationBuilder,
    ChatMemberHandler,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)
import nsfw
import post_limit

# ================= লগিং সেটআপ =================
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# ================= কনফিগারেশন =================
OWNER_NAME = "TOM TxP"
OWNER_USERNAME = "@tom_x_420"  # আপনার আসল টেলিগ্রাম ইউজারনেম দিন
SUPPORT_LINK = "https://t.me/txt406"  # আপনার চ্যানেল বা গ্রুপের লিংক দিন

# যে ইমোজিগুলো দিয়ে অ্যাডমিনদের পোস্টে রিঅ্যাকশন দেওয়া হবে
REACTION_EMOJIS = ["🔥", "❤️", "👍", "🤩", "💯", "🎉", "👏", "⚡", "🥰"]

# 'Add To Group' বাটন চাপলে গ্রুপে যে অ্যাডমিন পারমিশনগুলো চাওয়া হবে
# delete_messages  = লিংক ডিলিট করার জন্য
# restrict_members = স্প্যামারকে ব্যান করার জন্য
# invite_users     = ব্যান শেষে ইনভাইট লিংক বানানোর জন্য
ADD_TO_GROUP_RIGHTS = "delete_messages+restrict_members+invite_users"
# 'Add To Channel' বাটন: চ্যানেলে ডিলিট + রিঅ্যাকশন দিতে Admin লাগে
ADD_TO_CHANNEL_RIGHTS = "delete_messages+invite_users+manage_chat"

# ================= অ্যান্টি-স্প্যাম সেটিং =================
SPAM_LIMIT = 70            # এই সংখ্যার বেশি মেসেজ দিলে ব্যান (অর্থাৎ ৭১তম মেসেজেই)
SPAM_WINDOW = 60 * 60      # কত সময়ের হিসাব (১ ঘন্টা, সেকেন্ডে)
BAN_DURATION = 30 * 60     # কতক্ষণ ব্যান থাকবে (৩০ মিনিট, সেকেন্ডে)
ADMIN_CACHE_TTL = 60       # অ্যাডমিন লিস্ট কত সেকেন্ড ক্যাশ থাকবে (দ্রুত ডিলিটের জন্য)
WARNING_DELETE_AFTER = 10  # লিংক ওয়ার্নিং মেসেজ কত সেকেন্ড পর মুছবে

# ---------- দৈনিক লিংক লিমিট (অ্যাডমিন ছাড়া) ----------
LINK_LIMIT_PER_DAY = 7     # দিনে এত বার পর্যন্ত লিংক দিলে শুধু ডিলিট; ৮ম বারে ব্যান
LINK_BAN_DURATION = 0      # ব্যানের সময় সেকেন্ডে। 0 = পার্মানেন্ট ব্যান (যেমন 24*60*60 = ১ দিন)
LINK_DAY_TZ = timezone(timedelta(hours=6))  # বাংলাদেশ সময় (UTC+6); রাত ১২টায় দিন শেষ, কাউন্ট রিসেট

GROUP_ANONYMOUS_BOT_ID = 1087968824  # অ্যানোনিমাস অ্যাডমিন
TELEGRAM_SERVICE_ID = 777000         # লিংকড চ্যানেল থেকে অটো-ফরওয়ার্ড

# Small Caps স্টাইলের ম্যাপ (বাটনের লেখা সুন্দর দেখানোর জন্য)
SMALL_CAPS_MAP = dict(zip(
    "abcdefghijklmnopqrstuvwxyz",
    "ᴀʙᴄᴅᴇꜰɢʜɪᴊᴋʟᴍɴᴏᴘǫʀsᴛᴜᴠᴡxʏᴢ",
))

# লিংক ডিটেক্ট করার শক্তিশালী Regex প্যাটার্ন
LINK_PATTERN = re.compile(
    r"(https?://\S+|www\.\S+|t\.me/\S+|telegram\.me/\S+|bit\.ly/\S+|\b[a-zA-Z0-9-]+\.(com|net|org|xyz|info|biz|me|io|cc|tv|bd|in|ru|online|site|store)\b)",
    re.IGNORECASE,
)

# ================= টোকেন লোড করা =================
def load_token() -> str:
    token_file = "token.txt"
    if os.path.exists(token_file):
        with open(token_file, "r", encoding="utf-8") as f:
            token = f.read().strip()
            if token:
                return token
    env_token = os.environ.get("BOT_TOKEN", "8814957209:AAFZewfhHMMOXRVybQwhCeOz3ARSYs2EKq4").strip()
    if env_token:
        return env_token
    try:
        token = input("BotFather থেকে পাওয়া বটের টোকেন পেস্ট করুন: ").strip()
    except EOFError:
        token = ""
    if token:
        with open(token_file, "w", encoding="utf-8") as f:
            f.write(token)
    return token

# ================= হেল্পার ফাংশন =================
# ব্যাকগ্রাউন্ড টাস্কগুলো যাতে গার্বেজ-কালেক্ট না হয়
_background_tasks: set = set()


def spawn(coro):
    """মূল হ্যান্ডলারকে না আটকে কাজ ব্যাকগ্রাউন্ডে চালায়"""
    task = asyncio.create_task(coro)
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return task


# ---------- অ্যাডমিন ক্যাশ (প্রতি মেসেজে API কল না করার জন্য) ----------
_admin_cache: dict = {}   # chat_id -> (expire_time, {admin_ids})
_admin_locks: dict = {}   # chat_id -> asyncio.Lock


async def get_admin_ids(context: ContextTypes.DEFAULT_TYPE, chat_id: int):
    """গ্রুপের অ্যাডমিন আইডির সেট রিটার্ন করে। আনা না গেলে পুরনো ক্যাশ, তাও না থাকলে None"""
    now = time.monotonic()
    cached = _admin_cache.get(chat_id)
    if cached and cached[0] > now:
        return cached[1]
    lock = _admin_locks.setdefault(chat_id, asyncio.Lock())
    async with lock:
        cached = _admin_cache.get(chat_id)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        try:
            admins = await context.bot.get_chat_administrators(chat_id)
            ids = {a.user.id for a in admins}
            _admin_cache[chat_id] = (time.monotonic() + ADMIN_CACHE_TTL, ids)
            return ids
        except TelegramError as e:
            logger.warning(f"অ্যাডমিন লিস্ট আনা যায়নি ({chat_id}): {e}")
            return cached[1] if cached else None


async def on_chat_member_update(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """কেউ অ্যাডমিন হলে/অ্যাডমিন থেকে সরলে ক্যাশ সাথে সাথে রিফ্রেশ হবে"""
    if update.chat_member:
        _admin_cache.pop(update.chat_member.chat.id, None)
        post_limit.invalidate_admin_cache(update.chat_member.chat.id)


async def is_sender_exempt(message, user, chat, context):
    """
    True  -> অ্যাডমিন/ক্রিয়েটর (ছাড় পাবে)
    False -> সাধারণ সেন্ডার
    None  -> যাচাই করা যায়নি (fail-open: কিছু করা হবে না)
    """
    sender_chat = message.sender_chat
    if sender_chat:
        # অ্যানোনিমাস অ্যাডমিন (গ্রুপের নামে পোস্ট) বা লিংকড চ্যানেলের অটো-ফরওয়ার্ড
        if sender_chat.id == chat.id or message.is_automatic_forward:
            return True
        return False  # অন্য চ্যানেলের নামে পোস্ট = সাধারণ সেন্ডার
    if not user:
        return None
    if user.id in (GROUP_ANONYMOUS_BOT_ID, TELEGRAM_SERVICE_ID):
        return True
    admin_ids = await get_admin_ids(context, chat.id)
    if admin_ids is None:
        return None
    return user.id in admin_ids


# ---------- লিংক ডিটেকশন ----------
_INVISIBLE = re.compile("[\u200b-\u200f\u2060\ufeff]")


def contains_link(message) -> bool:
    text = _INVISIBLE.sub("", message.text or message.caption or "")
    entities = list(message.entities or []) + list(message.caption_entities or [])
    for e in entities:
        if e.type in (MessageEntity.URL, MessageEntity.TEXT_LINK):
            return True
    if LINK_PATTERN.search(text):
        return True
    # ইনলাইন বটের মাধ্যমে পাঠানো URL বাটন
    markup = message.reply_markup
    if markup and getattr(markup, "inline_keyboard", None):
        for row in markup.inline_keyboard:
            for btn in row:
                if getattr(btn, "url", None):
                    return True
    return False


# ---------- স্প্যাম কাউন্টার (১ ঘন্টায় ৭০টির বেশি মেসেজ) ----------
_msg_times: dict = defaultdict(deque)  # (chat_id, user_id) -> মেসেজের সময়গুলো


def register_message_and_check_spam(chat_id: int, user_id: int) -> bool:
    """মেসেজ গুনে। গত SPAM_WINDOW সেকেন্ডে SPAM_LIMIT-এর বেশি হলে True"""
    now = time.time()
    dq = _msg_times[(chat_id, user_id)]
    dq.append(now)
    cutoff = now - SPAM_WINDOW
    while dq and dq[0] < cutoff:
        dq.popleft()
    if len(dq) > SPAM_LIMIT:
        dq.clear()
        return True
    # মেমোরি পরিষ্কার রাখা
    if len(_msg_times) > 5000:
        for key in [k for k, v in _msg_times.items() if not v or v[-1] < cutoff]:
            _msg_times.pop(key, None)
    return False


# ---------- দৈনিক লিংক কাউন্টার ----------
# (chat_id, user_id) -> (তারিখ, যে মেসেজ আইডিগুলো গোনা হয়েছে)
# মেসেজ আইডি সেটে রাখা হয়, তাই একই মেসেজ বারবার এডিট করলে একাধিকবার গোনা হয় না
_link_counts: dict = {}


def register_link_and_count(chat_id: int, user_id: int, message_id: int) -> int:
    """আজকের জন্য এই ইউজারের লিংক-সংখ্যা (এই মেসেজসহ) রিটার্ন করে"""
    today = datetime.now(LINK_DAY_TZ).date()
    key = (chat_id, user_id)
    entry = _link_counts.get(key)
    if not entry or entry[0] != today:
        entry = (today, set())
        _link_counts[key] = entry
    entry[1].add(message_id)
    count = len(entry[1])
    # মেমোরি পরিষ্কার রাখা: আগের দিনের এন্ট্রি মুছে ফেলা
    if len(_link_counts) > 5000:
        for k in [k for k, v in _link_counts.items() if v[0] != today]:
            _link_counts.pop(k, None)
    return count


def reset_link_count(chat_id: int, user_id: int):
    _link_counts.pop((chat_id, user_id), None)


# ---------- পারমিশন নেই হলে গ্রুপে জানানো (১০ মিনিটে একবার) ----------
_perm_warned: dict = {}


async def warn_missing_rights(context, chat_id: int, what: str):
    now = time.monotonic()
    if now - _perm_warned.get((chat_id, what), -1e9) < 600:
        return
    _perm_warned[(chat_id, what)] = now
    try:
        msg = await context.bot.send_message(
            chat_id,
            f"⚠️ আমার <b>{what}</b> পারমিশন নেই! আমাকে Admin বানিয়ে এই পারমিশন দিন।",
            parse_mode=ParseMode.HTML,
        )
        await asyncio.sleep(30)
        await msg.delete()
    except TelegramError:
        pass


async def send_temp_message(context, chat_id: int, text: str, delete_after: int):
    """মেসেজ পাঠিয়ে কিছুক্ষণ পর মুছে দেয়"""
    try:
        msg = await context.bot.send_message(chat_id, text, parse_mode=ParseMode.HTML)
        await asyncio.sleep(delete_after)
        await msg.delete()
    except TelegramError:
        pass


async def add_reaction(context, chat_id: int, message_id: int):
    """র‍্যান্ডম ইমোজি রিঅ্যাকশন। কোনো ইমোজি চ্যাটে অনুমোদিত না হলে পরেরটা চেষ্টা করে"""
    emojis = random.sample(REACTION_EMOJIS, k=len(REACTION_EMOJIS))
    for emoji in emojis[:4]:
        try:
            await context.bot.set_message_reaction(
                chat_id=chat_id, message_id=message_id, reaction=emoji, is_big=False,
            )
            return
        except BadRequest as e:
            if "reaction_invalid" in str(e).lower():
                continue  # এই চ্যানেলে এই ইমোজি অনুমোদিত নয়, অন্যটা চেষ্টা
            logger.warning(f"রিঅ্যাকশন দিতে সমস্যা হয়েছে ({chat_id}): {e}")
            return
        except Exception as e:
            logger.warning(f"রিঅ্যাকশন দিতে সমস্যা হয়েছে ({chat_id}): {e}")
            return


# অ্যালবামের প্রতিটি ছবিতে নয়, একটিতেই রিঅ্যাকশন দেওয়ার জন্য
_reacted_albums: dict = {}


def _album_already_reacted(chat_id: int, media_group_id) -> bool:
    if not media_group_id:
        return False
    now = time.monotonic()
    for k in [k for k, t in _reacted_albums.items() if now - t > 600]:
        _reacted_albums.pop(k, None)
    key = (chat_id, media_group_id)
    if key in _reacted_albums:
        return True
    _reacted_albums[key] = now
    return False


async def ban_spammer_temporarily(context, chat, user):
    """৩০ মিনিটের জন্য ব্যান করে, সময় শেষে আনব্যান করে ইনভাইট লিংক পাঠায়"""
    until = datetime.now(timezone.utc) + timedelta(seconds=BAN_DURATION)
    try:
        await context.bot.ban_chat_member(chat.id, user.id, until_date=until)
    except Forbidden:
        logger.error("ব্যান করার পারমিশন নেই! বটকে Admin বানিয়ে 'Ban users' দিন।")
        spawn(warn_missing_rights(context, chat.id, "Ban users (Restrict members)"))
        return
    except BadRequest as e:
        logger.error(f"ব্যান করতে ব্যর্থ ({user.id}): {e}")
        if "rights" in str(e).lower() or "administrator" in str(e).lower():
            spawn(warn_missing_rights(context, chat.id, "Ban users (Restrict members)"))
        return

    logger.info(f"স্প্যামার ব্যান: {user.id} ({chat.id}) - {BAN_DURATION // 60} মিনিট")
    minutes = BAN_DURATION // 60
    spawn(send_temp_message(
        context, chat.id,
        f"🚫 {user.mention_html()} কে ১ ঘন্টায় <b>{SPAM_LIMIT}</b>টির বেশি মেসেজ (স্প্যাম) দেওয়ায় "
        f"<b>{minutes} মিনিটের</b> জন্য ব্যান করা হলো।\n<i>— {html.escape(OWNER_NAME)} Security System</i>",
        60,
    ))
    spawn(unban_and_invite_later(context, chat, user))


async def ban_link_spammer(context, chat, user):
    """দিনে LINK_LIMIT_PER_DAY-এর বেশি লিংক দিলে ব্যান (LINK_BAN_DURATION=0 হলে পার্মানেন্ট)"""
    permanent = LINK_BAN_DURATION <= 0
    try:
        if permanent:
            await context.bot.ban_chat_member(chat.id, user.id)
        else:
            until = datetime.now(timezone.utc) + timedelta(seconds=LINK_BAN_DURATION)
            await context.bot.ban_chat_member(chat.id, user.id, until_date=until)
    except Forbidden:
        logger.error("ব্যান করার পারমিশন নেই! বটকে Admin বানিয়ে 'Ban users' দিন।")
        spawn(warn_missing_rights(context, chat.id, "Ban users (Restrict members)"))
        return
    except BadRequest as e:
        logger.error(f"লিংক-স্প্যামারকে ব্যান করতে ব্যর্থ ({user.id}): {e}")
        if "rights" in str(e).lower() or "administrator" in str(e).lower():
            spawn(warn_missing_rights(context, chat.id, "Ban users (Restrict members)"))
        return

    reset_link_count(chat.id, user.id)
    logger.info(f"লিংক-স্প্যামার ব্যান: {user.id} ({chat.id}) - {'পার্মানেন্ট' if permanent else f'{LINK_BAN_DURATION // 60} মিনিট'}")
    duration_text = "<b>স্থায়ীভাবে</b>" if permanent else f"<b>{LINK_BAN_DURATION // 60} মিনিটের</b> জন্য"
    spawn(send_temp_message(
        context, chat.id,
        f"🔨 {user.mention_html()} কে একদিনে <b>{LINK_LIMIT_PER_DAY}</b> বারের বেশি লিংক দেওয়ায় "
        f"{duration_text} ব্যান করা হলো।\n<i>— {html.escape(OWNER_NAME)} Security System</i>",
        60,
    ))
    if not permanent:
        spawn(unban_and_invite_later(context, chat, user, LINK_BAN_DURATION))


async def unban_and_invite_later(context, chat, user, duration: int = None):
    await asyncio.sleep((BAN_DURATION if duration is None else duration) + 5)
    try:
        await context.bot.unban_chat_member(chat.id, user.id, only_if_banned=True)
    except TelegramError as e:
        logger.warning(f"আনব্যান করতে সমস্যা ({user.id}): {e}")
        return
    # টেলিগ্রামের নিয়মে বট কাউকে জোর করে অ্যাড করতে পারে না;
    # তাই ইনভাইট লিংক ইউজারকে ইনবক্সে পাঠানো হয় (ইউজার বট স্টার্ট করা থাকলে)
    try:
        if chat.username:
            link = f"https://t.me/{chat.username}"
        else:
            invite = await context.bot.create_chat_invite_link(
                chat.id, member_limit=1,
                expire_date=datetime.now(timezone.utc) + timedelta(hours=24),
            )
            link = invite.invite_link
        await context.bot.send_message(
            user.id,
            f"✅ আপনার ব্যান শেষ হয়েছে। আবার গ্রুপে যোগ দিতে পারেন:\n{link}",
            disable_web_page_preview=True,
        )
    except TelegramError as e:
        logger.info(f"ইনভাইট লিংক পাঠানো যায়নি ({user.id}): {e}")



# ================= কমান্ড হ্যান্ডলার =================
def small_caps(text: str) -> str:
    """ইংরেজি লেখাকে স্টাইলিশ Small Caps ফন্টে রূপান্তর করে (যেমন: Add To Group -> ᴀᴅᴅ ᴛᴏ ɢʀᴏᴜᴘ)"""
    return "".join(SMALL_CAPS_MAP.get(c, SMALL_CAPS_MAP.get(c.lower(), c)) for c in text)


def build_main_keyboard(bot_username: str) -> InlineKeyboardMarkup:
    """স্টাইলিশ 'Add To Group' বাটনসহ মেইন কিবোর্ড"""
    add_url = f"https://t.me/{bot_username}?startgroup=true&admin={ADD_TO_GROUP_RIGHTS}"
    add_channel_url = f"https://t.me/{bot_username}?startchannel=true&admin={ADD_TO_CHANNEL_RIGHTS}"
    support_url = SUPPORT_LINK
    owner_url = f"https://t.me/{OWNER_USERNAME.lstrip('@')}"
    keyboard = [
        [InlineKeyboardButton(f"➕ {small_caps('Add To Group')} ✨", url=add_url)],
        [InlineKeyboardButton(f"📢 {small_caps('Add To Channel')} ✨", url=add_channel_url)],
        [
            InlineKeyboardButton(f"👑 {small_caps('Owner')}", url=owner_url),
            InlineKeyboardButton(f"📢 {small_caps('Support')}", url=support_url),
        ],
    ]
    return InlineKeyboardMarkup(keyboard)


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/start কমান্ডের রিপ্লাই (সাথে Add To Group বাটন)"""
    user = update.effective_user
    name = html.escape(user.first_name or "বন্ধু")
    owner = html.escape(OWNER_NAME)
    text = (
        f"✨ <b>আসসালামু আলাইকুম, {name}!</b> ✨\n\n"
        f"🤖 আমি <b>{owner}</b> এর অফিসিয়াল সিকিউরিটি ও অটো-রিঅ্যাকশন বট।\n\n"
        f"🛡️ <b>আমার প্রধান কাজগুলো:</b>\n"
        f"🚫 সাধারণ মেম্বার লিংক দিলে অটোমেটিক ডিলিট\n"
        f"👑 অ্যাডমিনদের লিংক ও মেসেজ সম্পূর্ণ নিরাপদ\n"
        f"💖 অ্যাডমিনদের পোস্টে সুন্দর ইমোজি রিঅ্যাকশন\n"
        f"⏱️ লিংক দিলে ১ সেকেন্ডের মধ্যেই ডিলিট\n"
        f"🔨 দিনে {LINK_LIMIT_PER_DAY} বারের বেশি লিংক দিলে অটো ব্যান\n"
        f"🧹 ১ ঘন্টায় {SPAM_LIMIT}টির বেশি মেসেজ দিলে {BAN_DURATION // 60} মিনিটের জন্য অটো ব্যান\n"
        f"🔞 ১৮+ ছবি/ভিডিও/GIF/স্টিকার দিলে সাথে সাথে ডিলিট ও ব্যান\n\n"
        f"💖 চ্যানেলের প্রতিটি নতুন পোস্টে অটো ইমোজি রিঅ্যাকশন\n\n"
        f"➕ <b>আমাকে আপনার গ্রুপ বা চ্যানেলে অ্যাড করতে নিচের বাটনে চাপ দিন</b> 👇\n"
        f"<i>(সিলেক্ট করলেই প্রয়োজনীয় পারমিশনসহ অ্যাডমিন হয়ে যাবো)</i>\n\n"
        f"👑 <b>বট ওনার:</b> <code>{owner}</code>\n"
        f"📌 কমান্ডগুলো দেখতে /help লিখুন।"
    )
    await update.effective_message.reply_text(
        text,
        parse_mode=ParseMode.HTML,
        reply_markup=build_main_keyboard(context.bot.username),
        disable_web_page_preview=True,
    )


# ================= ওয়েলকাম মেসেজ সিস্টেম =================
_recent_welcomes: dict = {}   # (chat_id, user_id) -> সময়; একই সদস্যকে দুইবার ওয়েলকাম না দেওয়ার জন্য
WELCOME_DEDUPE_SECONDS = 60

_BN_DIGITS = str.maketrans("0123456789", "০১২৩৪৫৬৭৮৯")


def _claim_welcome(chat_id: int, user_id: int) -> bool:
    """True হলে এই সদস্যকে ওয়েলকাম দেওয়া যাবে (await-এর আগেই চেক হয়, তাই ডুপ্লিকেট হয় না)"""
    now = time.monotonic()
    key = (chat_id, user_id)
    last = _recent_welcomes.get(key)
    if last is not None and now - last < WELCOME_DEDUPE_SECONDS:
        return False
    _recent_welcomes[key] = now
    if len(_recent_welcomes) > 2000:
        for k in [k for k, t in _recent_welcomes.items() if now - t > WELCOME_DEDUPE_SECONDS]:
            _recent_welcomes.pop(k, None)
    return True


def build_welcome_text(member, chat_title: str, member_count) -> str:
    """সালাম দিয়ে শুরু হওয়া সুন্দর ওয়েলকাম মেসেজ (HTML)"""
    shown = f"@{member.username}" if member.username else (member.first_name or "নতুন সদস্য")
    mention = f'<a href="tg://user?id={member.id}">{html.escape(shown)}</a>'
    title = html.escape(chat_title or "আমাদের গ্রুপ")
    owner = html.escape(OWNER_NAME)

    count_line = ""
    if member_count:
        count_line = f"👑 তুমি আমাদের <b>{str(member_count).translate(_BN_DIGITS)} নম্বর</b> সদস্য! 🎊\n\n"

    return (
        "🌙✨ <b>আসসালামু আলাইকুম</b> ✨🌙\n"
        "🌹 <i>ওয়া রাহমাতুল্লাহি ওয়া বারাকাতুহ</i> 🌹\n\n"
        "╔═══════════════════╗\n"
        "  🌸 <b>W E L C O M E</b> 🌸\n"
        "╚═══════════════════╝\n\n"
        f"🎉 স্বাগতম, {mention}! 💖\n"
        f"🏡 <b>{title}</b> পরিবারে তোমাকে জানাই আন্তরিক অভিনন্দন! 🥳\n\n"
        f"{count_line}"
        "📜 <b>গ্রুপের নিয়মকানুন:</b>\n"
        "🚫 অ্যাডমিন ছাড়া কেউ লিংক শেয়ার করবে না\n"
        "🔞 ১৮+ ছবি বা ভিডিও দিলে সাথে সাথে ব্যান\n"
        "💬 সবার সাথে সুন্দর ও ভদ্রভাবে কথা বলবে\n"
        "💗 সবাইকে সম্মান করবে, স্প্যাম করবে না\n"
        "🤝 একে অপরকে সাহায্য করবে\n\n"
        "✨ আশা করি আমাদের সাথে তোমার সময়টা হবে দারুণ আনন্দের! 🌟\n"
        "🥳 <b>আবারও স্বাগতম — Enjoy your stay!</b> 🎊\n\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"🛡️ <i>Secured by {owner}</i> ⚡"
    )


def welcome_keyboard() -> InlineKeyboardMarkup:
    owner_url = f"https://t.me/{OWNER_USERNAME.lstrip('@')}"
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("👑 Owner", url=owner_url),
        InlineKeyboardButton("📢 Support", url=SUPPORT_LINK),
    ]])


async def send_member_welcome(context, chat, member):
    """একজন নতুন সদস্যের জন্য ওয়েলকাম মেসেজ পাঠায়"""
    if member.is_bot or member.id == context.bot.id:
        return
    if not _claim_welcome(chat.id, member.id):
        return

    member_count = None
    try:
        member_count = await context.bot.get_chat_member_count(chat.id)
    except TelegramError:
        pass

    text = build_welcome_text(member, chat.title, member_count)
    try:
        await context.bot.send_message(
            chat_id=chat.id,
            text=text,
            parse_mode=ParseMode.HTML,
            reply_markup=welcome_keyboard(),
            disable_web_page_preview=True,
        )
        logger.info(
            "Welcome sent: user_id=%s username=%s chat_id=%s",
            member.id, member.username or "no_username", chat.id,
        )
    except TelegramError:
        # পাঠানো না গেলে আবার চেষ্টার সুযোগ রাখতে ক্লেইম মুছে দেওয়া হলো
        _recent_welcomes.pop((chat.id, member.id), None)
        logger.exception(
            "নতুন সদস্যের ওয়েলকাম পাঠানো যায়নি: user_id=%s chat_id=%s",
            member.id, chat.id,
        )


def _is_present(member) -> bool:
    """সদস্য এখন গ্রুপে আছে কি না"""
    if member.status in (ChatMemberStatus.MEMBER, ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER):
        return True
    if member.status == ChatMemberStatus.RESTRICTED:
        return bool(getattr(member, "is_member", False))
    return False


async def welcome_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    chat_member আপডেট থেকে ওয়েলকাম: ইনভাইট লিংক, জয়েন-রিকোয়েস্ট অ্যাপ্রুভ বা অ্যাডমিন অ্যাড করলেও কাজ করে
    (যেসব ক্ষেত্রে টেলিগ্রাম 'new_chat_members' সার্ভিস মেসেজ পাঠায় না)।
    """
    cmu = update.chat_member
    if not cmu or cmu.chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        return
    if _is_present(cmu.old_chat_member) or not _is_present(cmu.new_chat_member):
        return
    await send_member_welcome(context, cmu.chat, cmu.new_chat_member.user)


async def welcome_new_group(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """গ্রুপে নতুন সদস্য যোগ হলেই ইউজারনেম-ভিত্তিক সালাম ও ওয়েলকাম পাঠায়।"""
    message = update.effective_message
    chat = update.effective_chat

    if not message or not chat or chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        return

    members = message.new_chat_members or []
    if not members:
        return

    for member in members:
        # বট নিজে গ্রুপে যোগ হলে আলাদা পরিচিতিমূলক বার্তা।
        if member.id == context.bot.id:
            try:
                me = await context.bot.get_chat_member(chat.id, context.bot.id)
                is_admin = me.status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER)
            except TelegramError as exc:
                logger.warning("বটের অ্যাডমিন স্ট্যাটাস যাচাই করা যায়নি: %s", exc)
                is_admin = False

            owner = html.escape(OWNER_NAME)
            status_line = (
                "✅ আমি এখন অ্যাডমিন! প্রয়োজনীয় পারমিশনসহ কাজের জন্য প্রস্তুত।"
                if is_admin else
                "⚠️ অনুগ্রহ করে আমাকে Admin করুন এবং প্রয়োজনীয় পারমিশন দিন।"
            )
            bot_text = (
                f"🎉 <b>আমাকে গ্রুপে যুক্ত করার জন্য ধন্যবাদ!</b> 🎉\n\n"
                f"🛡️ আমি <b>{owner}</b> Security Bot।\n"
                "🚫 গ্রুপের নিয়ম অনুযায়ী লিংক নিয়ন্ত্রণে সাহায্য করব।\n"
                "💖 অ্যাডমিনদের পোস্টে রিঅ্যাকশন দিতে পারব।\n\n"
                f"{status_line}"
            )
            try:
                await context.bot.send_message(
                    chat_id=chat.id, text=bot_text, parse_mode=ParseMode.HTML
                )
                logger.info("Bot welcome sent in chat %s", chat.id)
            except TelegramError:
                logger.exception("বট-অ্যাড ওয়েলকাম পাঠানো যায়নি: chat=%s", chat.id)
            continue

        await send_member_welcome(context, chat, member)


def make_admin_rights(**wanted):
    """যেকোনো PTB ভার্সনে কাজ করে: দরকারি সব ফিল্ড নিজে থেকে False দিয়ে ভরে দেয়।"""
    params = inspect.signature(ChatAdministratorRights).parameters
    data = {}
    for name, param in params.items():
        if name in ("self", "api_kwargs") or param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
            continue
        if name in wanted:
            data[name] = wanted[name]
        elif param.default is inspect.Parameter.empty:
            data[name] = False  # required ফিল্ড (যেমন can_post_stories) ডিফল্ট False
    return ChatAdministratorRights(**data)


async def post_init(app):
    """বট চালুর সময় ডিফল্ট অ্যাডমিন রাইটস ও কমান্ড মেনু সেট করে"""
    try:
        # 'Add To Group' চাপলে টেলিগ্রাম এই রাইটসগুলো আগে থেকেই টিক দিয়ে রাখবে
        await app.bot.set_my_default_administrator_rights(
            rights=make_admin_rights(is_anonymous=False, can_manage_chat=True, can_delete_messages=True, can_manage_video_chats=False, can_restrict_members=True, can_promote_members=False, can_change_info=False, can_invite_users=True, can_pin_messages=False, can_post_stories=False, can_edit_stories=False, can_delete_stories=False),
            for_channels=False,
        )
        # চ্যানেলে অ্যাড করলেও 'Delete messages' আগে থেকে টিক থাকবে (১৮+ পোস্ট ডিলিটের জন্য)
        await app.bot.set_my_default_administrator_rights(
            rights=make_admin_rights(is_anonymous=False, can_manage_chat=True, can_delete_messages=True, can_manage_video_chats=False, can_restrict_members=False, can_promote_members=False, can_change_info=False, can_invite_users=True, can_post_messages=False, can_edit_messages=False, can_post_stories=False, can_edit_stories=False, can_delete_stories=False),
            for_channels=True,
        )
        await app.bot.set_my_commands(
            [
                BotCommand("start", "বট চালু করুন ও Add To Group বাটন দেখুন"),
                BotCommand("help", "কমান্ড তালিকা"),
                BotCommand("owner", "ওনারের পরিচয়"),
                BotCommand("admins", "গ্রুপের অ্যাডমিন লিস্ট"),
                BotCommand("rules", "গ্রুপের নিয়মকানুন"),
                BotCommand("id", "আইডি দেখুন"),
                BotCommand("ping", "বট অ্যাক্টিভ কি না চেক করুন"),
            ]
        )
    except Exception as e:  # এখানে সমস্যা হলেও বট চালু থাকবে
        logger.warning(f"post_init সেটআপে সমস্যা: {e}")

    # 18+ ডিটেক্টর আগেই লোড করে নেওয়া, যাতে প্রথম মিডিয়ায় দেরি বা ব্যর্থতা না হয়
    try:
        await asyncio.to_thread(nsfw.get_detector)
        logger.info("✅ 18+ ডিটেক্টর (NudeNet) প্রস্তুত")
    except Exception as exc:
        logger.error("❌ 18+ ডিটেক্টর লোড হয়নি — ছবি/ভিডিও স্ক্যান কাজ করবে না: %s", exc)
    import shutil as _shutil
    if not _shutil.which("ffmpeg"):
        logger.error("❌ ffmpeg নেই — ভিডিও/GIF শুধু থাম্বনেইল দিয়ে স্ক্যান হবে। ffmpeg ইনস্টল করুন।")

async def owner_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/owner কমান্ড - TOM TxP এর পরিচয়"""
    text = (
        f"╔══════════════════════╗\n"
        f"   👑 **OWNER PROFILE** 👑\n"
        f"╚══════════════════════╝\n\n"
        f"🔥 **নাম:** **{OWNER_NAME}**\n"
        f"🌟 **পরিচয়:** গ্রুপ অ্যাডমিন ও বট ক্রিয়েটর\n"
        f"💬 **ইউজারনেম:** {OWNER_USERNAME}\n"
        f"🔗 **সাপোর্ট/চ্যানেল:** {SUPPORT_LINK}\n\n"
        f"✨ *\"মানুষকে সম্মান দিন, গ্রুপের নিয়ম মেনে চলুন!\"*\n"
        f"━━━━━━━━━━━━━━━━━━━━━━\n"
        f"Powered by **{OWNER_NAME}** ⚡"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN, disable_web_page_preview=True)

async def admin_list_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/admins কমান্ড - গ্রুপের অ্যাডমিনদের তালিকা দেখায়"""
    chat = update.effective_chat
    if chat.type == "private":
        await update.message.reply_text("এই কমান্ডটি শুধুমাত্র গ্রুপে কাজ করে!")
        return

    try:
        admins = await context.bot.get_chat_administrators(chat.id)
        text = f"🛡️ **{chat.title}** এর অ্যাডমিন প্যানেল:\n━━━━━━━━━━━━━━━━━━\n"
        for admin in admins:
            if admin.user.is_bot:
                continue
            status = "👑 ক্রিয়েটর" if admin.status == ChatMemberStatus.OWNER else "⭐ অ্যাডমিন"
            name = admin.user.full_name
            text += f"{status}: **{name}**\n"
        text += f"━━━━━━━━━━━━━━━━━━\nManaged by **{OWNER_NAME}** Bot 🤖"
        await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)
    except TelegramError as e:
        await update.message.reply_text(f"অ্যাডমিন লিস্ট আনতে সমস্যা হয়েছে: {e}")

async def rules_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/rules কমান্ড - গ্রুপের নিয়মকানুন"""
    text = (
        f"📜 **গ্রুপের নিয়মকানুন ({OWNER_NAME}):**\n\n"
        f"১. অ্যাডমিন ছাড়া কেউ কোনো ধরনের **লিংক** শেয়ার করবেন না।\n"
        f"   (দিনে {LINK_LIMIT_PER_DAY} বারের বেশি লিংক দিলে অটো ব্যান)\n"
        f"২. স্প্যাম বা অপ্রয়োজনীয় মেসেজ দেওয়া নিষেধ।\n"
        f"   ১৮+ ছবি/ভিডিও/GIF/স্টিকার দিলে সাথে সাথে ডিলিট ও ব্যান।\n"
        f"৩. সবার সাথে ভদ্র ও সম্মানজনক ব্যবহার করুন।\n"
        f"৪. অ্যাডমিনদের সিদ্ধান্তই চূড়ান্ত।\n\n"
        f"⚠️ *লিংক দিলে বট অটোমেটিক ডিলিট করে দেবে!*"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)

async def id_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/id কমান্ড - ইউজার এবং গ্রুপের আইডি দেখায়"""
    user = update.effective_user
    chat = update.effective_chat
    text = (
        f"🆔 **আপনার আইডি:** `{user.id}`\n"
        f"💬 **গ্রুপ/চ্যাট আইডি:** `{chat.id}`"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/help কমান্ড"""
    text = (
        f"📖 **{OWNER_NAME} Bot - কমান্ড তালিকা:**\n\n"
        f"/start - বট চালু করুন ও তথ্য দেখুন\n"
        f"/owner - ওনার (**{OWNER_NAME}**) এর পরিচয়\n"
        f"/admins - গ্রুপের সকল অ্যাডমিনদের লিস্ট\n"
        f"/rules - গ্রুপের নিয়মকানুন\n"
        f"/id - আপনার ও গ্রুপের আইডি দেখুন\n"
        f"/ping - বট অ্যাক্টিভ আছে কি না চেক করুন\n\n"
        f"⚙️ *নোট: গ্রুপে অ্যান্টি-লিংক এবং অটো-রিঅ্যাকশন চালু করতে বটকে অবশ্যই **Admin** বানাতে হবে (Delete messages পারমিশনসহ)।*"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.MARKDOWN)

async def ping_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/ping কমান্ড"""
    await update.message.reply_text(f"🏓 **Pong!**\n{OWNER_NAME} এর বট ১০০% অ্যাক্টিভ এবং কাজ করছে! ✅", parse_mode=ParseMode.MARKDOWN)


# ================= 18+ মিডিয়া মডারেশন =================
# স্ক্যানিং লজিক nsfw.py-তে। এখানে শুধু ডিলিট + ব্যান অংশ।
async def remove_and_ban_nsfw(context, chat, message, user):
    """নিষিদ্ধ মিডিয়া মুছে পোস্টদাতাকে গ্রুপ থেকে ব্যান করে।"""
    try:
        await message.delete()
    except TelegramError as exc:
        logger.error("18+ মিডিয়া ডিলিট করা যায়নি: %s", exc)
        spawn(warn_missing_rights(context, chat.id, "Delete messages"))

    sender_chat = message.sender_chat
    until = None if nsfw.NSFW_BAN_PERMANENT else datetime.now(timezone.utc) + timedelta(days=1)
    duration_text = "স্থায়ীভাবে" if nsfw.NSFW_BAN_PERMANENT else "২৪ ঘণ্টার জন্য"

    try:
        if sender_chat and sender_chat.id != chat.id:
            # অন্য চ্যানেলের নামে পোস্ট: চ্যানেলটিকেই ব্যান করতে হয়
            await context.bot.ban_chat_sender_chat(chat.id, sender_chat.id)
            who = html.escape(sender_chat.title or "চ্যানেল")
        elif user and user.id not in (GROUP_ANONYMOUS_BOT_ID, TELEGRAM_SERVICE_ID):
            if until is None:
                await context.bot.ban_chat_member(chat.id, user.id)
            else:
                await context.bot.ban_chat_member(chat.id, user.id, until_date=until)
            who = user.mention_html()
        else:
            return
        logger.warning("NSFW media removed and sender banned: chat=%s user=%s", chat.id,
                       user.id if user else None)
        spawn(send_temp_message(
            context, chat.id,
            f"🚫 {who} নিষিদ্ধ (১৮+) মিডিয়া পোস্ট করায় {duration_text} ব্যান করা হয়েছে।\n"
            f"🛡️ <i>{html.escape(OWNER_NAME)} Security System</i>",
            45,
        ))
    except TelegramError as exc:
        logger.error("18+ মিডিয়া পোস্টদাতাকে ব্যান করা যায়নি: %s", exc)
        spawn(warn_missing_rights(context, chat.id, "Ban users (Restrict members)"))


# ================= মেসেজ মনিটরিং (অ্যান্টি-লিংক + অ্যান্টি-স্প্যাম + অটো রিঅ্যাকশন) =================

# ================= অ্যান্টি-গালি (তাৎক্ষণিক টেক্সট/ক্যাপশন চেক) =================
# তালিকাটি ইচ্ছাকৃতভাবে সাধারণ অপমানসূচক শব্দে সীমিত; গ্রুপভেদে
# TOM_BAD_WORDS="word1,word2" দিয়ে অতিরিক্ত শব্দ যোগ করা যাবে।
_BAD_WORDS = {
    "fuck", "fucking", "fucker", "motherfucker", "shit", "bullshit",
    "bitch", "bastard", "asshole", "dickhead", "cunt",
    "মাদারচোদ", "মাদারচুৎ", "খানকির", "খানকি", "চোদা", "চুদ",
    "চুদা", "চুতিয়া", "চুতিয়া", "বাল", "হারামজাদা", "হারামি",
    "কুত্তারবাচ্চা", "শুয়োরেরবাচ্চা", "শুয়োরেরবাচ্চা",
}
_BAD_WORDS.update(
    w.strip().lower() for w in os.environ.get("TOM_BAD_WORDS", "").split(",")
    if w.strip()
)
_BAD_TRANSLATE = str.maketrans({
    "০":"0", "১":"1", "২":"2", "৩":"3", "৪":"4", "৫":"5",
    "৬":"6", "৭":"7", "৮":"8", "৯":"9",
    "@":"a", "$":"s", "0":"o", "1":"i", "!":"i", "3":"e", "4":"a",
})
_BAD_SEPARATORS = re.compile(r"[\W_]+", re.UNICODE)

def contains_profanity(message) -> bool:
    raw = " ".join(filter(None, [
        getattr(message, "text", None), getattr(message, "caption", None)
    ])).lower().translate(_BAD_TRANSLATE)
    if not raw:
        return False
    # punctuation/emoji/space দিয়ে অক্ষর ভাঙলেও ধরার জন্য compact রূপ
    compact = _BAD_SEPARATORS.sub("", raw)
    for word in _BAD_WORDS:
        w = word.lower().translate(_BAD_TRANSLATE)
        if not w:
            continue
        if w in compact:
            return True
        # স্বাভাবিক লেখায় আলাদা শব্দ হিসেবেও মিল
        if re.search(r"(?<!\w)" + re.escape(w) + r"(?!\w)", raw, re.UNICODE):
            return True
    return False

async def delete_moderated_message(message, reason: str):
    try:
        await message.delete()
        logger.info("%s message deleted: chat=%s message=%s", reason,
                    message.chat_id, message.message_id)
        return True
    except TelegramError as exc:
        logger.error("%s message delete failed: %s", reason, exc)
        return False


def is_working_mod_command(message) -> bool:
    """অ্যাডমিনের সফল /nsfw /nsfwset /unnsfw (মিডিয়ায় রিপ্লাই করে) — এগুলো পোস্ট-কোটা খরচ করে না"""
    text = (message.text or "").strip()
    if not text.startswith("/"):
        return False
    cmd = text.split()[0][1:].split("@")[0].lower()
    target = message.reply_to_message
    return cmd in ("nsfw", "nsfwset", "unnsfw") and bool(target) and nsfw.has_media(target)


async def handle_group_messages(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.effective_message
    chat = update.effective_chat
    user = update.effective_user

    if not message or not chat or chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP, ChatType.CHANNEL):
        return

    # বটের নিজের মেসেজ ইগনোর করা
    if user and user.id == context.bot.id:
        return

    # গালি থাকলে অ্যাডমিনসহ সবার পোস্ট/ক্যাপশন সাথে সাথে ডিলিট (এডিট করলেও)
    if contains_profanity(message):
        await delete_moderated_message(message, "Profanity")
        return

    # শুধু টেক্সট/ক্যাপশনেও 18+ কীওয়ার্ড থাকলে সঙ্গে সঙ্গে ডিলিট
    text_caption = (getattr(message, "text", None) or "") + " " + (getattr(message, "caption", None) or "")
    if nsfw.text_has_keyword(text_caption):
        await delete_moderated_message(message, "18+ keyword")
        return

    # চ্যানেল পোস্ট: ১৮+ মিডিয়া স্ক্যান + সাথে সাথে ডিলিট (লিংক/স্প্যাম/ব্যান লজিক চ্যানেলে নেই)
    if chat.type == ChatType.CHANNEL:
        scan_failed = False
        try:
            if await nsfw.scan_message(message, context.bot):
                await message.delete()
                return
        except TelegramError as exc:
            logger.error("চ্যানেলের 18+ পোস্ট ডিলিট করা যায়নি: %s", exc)
            spawn(warn_missing_rights(context, chat.id, "Delete messages"))
            return
        except Exception as exc:
            logger.error("চ্যানেল মিডিয়া স্ক্যান ব্যর্থ: %s", exc)
            scan_failed = True

        # পোস্ট লিমিট: Owner ও অ্যাডমিনের আলাদা সীমা (এডিট গোনা হয় না)
        if update.edited_channel_post is None:
            limited = False
            try:
                limited = await post_limit.enforce(message, context.bot)
            except TelegramError as exc:
                logger.error("চ্যানেলের লিমিট-পার পোস্ট ডিলিট করা যায়নি: %s", exc)
                spawn(warn_missing_rights(context, chat.id, "Delete messages"))
            except Exception as exc:
                logger.error("চ্যানেল পোস্ট-লিমিট চেক ব্যর্থ: %s", exc)
            # নতুন পোস্টে অটো রিঅ্যাকশন (এডিটে নয়; যাচাই-না-হওয়া মিডিয়া ও লিমিটে ডিলিট হওয়া পোস্টে নয়)
            if (not limited and not scan_failed
                    and not _album_already_reacted(chat.id, message.media_group_id)):
                spawn(add_reaction(context, chat.id, message.message_id))
        return

    is_edit = update.edited_message is not None
    has_link = contains_link(message)  # সিঙ্ক চেক, কোনো API কল নেই

    exempt = await is_sender_exempt(message, user, chat, context)

    # 18+ মিডিয়া: সাধারণ মেম্বার বা যাচাই-না-হওয়া সেন্ডার স্ক্যান হবে।
    # অ্যাডমিনকে বট ব্যান করতে পারে না, তাই ডিফল্টে অ্যাডমিন বাদ (NSFW_SCAN_ADMINS=true দিলে অ্যাডমিনের মিডিয়াও ডিলিট হবে)।
    scan_failed = False
    if exempt is not True or nsfw.NSFW_SCAN_ADMINS:  # exempt None (অ্যাডমিন লিস্ট না পেলেও) স্ক্যান হবে
        try:
            if await nsfw.scan_message(message, context.bot):
                if exempt is True:
                    try:
                        await message.delete()
                    except TelegramError as exc:
                        logger.error("অ্যাডমিনের 18+ মিডিয়া ডিলিট করা যায়নি: %s", exc)
                else:
                    await remove_and_ban_nsfw(context, chat, message, user)
                return
        except Exception as exc:
            # স্ক্যানার ব্যর্থ হলে সাধারণ মিডিয়া ভুল করে ডিলিট/ব্যান করা হবে না।
            logger.error("মিডিয়া মডারেশন স্ক্যান ব্যর্থ; এই মিডিয়াটি যাচাই হয়নি: %s", exc)
            scan_failed = True

    # অ্যাডমিন -> লিংক ও সাধারণ মেসেজ নিরাপদ, শুধু রিঅ্যাকশন
    # (যে মিডিয়া যাচাই করা যায়নি তাতে রিঅ্যাকশন দেওয়া হবে না)
    if exempt is True:
        limited = False
        # পোস্ট লিমিট: Owner = OWNER_POST_LIMIT, অ্যাডমিন = ADMIN_POST_LIMIT (২৪ ঘণ্টায়); এডিট গোনা হয় না
        if not is_edit and not is_working_mod_command(message):
            try:
                limited = await post_limit.enforce(message, context.bot)
            except TelegramError as exc:
                logger.error("লিমিট-পার পোস্ট ডিলিট করা যায়নি: %s", exc)
                spawn(warn_missing_rights(context, chat.id, "Delete messages"))
            except Exception as exc:
                logger.error("পোস্ট-লিমিট চেক ব্যর্থ: %s", exc)
        if not is_edit and not scan_failed and not limited:
            spawn(add_reaction(context, chat.id, message.message_id))
        return

    # যাচাই করা যায়নি -> কিছু করা হবে না (fail-open)
    if exempt is None:
        return

    # সাধারণ মেম্বার + লিংক -> সাথে সাথে ডিলিট (সবার আগে)
    if has_link:
        # আজকের লিংক-সংখ্যা গোনা (শুধু সাধারণ ইউজার; চ্যানেলের নামে পোস্ট হলে শুধু ডিলিট)
        link_count = None
        if user and not message.sender_chat:
            link_count = register_link_and_count(chat.id, user.id, message.message_id)
        over_limit = link_count is not None and link_count > LINK_LIMIT_PER_DAY

        try:
            await message.delete()
            if not over_limit:
                name = user.mention_html() if user else html.escape(message.sender_chat.title or "")
                counter_line = (
                    f"⚠️ আজ লিংক দিয়েছেন: <b>{link_count}/{LINK_LIMIT_PER_DAY}</b> — "
                    f"সীমা পার হলে অটো ব্যান!\n"
                    if link_count is not None else ""
                )
                spawn(send_temp_message(
                    context, chat.id,
                    f"🚫 <b>দুঃখিত, {name}!</b>\n"
                    f"এই গ্রুপে অ্যাডমিন ছাড়া কোনো ধরনের <b>লিংক</b> শেয়ার করা নিষেধ।\n"
                    f"{counter_line}"
                    f"<i>— {html.escape(OWNER_NAME)} Security System</i>",
                    WARNING_DELETE_AFTER,
                ))
        except Forbidden:
            logger.error("মেসেজ ডিলিট করার পারমিশন নেই! বটকে Admin বানান।")
            spawn(warn_missing_rights(context, chat.id, "Delete messages"))
        except BadRequest as e:
            logger.error(f"মেসেজ ডিলিট করতে ব্যর্থ: {e}")
            if "rights" in str(e).lower() or "can't be deleted" in str(e).lower():
                spawn(warn_missing_rights(context, chat.id, "Delete messages"))

        # দিনে ৭ বারের বেশি (৮ম বারে) লিংক দিলে ব্যান
        if over_limit:
            await ban_link_spammer(context, chat, user)
            return

    # অ্যান্টি-স্প্যাম: ১ ঘন্টায় ৭০টির বেশি মেসেজ -> ৩০ মিনিট ব্যান (এডিট গোনা হয় না)
    if user and not message.sender_chat and not is_edit:
        if register_message_and_check_spam(chat.id, user.id):
            await ban_spammer_temporarily(context, chat, user)


# ================= অ্যাডমিন কমান্ড: মিস হওয়া ১৮+ মিডিয়া শিখিয়ে দেওয়া =================
async def _admin_only_target(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """অ্যাডমিন কি না ও রিপ্লাই করা মেসেজ আছে কি না যাচাই; ঠিক থাকলে টার্গেট মেসেজ রিটার্ন করে।"""
    message = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    if not message or not chat or chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        return None
    if await is_sender_exempt(message, user, chat, context) is not True:
        return None
    target = message.reply_to_message
    if not target or not nsfw.has_media(target):
        spawn(send_temp_message(
            context, chat.id,
            "ℹ️ কোনো ১৮+ ছবি/স্টিকার/ভিডিওতে <b>রিপ্লাই</b> করে এই কমান্ড দিন।\n"
            "<code>/nsfw</code> — এই মিডিয়া ব্লক\n"
            "<code>/nsfwset</code> — স্টিকার হলে পুরো প্যাক ব্লক\n"
            "<code>/unnsfw</code> — ব্লক তুলে নিন",
            20,
        ))
        return None
    return target


async def _silent_delete(message):
    try:
        await message.delete()
    except TelegramError:
        pass


async def nsfw_block_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/nsfw বা /nsfwset (রিপ্লাই করে): মিডিয়া ডিলিট + ব্লকলিস্টে সেভ, পরে এটা আর কেউ দিতে পারবে না।"""
    target = await _admin_only_target(update, context)
    if not target:
        return
    with_set = (update.effective_message.text or "").lstrip("/").split()[0].lower().startswith("nsfwset")
    n = nsfw.block_media(target, include_sticker_set=with_set)
    await _silent_delete(target)
    await _silent_delete(update.effective_message)
    spawn(send_temp_message(
        context, update.effective_chat.id,
        "✅ ব্লকলিস্টে যোগ হয়েছে" + (" (পুরো স্টিকার প্যাক সহ)" if with_set else "")
        + f" — এখন থেকে এটা পোস্ট করলেই সাথে সাথে ডিলিট। ({n})", 10))


async def nsfw_unblock_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/unnsfw (রিপ্লাই করে): ভুল করে ব্লক হলে তুলে নেওয়া (স্টিকার প্যাকও)।"""
    target = await _admin_only_target(update, context)
    if not target:
        return
    nsfw.unblock_media(target, include_sticker_set=True)
    spawn(send_temp_message(context, update.effective_chat.id, "♻️ ব্লকলিস্ট থেকে সরানো হয়েছে।", 10))

# ================= মেইন ফাংশন =================
def main():
    token = load_token()
    if not token:
        print("\n[!] এরর: বটের টোকেন পাওয়া যায়নি!")
        print("অনুগ্রহ করে 'token.txt' ফাইলের ভেতরে আপনার BotFather টোকেনটি পেস্ট করে সেভ করুন।\n")
        return

    print(f"========================================")
    print(f"  {OWNER_NAME} Telegram Bot Starting...  ")
    print(f"========================================")

    app = (
        ApplicationBuilder()
        .token(token)
        .post_init(post_init)
        .concurrent_updates(True)  # একটা মেসেজ আটকে থাকলে বাকিগুলো দেরি হবে না
        .build()
    )

    # কমান্ড রেজিস্ট্রেশন
    app.add_handler(CommandHandler("start", start_command))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("owner", owner_command))
    app.add_handler(CommandHandler("admins", admin_list_command))
    app.add_handler(CommandHandler("rules", rules_command))
    app.add_handler(CommandHandler("id", id_command))
    app.add_handler(CommandHandler("ping", ping_command))
    app.add_handler(CommandHandler(["nsfw", "nsfwset"], nsfw_block_command))
    app.add_handler(CommandHandler("unnsfw", nsfw_unblock_command))

    # বটকে নতুন গ্রুপে অ্যাড করলে ওয়েলকাম মেসেজ
    app.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, welcome_new_group), group=-2)

    # ইনভাইট লিংক/জয়েন-রিকোয়েস্ট/অ্যাড — যেভাবেই জয়েন করুক, ওয়েলকাম যাবে (ডুপ্লিকেট আটকানো আছে)
    app.add_handler(ChatMemberHandler(welcome_chat_member, ChatMemberHandler.CHAT_MEMBER), group=-3)

    # অ্যাডমিন ক্যাশ রিফ্রেশ (কেউ অ্যাডমিন হলে/সরলে)
    app.add_handler(ChatMemberHandler(on_chat_member_update, ChatMemberHandler.CHAT_MEMBER))

    # গ্রুপের সব ধরনের মেসেজ মনিটরিং (টেক্সট, ছবি, ভিডিও, কমান্ড, এডিট করা মেসেজ সবই)
    # group=-1 মানে কমান্ড হ্যান্ডলারের আগে চলবে, তাই "/cmd link" দিয়েও ফাঁকি দেওয়া যাবে না
    app.add_handler(
        MessageHandler(filters.ALL & ~filters.StatusUpdate.ALL, handle_group_messages),
        group=-1,
    )

    print(f"[✓] {OWNER_NAME} এর বট সফলভাবে চালু হয়েছে! (বন্ধ করতে Ctrl+C চাপুন)")
    app.run_polling(
        drop_pending_updates=True,
        allowed_updates=["message", "edited_message", "channel_post", "edited_channel_post",
                         "chat_member", "my_chat_member", "callback_query"],
    )

if __name__ == "__main__":
    main()

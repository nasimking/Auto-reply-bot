# -*- coding: utf-8 -*-
"""
ONWER_SHAMIM style Telegram Bot
--------------------------------
* /start  -> Home page with 2 buttons: "CONTACT AI" and "REAL CONTACT"
* CONTACT AI   -> user message পাঠালে আগে Auto Reply (admin যা সেট করেছে) মিলিয়ে দেখে,
                  না মিললে AI উত্তর দেয়।
* REAL CONTACT -> user এর মেসেজ সরাসরি Admin এর কাছে যায়, Admin রিপ্লাই দিলে user পায়।
* Admin Panel  -> /setchannel /setlink /setfallback /addreply /replies /toggle
                  /deletereply /stats /adminclose (+ /setprompt)

Run:  python main.py
"""

import asyncio
import json
import logging
import os
import tempfile
from collections import defaultdict, deque

import httpx
from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    Update,
)
from telegram.constants import ChatAction
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)


# ----------------------------------------------------------------------------
# CONFIG (.env ফাইল বা Environment Variable থেকে নেওয়া হয়)
# ----------------------------------------------------------------------------
# ===== এখানেই বসাও (আলাদা .env লাগবে না) =====================================
BOT_TOKEN = "9011962018:AAECYNdJYcOE5lglbf70ITdWY6YXV9LmNto"      # @BotFather থেকে পাওয়া টোকেন, যেমন "123456:ABCdef..."
ADMIN_ID = 7232836383                           # তোমার Telegram numeric chat ID, যেমন 123456789 (@userinfobot থেকে)

# AI সেটিংস: "anthropic" (Claude) অথবা "openai" (OpenAI / Groq / OpenRouter ইত্যাদি)
AI_PROVIDER = "anthropic"
AI_API_KEY = ""                        # AI এর API key (খালি রাখলে শুধু Auto Reply/Fallback চলবে)
AI_MODEL = "claude-haiku-5-5"          # openai হলে যেমন "gpt-4o-mini"
AI_BASE_URL = "https://api.openai.com/v1"  # শুধু openai-compatible এর জন্য
# ================================================================================

# চাইলে Environment Variable দিয়েও override করা যাবে (হোস্টিং এর জন্য সুবিধা)
BOT_TOKEN = os.getenv("BOT_TOKEN", BOT_TOKEN).strip()
ADMIN_ID = int(os.getenv("ADMIN_ID", ADMIN_ID) or 0)
AI_PROVIDER = os.getenv("AI_PROVIDER", AI_PROVIDER).lower()
AI_API_KEY = os.getenv("AI_API_KEY", AI_API_KEY)
AI_MODEL = os.getenv("AI_MODEL", AI_MODEL)
AI_BASE_URL = os.getenv("AI_BASE_URL", AI_BASE_URL).rstrip("/")

DATA_FILE = os.getenv("DATA_FILE", "data.json")

WELCOME_TEXT = (
    "স্বাগতম! যেকোনো প্রশ্ন লিখে পাঠান। চ্যানেল, লিংক বা সাধারণ প্রশ্ন—"
    "সবকিছুর জন্য মেসেজ করতে পারবেন।\n\n"
    "নিচের বাটন থেকে বেছে নিন:"
)
DEFAULT_PROMPT = (
    "তুমি একটি Telegram বটের সহায়ক AI। ইউজার যে ভাষায় লেখে সেই ভাষাতেই (বেশিরভাগ সময় বাংলা) "
    "ছোট, বন্ধুত্বপূর্ণ ও পরিষ্কার উত্তর দাও। উত্তর ৪-৫ লাইনের বেশি করো না।"
)
BTN_AI = "🤖 CONTACT AI"
BTN_REAL = "👤 REAL CONTACT"
BTN_BACK_AI = "🔙 AI মোডে ফিরুন"
BTN_LINK_DEFAULT = "🔔 লিংক ওপেন করুন"
ADMIN_PANEL_BTN = "⚙️ Admin Panel"

logging.basicConfig(format="%(asctime)s | %(levelname)s | %(message)s", level=logging.INFO)
log = logging.getLogger("bot")
logging.getLogger("httpx").setLevel(logging.WARNING)

# ----------------------------------------------------------------------------
# DATABASE (সহজ JSON ফাইল)
# ----------------------------------------------------------------------------
_default_db = {
    "settings": {
        "channel": "",          # force-join চ্যানেল (@username বা -100...), খালি = বন্ধ
        "link": "",             # ডিফল্ট লিংক বাটন
        "fallback": "দুঃখিত, এখন উত্তর দিতে পারছি না। একটু পরে আবার চেষ্টা করুন।",
        "ai_enabled": True,
        "prompt": DEFAULT_PROMPT,
    },
    "replies": [],              # [{"q":..., "a":..., "url":...}]
    "users": {},                # {"uid": {"name":..., "mode":"ai"|"real"}}
    "relay": {},                # {"admin_msg_id": user_id}
    "stats": {"messages": 0, "ai_replies": 0, "auto_replies": 0, "real_msgs": 0},
}
_db_lock = asyncio.Lock()


def load_db() -> dict:
    if os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            for k, v in _default_db.items():  # নতুন key থাকলে merge
                if k not in data:
                    data[k] = json.loads(json.dumps(v))
            for k, v in _default_db["settings"].items():
                data["settings"].setdefault(k, v)
            for k, v in _default_db["stats"].items():
                data["stats"].setdefault(k, v)
            return data
        except Exception as e:  # noqa: BLE001
            log.error("data.json পড়া যায়নি: %s", e)
    return json.loads(json.dumps(_default_db))


DB = load_db()


def save_db() -> None:
    d = os.path.dirname(os.path.abspath(DATA_FILE)) or "."
    fd, tmp = tempfile.mkstemp(dir=d, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(DB, f, ensure_ascii=False, indent=2)
    os.replace(tmp, DATA_FILE)


def is_admin(user_id: int) -> bool:
    return ADMIN_ID != 0 and user_id == ADMIN_ID


def get_mode(uid: int) -> str:
    return DB["users"].get(str(uid), {}).get("mode", "ai")


def set_mode(uid: int, mode: str) -> None:
    DB["users"].setdefault(str(uid), {"name": ""})["mode"] = mode
    save_db()


# ----------------------------------------------------------------------------
# KEYBOARDS
# ----------------------------------------------------------------------------
# Telegram বাটনের রঙ: "primary" = নীল, "success" = সবুজ, "danger" = লাল
def ibtn(text: str, style: str = "primary", **kw) -> InlineKeyboardButton:
    return InlineKeyboardButton(text, api_kwargs={"style": style}, **kw)


def kbtn(text: str, style: str = "primary") -> KeyboardButton:
    return KeyboardButton(text, api_kwargs={"style": style})


def home_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [ibtn(BTN_AI, "primary", callback_data="mode_ai")],
            [ibtn(BTN_REAL, "success", callback_data="mode_real")],
        ]
    )


def real_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[ibtn(BTN_BACK_AI, "danger", callback_data="mode_ai")]])


def link_kb(url: str) -> InlineKeyboardMarkup | None:
    url = (url or "").strip()
    if not url:
        return None
    return InlineKeyboardMarkup([[ibtn(BTN_LINK_DEFAULT, "primary", url=url)]])


def admin_entry_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup([[kbtn(ADMIN_PANEL_BTN, "primary")]], resize_keyboard=True)


def admin_panel_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [kbtn("/setchannel", "primary"), kbtn("/setlink", "success")],
            [kbtn("/setfallback", "primary"), kbtn("/addreply", "success")],
            [kbtn("/replies", "primary"), kbtn("/toggle", "success")],
            [kbtn("/deletereply", "danger"), kbtn("/stats", "primary")],
            [kbtn("/setprompt", "success")],
            [kbtn("/adminclose", "danger")],
        ],
        resize_keyboard=True,
    )


# ----------------------------------------------------------------------------
# AI
# ----------------------------------------------------------------------------
HISTORY: dict[int, deque] = defaultdict(lambda: deque(maxlen=10))
_http = httpx.AsyncClient(timeout=60)


async def ask_ai(uid: int, text: str) -> str | None:
    """AI থেকে উত্তর আনে। ব্যর্থ হলে None।"""
    if not AI_API_KEY:
        return None
    hist = HISTORY[uid]
    hist.append({"role": "user", "content": text})
    system = DB["settings"].get("prompt") or DEFAULT_PROMPT
    try:
        if AI_PROVIDER == "anthropic":
            r = await _http.post(
                "https://api.anthropic.com/v1/messages",
                headers={
                    "x-api-key": AI_API_KEY,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                json={
                    "model": AI_MODEL,
                    "max_tokens": 600,
                    "system": system,
                    "messages": list(hist),
                },
            )
            r.raise_for_status()
            answer = "".join(b.get("text", "") for b in r.json().get("content", [])).strip()
        else:
            r = await _http.post(
                f"{AI_BASE_URL}/chat/completions",
                headers={"Authorization": f"Bearer {AI_API_KEY}"},
                json={
                    "model": AI_MODEL,
                    "max_tokens": 600,
                    "messages": [{"role": "system", "content": system}, *list(hist)],
                },
            )
            r.raise_for_status()
            answer = r.json()["choices"][0]["message"]["content"].strip()
    except Exception as e:  # noqa: BLE001
        log.error("AI error: %s", e)
        hist.pop()  # ব্যর্থ প্রশ্ন history থেকে বাদ
        return None
    if not answer:
        hist.pop()
        return None
    hist.append({"role": "assistant", "content": answer})
    return answer


# ----------------------------------------------------------------------------
# AUTO REPLY MATCH
# ----------------------------------------------------------------------------
def find_auto_reply(text: str) -> dict | None:
    t = text.lower().strip()
    # বড় কিওয়ার্ড আগে মেলানো হবে
    for r in sorted(DB["replies"], key=lambda x: len(x["q"]), reverse=True):
        q = r["q"].lower().strip()
        if q and (q == t or q in t):
            return r
    return None


# ----------------------------------------------------------------------------
# FORCE JOIN
# ----------------------------------------------------------------------------
async def is_joined(context: ContextTypes.DEFAULT_TYPE, user_id: int) -> bool:
    ch = DB["settings"].get("channel", "").strip()
    if not ch or is_admin(user_id):
        return True
    try:
        m = await context.bot.get_chat_member(ch, user_id)
        return m.status not in ("left", "kicked")
    except Exception as e:  # noqa: BLE001  (বট চ্যানেলে admin না হলে ব্লক করবো না)
        log.warning("channel check failed: %s", e)
        return True


def join_kb() -> InlineKeyboardMarkup:
    ch = DB["settings"]["channel"].strip()
    url = f"https://t.me/{ch.lstrip('@')}" if not ch.startswith("-100") else ""
    rows = []
    if url:
        rows.append([ibtn("📢 চ্যানেলে জয়েন করুন", "primary", url=url)])
    rows.append([ibtn("✅ জয়েন করেছি", "success", callback_data="check_join")])
    return InlineKeyboardMarkup(rows)


async def ask_to_join(update: Update) -> None:
    await update.effective_chat.send_message(
        "⚠️ বট ব্যবহার করতে আগে আমাদের চ্যানেলে জয়েন করুন।", reply_markup=join_kb()
    )


# ----------------------------------------------------------------------------
# /start & callbacks
# ----------------------------------------------------------------------------
def register_user(update: Update) -> None:
    u = update.effective_user
    rec = DB["users"].setdefault(str(u.id), {"name": "", "mode": "ai"})
    rec["name"] = u.full_name
    rec["username"] = u.username or ""


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    register_user(update)
    set_mode(update.effective_user.id, "ai")
    context.user_data.clear()
    if is_admin(update.effective_user.id):
        await update.effective_chat.send_message("👑 Admin মোড চালু।", reply_markup=admin_entry_kb())
    if not await is_joined(context, update.effective_user.id):
        await ask_to_join(update)
        return
    await update.effective_chat.send_message(WELCOME_TEXT, reply_markup=home_kb())


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    uid = q.from_user.id
    data = q.data
    await q.answer()

    if data == "check_join":
        if await is_joined(context, uid):
            await q.message.edit_text(WELCOME_TEXT, reply_markup=home_kb())
        else:
            await q.answer("এখনো জয়েন করেননি!", show_alert=True)
        return

    if not await is_joined(context, uid):
        await q.message.reply_text("⚠️ আগে চ্যানেলে জয়েন করুন।", reply_markup=join_kb())
        return

    if data == "mode_ai":
        set_mode(uid, "ai")
        await q.message.reply_text(
            "🤖 AI মোড চালু! এখন যা খুশি লিখুন, AI উত্তর দিবে।", reply_markup=home_kb()
        )
    elif data == "mode_real":
        set_mode(uid, "real")
        await q.message.reply_text(
            "👤 REAL CONTACT চালু! এখন আপনার মেসেজ সরাসরি Admin এর কাছে যাবে। "
            "Admin রিপ্লাই দিলে এখানেই পাবেন।",
            reply_markup=real_kb(),
        )


# ----------------------------------------------------------------------------
# ADMIN FLOWS
# ----------------------------------------------------------------------------
async def open_admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update.effective_user.id):
        return
    context.user_data.pop("step", None)
    await update.effective_chat.send_message(
        "👑 ADMIN PANEL\n\nনিচের বাটন থেকে সেটিংস পরিচালনা করুন।", reply_markup=admin_panel_kb()
    )


def admin_only(func):
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not is_admin(update.effective_user.id):
            return
        return await func(update, context)

    return wrapper


@admin_only
async def cmd_adminclose(update, context):
    context.user_data.clear()
    await update.effective_chat.send_message("Admin Panel বন্ধ করা হয়েছে।", reply_markup=admin_entry_kb())


@admin_only
async def cmd_setchannel(update, context):
    context.user_data["step"] = "set_channel"
    cur = DB["settings"]["channel"] or "বন্ধ"
    await update.effective_chat.send_message(
        f"📢 বর্তমান চ্যানেল: {cur}\n\nForce-join চ্যানেলের @username বা ID লিখুন।\n"
        "বন্ধ করতে OFF লিখুন। (বটকে ওই চ্যানেলে Admin বানাতে হবে)"
    )


@admin_only
async def cmd_setlink(update, context):
    context.user_data["step"] = "set_link"
    cur = DB["settings"]["link"] or "নেই"
    await update.effective_chat.send_message(
        f"🔔 বর্তমান ডিফল্ট লিংক: {cur}\n\nনতুন লিংক পাঠান (https://...)। মুছতে OFF লিখুন।"
    )


@admin_only
async def cmd_setfallback(update, context):
    context.user_data["step"] = "set_fallback"
    await update.effective_chat.send_message(
        f"🆘 বর্তমান Fallback:\n{DB['settings']['fallback']}\n\n"
        "AI বন্ধ থাকলে বা ব্যর্থ হলে যে মেসেজ যাবে সেটি লিখুন।"
    )


@admin_only
async def cmd_setprompt(update, context):
    context.user_data["step"] = "set_prompt"
    await update.effective_chat.send_message(
        f"🧠 বর্তমান AI Prompt:\n{DB['settings']['prompt']}\n\nনতুন prompt লিখুন। রিসেট করতে RESET লিখুন।"
    )


@admin_only
async def cmd_addreply(update, context):
    context.user_data["step"] = "add_q"
    context.user_data["new"] = {}
    await update.effective_chat.send_message(
        "❓ প্রশ্ন/কিওয়ার্ড লিখুন (ইউজার এই লেখা পাঠালে Auto Reply যাবে)।\nবাতিল করতে CANCEL লিখুন।"
    )


@admin_only
async def cmd_replies(update, context):
    if not DB["replies"]:
        await update.effective_chat.send_message("কোনো Auto Reply নেই। /addreply দিয়ে যোগ করুন।")
        return
    lines = []
    for i, r in enumerate(DB["replies"], 1):
        link = f"\n   🔗 {r['url']}" if r.get("url") else ""
        lines.append(f"{i}. প্রশ্ন: {r['q']}\n   উত্তর: {r['a']}{link}")
    text = "👑 সব Auto Reply:\n\n" + "\n\n".join(lines)
    for i in range(0, len(text), 3800):
        await update.effective_chat.send_message(text[i : i + 3800], disable_web_page_preview=True)


@admin_only
async def cmd_deletereply(update, context):
    if context.args and context.args[0].isdigit():
        await do_delete_reply(update, int(context.args[0]))
        return
    if not DB["replies"]:
        await update.effective_chat.send_message("মোছার মতো কোনো Auto Reply নেই।")
        return
    context.user_data["step"] = "del_reply"
    await cmd_replies(update, context)
    await update.effective_chat.send_message("🗑 যেটা মুছবেন তার নম্বর লিখুন (CANCEL = বাতিল)।")


async def do_delete_reply(update: Update, n: int) -> None:
    if 1 <= n <= len(DB["replies"]):
        r = DB["replies"].pop(n - 1)
        save_db()
        await update.effective_chat.send_message(f"🗑 মুছে ফেলা হয়েছে: {r['q']}\nমোট Reply: {len(DB['replies'])}")
    else:
        await update.effective_chat.send_message("❌ ভুল নম্বর।")


@admin_only
async def cmd_toggle(update, context):
    s = DB["settings"]
    s["ai_enabled"] = not s["ai_enabled"]
    save_db()
    await update.effective_chat.send_message(
        "🤖 AI উত্তর এখন: " + ("✅ চালু" if s["ai_enabled"] else "⛔ বন্ধ")
    )


@admin_only
async def cmd_stats(update, context):
    st, s = DB["stats"], DB["settings"]
    real_users = sum(1 for u in DB["users"].values() if u.get("mode") == "real")
    await update.effective_chat.send_message(
        "📊 STATS\n\n"
        f"👥 মোট ইউজার: {len(DB['users'])}\n"
        f"👤 Real Contact এ আছে: {real_users}\n"
        f"💬 মোট মেসেজ: {st['messages']}\n"
        f"🤖 AI উত্তর: {st['ai_replies']}\n"
        f"⚡ Auto Reply: {st['auto_replies']} (সেভ করা: {len(DB['replies'])})\n"
        f"📨 Real মেসেজ: {st['real_msgs']}\n\n"
        f"AI: {'চালু' if s['ai_enabled'] else 'বন্ধ'} | মডেল: {AI_MODEL}\n"
        f"চ্যানেল: {s['channel'] or 'বন্ধ'}\n"
        f"ডিফল্ট লিংক: {s['link'] or 'নেই'}",
        disable_web_page_preview=True,
    )


async def admin_step_handler(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str) -> bool:
    """Admin এর চলমান স্টেপ হ্যান্ডেল করে। হ্যান্ডেল করলে True।"""
    step = context.user_data.get("step")
    if not step:
        return False
    chat = update.effective_chat
    s = DB["settings"]

    if text.strip().upper() == "CANCEL":
        context.user_data.pop("step", None)
        context.user_data.pop("new", None)
        await chat.send_message("❌ বাতিল করা হয়েছে।")
        return True

    off = text.strip().upper() == "OFF"

    if step == "set_channel":
        s["channel"] = "" if off else text.strip()
        save_db()
        context.user_data.pop("step")
        await chat.send_message("✅ চ্যানেল " + ("বন্ধ করা হয়েছে।" if off else f"সেট হয়েছে: {s['channel']}"))
    elif step == "set_link":
        if not off and not text.strip().startswith(("http://", "https://")):
            await chat.send_message("❌ লিংক http:// বা https:// দিয়ে শুরু হতে হবে। আবার পাঠান।")
            return True
        s["link"] = "" if off else text.strip()
        save_db()
        context.user_data.pop("step")
        await chat.send_message("✅ ডিফল্ট লিংক " + ("মুছে ফেলা হয়েছে।" if off else "সেভ হয়েছে।"))
    elif step == "set_fallback":
        s["fallback"] = text.strip()
        save_db()
        context.user_data.pop("step")
        await chat.send_message("✅ Fallback মেসেজ সেভ হয়েছে।")
    elif step == "set_prompt":
        s["prompt"] = DEFAULT_PROMPT if text.strip().upper() == "RESET" else text.strip()
        save_db()
        HISTORY.clear()
        context.user_data.pop("step")
        await chat.send_message("✅ AI Prompt সেভ হয়েছে।")
    elif step == "del_reply":
        context.user_data.pop("step")
        if text.strip().isdigit():
            await do_delete_reply(update, int(text.strip()))
        else:
            await chat.send_message("❌ নম্বর দিতে হবে।")
    elif step == "add_q":
        context.user_data["new"] = {"q": text.strip()}
        context.user_data["step"] = "add_a"
        await chat.send_message("💬 এবার উত্তর লিখুন।")
    elif step == "add_a":
        context.user_data["new"]["a"] = text.strip()
        context.user_data["step"] = "add_url"
        await chat.send_message("🔗 উত্তরের সাথে URL বাটন দিতে চাইলে লিংক পাঠান। না চাইলে SKIP লিখুন।")
    elif step == "add_url":
        url = ""
        if text.strip().upper() != "SKIP":
            if not text.strip().startswith(("http://", "https://")):
                await chat.send_message("❌ সঠিক লিংক দিন (https://...) অথবা SKIP লিখুন।")
                return True
            url = text.strip()
        context.user_data["new"]["url"] = url
        context.user_data["step"] = "add_confirm"
        n = context.user_data["new"]
        await chat.send_message(
            "প্রিভিউ:\n\n"
            f"প্রশ্ন: {n['q']}\nউত্তর: {n['a']}\nলিংক: {url or 'নেই'}\n\n"
            "✅ সেভ করতে YES লিখুন, বাতিল করতে CANCEL লিখুন।",
            disable_web_page_preview=True,
        )
    elif step == "add_confirm":
        if text.strip().upper() in ("YES", "Y", "হ্যাঁ"):
            DB["replies"].append(context.user_data.pop("new"))
            save_db()
            context.user_data.pop("step")
            await chat.send_message(f"✅ Auto Reply সেভ হয়েছে। মোট Reply: {len(DB['replies'])}")
        else:
            await chat.send_message("সেভ করতে YES, বাতিল করতে CANCEL লিখুন।")
    else:
        context.user_data.pop("step", None)
        return False
    return True


# ----------------------------------------------------------------------------
# MAIN MESSAGE HANDLER
# ----------------------------------------------------------------------------
async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if not msg or not user or chat.type != "private":
        return
    text = (msg.text or msg.caption or "").strip()

    # ---- Admin: panel বাটন, চলমান স্টেপ, এবং user কে রিপ্লাই ----
    if is_admin(user.id):
        if msg.text and text == ADMIN_PANEL_BTN:
            await open_admin_panel(update, context)
            return
        if msg.text and await admin_step_handler(update, context, text):
            return
        if msg.reply_to_message:
            target = DB["relay"].get(str(msg.reply_to_message.message_id))
            if target:
                try:
                    await context.bot.copy_message(target, chat.id, msg.message_id, reply_markup=real_kb())
                    await msg.reply_text("✅ পাঠানো হয়েছে।")
                except Exception as e:  # noqa: BLE001
                    await msg.reply_text(f"❌ পাঠানো যায়নি: {e}")
                return

    register_user(update)
    DB["stats"]["messages"] += 1

    if not await is_joined(context, user.id):
        await ask_to_join(update)
        return

    # ---- REAL CONTACT মোড ----
    if get_mode(user.id) == "real":
        if not ADMIN_ID:
            await msg.reply_text("Admin সেট করা নেই।")
            return
        try:
            header = await context.bot.send_message(
                ADMIN_ID,
                f"📩 {user.full_name} (@{user.username or '-'}) | ID: {user.id}\n"
                "↪️ এই মেসেজে Reply করলে ইউজার পাবে।",
            )
            copied = await context.bot.copy_message(ADMIN_ID, chat.id, msg.message_id)
            DB["relay"][str(header.message_id)] = user.id
            DB["relay"][str(copied.message_id)] = user.id
            # relay টেবিল বেশি বড় হয়ে গেলে পুরনো মুছে ফেলা
            if len(DB["relay"]) > 5000:
                for k in list(DB["relay"])[:1000]:
                    DB["relay"].pop(k, None)
            DB["stats"]["real_msgs"] += 1
            save_db()
            await msg.reply_text("✅ আপনার মেসেজ Admin এর কাছে পাঠানো হয়েছে।", reply_markup=real_kb())
        except Exception as e:  # noqa: BLE001
            log.error("relay error: %s", e)
            await msg.reply_text("❌ এখন পাঠানো যাচ্ছে না, পরে চেষ্টা করুন।")
        return

    # ---- AI মোড ----
    if not text:
        await msg.reply_text("শুধু টেক্সট মেসেজ লিখে পাঠান।", reply_markup=home_kb())
        return

    default_link = DB["settings"].get("link", "")

    # ১) Admin এর সেট করা Auto Reply
    rep = find_auto_reply(text)
    if rep:
        DB["stats"]["auto_replies"] += 1
        save_db()
        await msg.reply_text(rep["a"], reply_markup=link_kb(rep.get("url") or default_link))
        return

    # ২) AI উত্তর
    if DB["settings"]["ai_enabled"] and AI_API_KEY:
        await chat.send_action(ChatAction.TYPING)
        answer = await ask_ai(user.id, text)
        if answer:
            DB["stats"]["ai_replies"] += 1
            save_db()
            for i in range(0, len(answer), 4000):
                last = i + 4000 >= len(answer)
                await msg.reply_text(answer[i : i + 4000], reply_markup=link_kb(default_link) if last else None)
            return

    # ৩) Fallback
    save_db()
    await msg.reply_text(DB["settings"]["fallback"], reply_markup=link_kb(default_link))


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.error("Unhandled error", exc_info=context.error)


# ----------------------------------------------------------------------------
# RUN
# ----------------------------------------------------------------------------
def main() -> None:
    if not BOT_TOKEN or BOT_TOKEN.startswith("এখানে"):
        raise SystemExit("main.py এর উপরে BOT_TOKEN বসাও।")
    if not ADMIN_ID:
        log.warning("ADMIN_ID সেট করা নেই — Admin Panel ও REAL CONTACT কাজ করবে না।")
    if not AI_API_KEY:
        log.warning("AI_API_KEY সেট করা নেই — AI উত্তর বন্ধ থাকবে, শুধু Auto Reply/Fallback চলবে।")

    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("admin", open_admin_panel))
    app.add_handler(CommandHandler("adminclose", cmd_adminclose))
    app.add_handler(CommandHandler("setchannel", cmd_setchannel))
    app.add_handler(CommandHandler("setlink", cmd_setlink))
    app.add_handler(CommandHandler("setfallback", cmd_setfallback))
    app.add_handler(CommandHandler("setprompt", cmd_setprompt))
    app.add_handler(CommandHandler("addreply", cmd_addreply))
    app.add_handler(CommandHandler("replies", cmd_replies))
    app.add_handler(CommandHandler("deletereply", cmd_deletereply))
    app.add_handler(CommandHandler("toggle", cmd_toggle))
    app.add_handler(CommandHandler("stats", cmd_stats))
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & ~filters.COMMAND, on_message))
    app.add_error_handler(on_error)

    log.info("Bot চালু হচ্ছে…")
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)


if __name__ == "__main__":
    main()

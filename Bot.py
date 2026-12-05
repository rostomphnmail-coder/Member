"""
Telegram Referral & Earning Bot
Python 3.10+ | aiogram 3 | SQLite
"""

import asyncio
import logging
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from aiogram import Bot, Dispatcher, F
from aiogram.enums import ChatMemberStatus, ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton,
    ReplyKeyboardMarkup, KeyboardButton, ChatMemberUpdated
)
from aiogram.client.default import DefaultBotProperties

BOT_TOKEN = "9176124212:AAFR4Hiv42akSw4YSF1ilab8CdtXRDRRfy4"
ADMIN_IDS = {1594704074, 5635425261, 8467555566}

DB_PATH = os.getenv("DB_PATH", "bot.db")
LOCKED_OFFICIAL_CHANNEL_URL = "https://t.me/+ZS2tJdtjyMEyMTI1"
DEFAULT_OFFICIAL_CHANNEL = os.getenv("OFFICIAL_CHANNEL", "").strip()
DEFAULT_OFFICIAL_CHANNEL_URL = LOCKED_OFFICIAL_CHANNEL_URL
DEFAULT_RATE = Decimal(os.getenv("MEMBER_RATE", "1.00"))
DEFAULT_REFS_PER_COUNT = 3
MIN_WITHDRAW = Decimal(os.getenv("MIN_WITHDRAW", "100"))
PENDING_HOURS = int(os.getenv("PENDING_HOURS", "24"))
CURRENCY = os.getenv("CURRENCY", "BDT").upper()
CHECK_INTERVAL = 60

if not BOT_TOKEN:
    raise SystemExit("Set BOT_TOKEN before running the bot.")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("referral-bot")

db = sqlite3.connect(DB_PATH, check_same_thread=False)
db.row_factory = sqlite3.Row
db.execute("PRAGMA foreign_keys = ON")

bot: Bot
pending_inputs: dict[int, dict] = {}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def money(value) -> Decimal:
    try:
        return Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return Decimal("0.00")


def fmt(value: Decimal) -> str:
    if CURRENCY == "BDT":
        return f"৳{value:.2f}"
    return f"{value:.2f} {CURRENCY}"


def init_db():
    db.executescript("""
    CREATE TABLE IF NOT EXISTS users(
      user_id INTEGER PRIMARY KEY, username TEXT, first_name TEXT,
      balance TEXT NOT NULL DEFAULT '0.00', total_earned TEXT NOT NULL DEFAULT '0.00',
      total_withdrawn TEXT NOT NULL DEFAULT '0.00', created_at TEXT NOT NULL,
      blocked INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS groups(
      chat_id INTEGER PRIMARY KEY, title TEXT NOT NULL, invite_url TEXT,
      max_members INTEGER NOT NULL DEFAULT 0,
      active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS links(
      id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id INTEGER NOT NULL,
      chat_id INTEGER NOT NULL, invite_url TEXT NOT NULL, name TEXT NOT NULL,
      created_at TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
      FOREIGN KEY(owner_id) REFERENCES users(user_id)
    );
    CREATE TABLE IF NOT EXISTS referrals(
      id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id INTEGER NOT NULL,
      member_id INTEGER NOT NULL UNIQUE, link_id INTEGER NOT NULL,
      chat_id INTEGER NOT NULL, joined_at TEXT NOT NULL,
      status TEXT NOT NULL DEFAULT 'pending', credit TEXT NOT NULL DEFAULT '0.00',
      credited_at TEXT,
      FOREIGN KEY(owner_id) REFERENCES users(user_id),
      FOREIGN KEY(link_id) REFERENCES links(id)
    );
    CREATE TABLE IF NOT EXISTS withdrawals(
      id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
      amount TEXT NOT NULL, pay_id TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
      created_at TEXT NOT NULL, reviewed_at TEXT, admin_id INTEGER,
      payment_reference TEXT, FOREIGN KEY(user_id) REFERENCES users(user_id)
    );
    CREATE TABLE IF NOT EXISTS transactions(
      id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
      amount TEXT NOT NULL, kind TEXT NOT NULL, note TEXT, created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
    """)
    cols = [r["name"] for r in db.execute("PRAGMA table_info(groups)").fetchall()]
    if "max_members" not in cols:
        db.execute("ALTER TABLE groups ADD COLUMN max_members INTEGER NOT NULL DEFAULT 0")
    db.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('member_rate',?)", (str(DEFAULT_RATE),))
    db.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('refs_per_count',?)", (str(DEFAULT_REFS_PER_COUNT),))
    db.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('channel_bonus','0.00')")
    db.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('min_withdraw',?)", (str(MIN_WITHDRAW),))
    db.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('official_channel',?)", (DEFAULT_OFFICIAL_CHANNEL,))
    db.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('official_channel_url',?)", (LOCKED_OFFICIAL_CHANNEL_URL,))
    db.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('link_rr_index','0')")
    set_setting("official_channel_url", LOCKED_OFFICIAL_CHANNEL_URL)
    db.commit()


def setting(key: str, default: str) -> str:
    if key == "official_channel_url":
        return LOCKED_OFFICIAL_CHANNEL_URL
    row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(key: str, value: str):
    if key == "official_channel_url":
        value = LOCKED_OFFICIAL_CHANNEL_URL
    db.execute(
        "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value)
    )
    db.commit()


def resolve_user_id(identifier: str) -> int | None:
    token = identifier.strip()
    if not token:
        return None
    if token.lstrip("-").isdigit():
        row = db.execute("SELECT user_id FROM users WHERE user_id=?", (int(token),)).fetchone()
        return int(row["user_id"]) if row else None
    uname = token.lstrip("@").strip().lower()
    if not uname:
        return None
    row = db.execute("SELECT user_id FROM users WHERE LOWER(TRIM(username))=?", (uname,)).fetchone()
    return int(row["user_id"]) if row else None


def get_refs_per_count() -> int:
    try:
        v = int(setting("refs_per_count", str(DEFAULT_REFS_PER_COUNT)))
        return max(1, v)
    except ValueError:
        return DEFAULT_REFS_PER_COUNT


def get_official_channel() -> str:
    return setting("official_channel", DEFAULT_OFFICIAL_CHANNEL).strip()


def get_official_channel_url() -> str:
    return LOCKED_OFFICIAL_CHANNEL_URL


def ensure_user(user):
    db.execute(
        """INSERT INTO users(user_id,username,first_name,created_at)
           VALUES(?,?,?,?)
           ON CONFLICT(user_id) DO UPDATE SET username=excluded.username, first_name=excluded.first_name""",
        (user.id, user.username or "", user.first_name or "", now_iso())
    )
    db.commit()


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


def user_balance(user_id: int) -> Decimal:
    row = db.execute("SELECT balance FROM users WHERE user_id=?", (user_id,)).fetchone()
    return money(row["balance"]) if row else Decimal("0.00")


def user_total_earned(user_id: int) -> Decimal:
    row = db.execute("SELECT total_earned FROM users WHERE user_id=?", (user_id,)).fetchone()
    return money(row["total_earned"]) if row else Decimal("0.00")


def user_pending_withdraw(user_id: int) -> Decimal:
    rows = db.execute(
        "SELECT amount FROM withdrawals WHERE user_id=? AND status='pending'", (user_id,)
    ).fetchall()
    return sum((money(r["amount"]) for r in rows), Decimal("0.00"))


def user_total_withdrawn(user_id: int) -> Decimal:
    row = db.execute("SELECT total_withdrawn FROM users WHERE user_id=?", (user_id,)).fetchone()
    return money(row["total_withdrawn"]) if row else Decimal("0.00")


def adjust_balance(user_id: int, amount: Decimal, kind: str, note: str):
    row = db.execute("SELECT balance,total_earned FROM users WHERE user_id=?", (user_id,)).fetchone()
    if not row:
        raise ValueError("User not found")
    new_balance = money(row["balance"]) + amount
    if new_balance < 0:
        raise ValueError("Insufficient balance")
    earned = money(row["total_earned"])
    if amount > 0 and kind in ("referral", "channel_bonus", "admin_add"):
        earned += amount
    db.execute(
        "UPDATE users SET balance=?,total_earned=? WHERE user_id=?",
        (str(new_balance), str(earned), user_id)
    )
    db.execute(
        "INSERT INTO transactions(user_id,amount,kind,note,created_at) VALUES(?,?,?,?,?)",
        (user_id, str(amount), kind, note, now_iso())
    )
    db.commit()


def chat_member_count(chat_id: int) -> int:
    row = db.execute("SELECT COUNT(*) n FROM referrals WHERE chat_id=? AND status!='invalid'", (chat_id,)).fetchone()
    return int(row["n"]) if row else 0


def available_chats():
    rows = db.execute("SELECT * FROM groups WHERE active=1 ORDER BY created_at ASC, chat_id ASC").fetchall()
    eligible = []
    for r in rows:
        limit = int(r["max_members"] or 0)
        if limit > 0 and chat_member_count(r["chat_id"]) >= limit:
            continue
        eligible.append(r)
    return eligible


def pick_next_chat(eligible: list):
    try:
        idx = int(setting("link_rr_index", "0"))
    except ValueError:
        idx = 0
    chosen = eligible[idx % len(eligible)]
    set_setting("link_rr_index", str((idx + 1) % len(eligible)))
    return chosen


def owner_valid_refs(owner_id: int) -> int:
    """Valid referrals (pending + credited), excluding 24H leaves/invalid."""
    row = db.execute(
        "SELECT COUNT(*) n FROM referrals WHERE owner_id=? AND status!='invalid'", (owner_id,)
    ).fetchone()
    return int(row["n"]) if row else 0


def owner_credited_refs(owner_id: int) -> int:
    row = db.execute(
        "SELECT COUNT(*) n FROM referrals WHERE owner_id=? AND status='credited'", (owner_id,)
    ).fetchone()
    return int(row["n"]) if row else 0


def owner_counted_units(owner_id: int) -> int:
    """Completed 24H-credited count units (every N refs = 1 count)."""
    unit = get_refs_per_count()
    return owner_credited_refs(owner_id) // unit


def owner_pending_24h_units(owner_id: int) -> int:
    """Count units currently in 24H pending (only completed groups of N refs)."""
    unit = get_refs_per_count()
    total_valid_units = owner_valid_refs(owner_id) // unit
    credited_units = owner_credited_refs(owner_id) // unit
    return max(0, total_valid_units - credited_units)


async def is_official_member(user_id: int) -> bool:
    ch = get_official_channel()
    if not ch:
        return True
    try:
        member = await bot.get_chat_member(ch, user_id)
        return member.status in (
            ChatMemberStatus.MEMBER,
            ChatMemberStatus.ADMINISTRATOR,
            ChatMemberStatus.CREATOR,
            ChatMemberStatus.RESTRICTED,
        )
    except Exception:
        log.exception("Failed to check official channel membership for %s", user_id)
        return False


def build_official_channel_keyboard():
    url = get_official_channel_url()
    rows = []
    if url:
        rows.append([InlineKeyboardButton(text="📢 Join Official Channel", url=url)])
    rows.append([InlineKeyboardButton(text="✅ Joined — Verify", callback_data="channel:verify")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def send_force_join(message_or_call):
    text = (
        "⚠️ <b>বট ব্যবহার করতে হলে আগে আমাদের Official Channel-এ Join করতে হবে!</b>\n\n"
        f"Channel: {get_official_channel_url()}\n"
        "নিচের বাটনে ক্লিক করে চ্যানেলে Join করুন, তারপর <b>✅ Joined — Verify</b> চাপুন।"
    )
    kb = build_official_channel_keyboard()
    if isinstance(message_or_call, CallbackQuery):
        if message_or_call.message:
            await message_or_call.message.answer(text, reply_markup=kb, parse_mode=ParseMode.HTML)
    else:
        await message_or_call.answer(text, reply_markup=kb, parse_mode=ParseMode.HTML)


def user_keyboard():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="➕ Create Link"), KeyboardButton(text="🔗 My Link List")],
            [KeyboardButton(text="🗑️ Delete Link"), KeyboardButton(text="💸 Withdraw")],
            [KeyboardButton(text="⏳ Withdraw Pending"), KeyboardButton(text="📜 Withdraw History")],
            [KeyboardButton(text="👤 My Account"), KeyboardButton(text="🔄 Refresh")],
            [KeyboardButton(text="📢 Official Channel")]
        ],
        resize_keyboard=True
    )


def create_link_back_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="⬅️ BACK", callback_data="link:cancel")]
    ])


def created_link_keyboard(link_id: int, invite_url: str):
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🟢 OPEN LINK", url=invite_url)],
        [InlineKeyboardButton(text="📋 COPY LINK", callback_data=f"link:copy:{link_id}")],
        [InlineKeyboardButton(text="⬅️ BACK", callback_data="link:back")]
    ])


def admin_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="➕ Add Group", callback_data="adm:addgroup"),
            InlineKeyboardButton(text="➕ Add Channel", callback_data="adm:addchannel")
        ],
        [
            InlineKeyboardButton(text="📋 Groups/Channels", callback_data="adm:groups"),
            InlineKeyboardButton(text="🔒 Official Channel (Locked)", callback_data="adm:setofficial")
        ],
        [
            InlineKeyboardButton(text="🔢 Refs Per Count", callback_data="adm:refcount"),
            InlineKeyboardButton(text="💵 Set Rate", callback_data="adm:rate")
        ],
        [
            InlineKeyboardButton(text="📉 Min Withdraw", callback_data="adm:minwithdraw"),
            InlineKeyboardButton(text="💰 Balance", callback_data="adm:balance")
        ],
        [
            InlineKeyboardButton(text="👥 Users", callback_data="adm:users"),
            InlineKeyboardButton(text="💸 Withdrawals", callback_data="adm:withdrawals")
        ],
        [
            InlineKeyboardButton(text="📊 Statistics", callback_data="adm:stats"),
            InlineKeyboardButton(text="📢 Broadcast", callback_data="adm:broadcast")
        ]
    ])


def broadcast_mode_keyboard():
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🌐 Broadcast All", callback_data="adm:bcast_all"),
            InlineKeyboardButton(text="🎯 Broadcast to User", callback_data="adm:bcast_user")
        ]
    ])


async def send_dashboard(message: Message):
    uid = message.from_user.id
    rate = money(setting("member_rate", str(DEFAULT_RATE)))
    counted = owner_counted_units(uid)
    pending_units = owner_pending_24h_units(uid)
    estimated_payable = money(pending_units) * rate
    pending_earning = user_total_earned(uid)
    text = (
        "👤 <b>My Dashboard</b>\n\n"
        f"✅ Counted Members: <b>{counted}</b>\n"
        f"⏳ Pending 24H: <b>{pending_units}</b>\n"
        f"🛡️ Estimated Payable: <b>{fmt(estimated_payable)}</b>\n"
        f"💰 Pending Earning: <b>{fmt(pending_earning)}</b>\n"
        "━━━━━━━━━━━━━━\n"
        f"💵 Member Rate: <b>{fmt(rate)}</b>\n"
        f"💳 Available Balance: <b>{fmt(user_balance(uid))}</b>"
    )
    await message.answer(text, reply_markup=user_keyboard(), parse_mode=ParseMode.HTML)


async def withdraw_pending_view(message: Message):
    uid = message.from_user.id
    rows = db.execute(
        "SELECT id, amount, pay_id, created_at FROM withdrawals WHERE user_id=? AND status='pending' ORDER BY id DESC",
        (uid,)
    ).fetchall()
    total_pending = sum((money(r["amount"]) for r in rows), Decimal("0.00"))
    if not rows:
        await message.answer(
            f"⏳ <b>WITHDRAW PENDING</b>\n\nবর্তমানে আপনার কোনো Withdraw Pending নেই।\nPending Amount: <b>{fmt(Decimal('0.00'))}</b>",
            parse_mode=ParseMode.HTML
        )
        return
    lines = [
        "⏳ <b>WITHDRAW PENDING</b>\n",
        f"মোট Pending Amount: <b>{fmt(total_pending)}</b>\n"
    ]
    for r in rows:
        lines.append(
            f"• Request #{r['id']} — <b>{fmt(money(r['amount']))}</b> | Pay ID: <code>{r['pay_id']}</code> | {r['created_at'][:10]}"
        )
    await message.answer("\n".join(lines), parse_mode=ParseMode.HTML)


async def withdraw_history_view(message: Message):
    uid = message.from_user.id
    total_paid = user_total_withdrawn(uid)
    rows = db.execute(
        "SELECT id, amount, pay_id, status, created_at FROM withdrawals WHERE user_id=? ORDER BY id DESC LIMIT 20",
        (uid,)
    ).fetchall()
    if not rows:
        await message.answer(
            f"📜 <b>WITHDRAW HISTORY</b>\n\nমোট উইথড্র হয়েছে: <b>{fmt(total_paid)}</b>\nএখনো কোনো উইথড্র হিস্ট্রি নেই।",
            parse_mode=ParseMode.HTML
        )
        return
    status_map = {
        "pending": "⏳ Pending",
        "paid": "✅ Paid",
        "rejected": "❌ Rejected"
    }
    lines = [
        "📜 <b>WITHDRAW HISTORY</b>\n",
        f"মোট উইথড্র হয়েছে (Paid): <b>{fmt(total_paid)}</b>\n"
    ]
    for r in rows:
        st = status_map.get(r["status"], r["status"])
        lines.append(
            f"• #{r['id']} — <b>{fmt(money(r['amount']))}</b> | {st} | Pay ID: <code>{r['pay_id']}</code> | {r['created_at'][:10]}"
        )
    await message.answer("\n".join(lines), parse_mode=ParseMode.HTML)


async def create_link_prompt(message: Message):
    uid = message.from_user.id
    all_active = db.execute("SELECT * FROM groups WHERE active=1 ORDER BY chat_id").fetchall()
    if not all_active:
        await message.answer("এখনো কোনো Active Group/Channel যুক্ত করা হয়নি। Admin-কে Group/Channel যোগ করতে বলুন।")
        return

    eligible = available_chats()
    if not eligible:
        await message.answer("সব Active Channel/Group-এর Member Limit পূর্ণ হয়ে গেছে। নতুন লিংক তৈরি করা যাচ্ছে না।")
        return

    pending_inputs[uid] = {"step": "create_link_name"}
    await message.answer(
        "🔗 <b>Send a name for your link (1–32 characters).</b>",
        reply_markup=create_link_back_keyboard(),
        parse_mode=ParseMode.HTML
    )


async def finalize_create_link(message: Message, custom_name: str):
    uid = message.from_user.id
    eligible = available_chats()
    if not eligible:
        await message.answer("সব Active Channel/Group-এর Member Limit পূর্ণ হয়ে গেছে। নতুন লিংক তৈরি করা যাচ্ছে না।")
        return

    target = pick_next_chat(eligible)
    ts = int(datetime.now(timezone.utc).timestamp())
    try:
        invite = await bot.create_chat_invite_link(
            chat_id=target["chat_id"],
            name=f"ref-{uid}-{ts}",
            creates_join_request=True
        )
    except Exception as e:
        log.exception("Join request link creation failed for chat %s", target["chat_id"])
        await message.answer(f"Join Request লিংক তৈরি করা যায়নি। বটকে Admin ও Invite Link permission দিন।\nকারণ: {e}")
        return

    clean_name = custom_name.strip()[:32]
    cur = db.execute(
        "INSERT INTO links(owner_id,chat_id,invite_url,name,created_at) VALUES(?,?,?,?,?)",
        (uid, target["chat_id"], invite.invite_link, clean_name, now_iso())
    )
    db.commit()
    link_id = cur.lastrowid

    await message.answer(
        f"✅ <b>Join Request Link Created</b>\n"
        f"<b>Name:</b> {clean_name}\n"
        f"<b>Type:</b> Join Request Link\n\n"
        f"{invite.invite_link}",
        reply_markup=created_link_keyboard(link_id, invite.invite_link),
        parse_mode=ParseMode.HTML
    )


async def link_action_callback(call: CallbackQuery):
    data = call.data
    if data in ("link:cancel", "link:back"):
        pending_inputs.pop(call.from_user.id, None)
        await call.answer("Back")
        if call.message:
            await send_dashboard(call.message)
        return

    if data.startswith("link:copy:"):
        link_id = int(data.split(":")[2])
        row = db.execute(
            "SELECT invite_url FROM links WHERE id=? AND owner_id=?",
            (link_id, call.from_user.id)
        ).fetchone()
        if not row:
            await call.answer("Link not found", show_alert=True)
            return
        await call.answer("📋 Link নিচে দেওয়া হলো, ট্যাপ করে কপি করুন!", show_alert=False)
        if call.message:
            await call.message.answer(f"📋 <code>{row['invite_url']}</code>", parse_mode=ParseMode.HTML)


async def show_links(message: Message):
    rows = db.execute(
        "SELECT * FROM links WHERE owner_id=? ORDER BY id DESC", (message.from_user.id,)
    ).fetchall()
    if not rows:
        await message.answer("তোমার কোনো Link তৈরি করা হয়নি।")
        return
    unit = get_refs_per_count()
    lines = ["🔗 <b>MY LINK LIST (JOIN REQUEST)</b>\n"]
    for r in rows:
        credited_link = db.execute(
            "SELECT COUNT(*) n FROM referrals WHERE link_id=? AND status='credited'", (r["id"],)
        ).fetchone()["n"]
        counted = credited_link // unit
        status = "Active" if r["active"] else "Deleted"
        lines.append(
            f"<b>{r['id']}.</b> {r['name']} | Count: {counted} | {status}\n<code>{r['invite_url']}</code>"
        )
    await message.answer("\n\n".join(lines), parse_mode=ParseMode.HTML)


async def delete_link_prompt(message: Message):
    rows = db.execute(
        "SELECT id,name,active FROM links WHERE owner_id=? AND active=1 ORDER BY id",
        (message.from_user.id,)
    ).fetchall()
    if not rows:
        await message.answer("Delete করার মতো Active Link নেই।")
        return
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=f"{r['id']}. {r['name']}", callback_data=f"del:{r['id']}")]
        for r in rows
    ])
    await message.answer("যে Link Delete করতে চাও, সেটি নির্বাচন করো:", reply_markup=kb)


async def account(message: Message):
    uid = message.from_user.id
    u = db.execute("SELECT * FROM users WHERE user_id=?", (uid,)).fetchone()
    counted = owner_counted_units(uid)
    pending_units = owner_pending_24h_units(uid)
    links = db.execute("SELECT COUNT(*) n FROM links WHERE owner_id=?", (uid,)).fetchone()["n"]
    pending_wd = user_pending_withdraw(uid)
    text = (
        "👤 <b>MY ACCOUNT</b>\n\n"
        f"User ID: <code>{uid}</code>\nUsername: @{u['username'] or 'N/A'}\n\n"
        f"✅ Counted Members: {counted}\n⏳ Pending 24H: {pending_units}\n"
        f"💰 Total Earned: {fmt(money(u['total_earned']))}\n"
        f"🏦 Available Balance: {fmt(user_balance(uid))}\n"
        f"⏳ Withdraw Pending: {fmt(pending_wd)}\n"
        f"💸 Total Withdrawn: {fmt(money(u['total_withdrawn']))}\n"
        f"🔗 Total Created Links: {links}\n"
        f"📅 Joined: {u['created_at'][:10]}"
    )
    await message.answer(text, parse_mode=ParseMode.HTML)


async def withdraw_start(message: Message):
    amount_min = money(setting("min_withdraw", str(MIN_WITHDRAW)))
    await message.answer(
        f"💸 <b>BINANCE PAY WITHDRAW</b>\nAvailable: {fmt(user_balance(message.from_user.id))}\n"
        f"Minimum: {fmt(amount_min)}\n\nপ্রথমে কত {CURRENCY} Withdraw করতে চাও লিখো:",
        parse_mode=ParseMode.HTML
    )
    pending_inputs[message.from_user.id] = {"step": "withdraw_amount"}


def parse_chat_add_input(raw: str):
    parts = raw.strip().split()
    if len(parts) < 2:
        raise ValueError("Missing chat_id or name")
    chat_id = int(parts[0])
    max_members = 0
    if len(parts) >= 3 and parts[-1].isdigit():
        max_members = int(parts[-1])
        title = " ".join(parts[1:-1]).strip()
    else:
        title = " ".join(parts[1:]).strip()
    if not title or max_members < 0:
        raise ValueError("Invalid title or limit")
    return chat_id, title, max_members


async def handle_text_input(message: Message) -> bool:
    uid = message.from_user.id
    state = pending_inputs.get(uid)
    if not state:
        return False
    text = (message.text or "").strip()
    if text.startswith("/"):
        pending_inputs.pop(uid, None)
        return False
    step = state["step"]

    if step == "create_link_name":
        menu_buttons = {
            "➕ Create Link", "🔗 My Link List", "🗑️ Delete Link",
            "💸 Withdraw", "⏳ Withdraw Pending", "📜 Withdraw History",
            "👤 My Account", "🔄 Refresh", "📢 Official Channel"
        }
        if text in menu_buttons:
            pending_inputs.pop(uid, None)
            return False
        if len(text) < 1 or len(text) > 32:
            await message.answer("⚠️ নাম অবশ্যই 1 থেকে 32 characters-এর মধ্যে হতে হবে। আবার লিখুন:")
            return True
        pending_inputs.pop(uid, None)
        await finalize_create_link(message, text)
        return True

    if step == "withdraw_amount":
        amount = money(text)
        min_amt = money(setting("min_withdraw", str(MIN_WITHDRAW)))
        if amount <= 0 or amount > user_balance(uid) or amount < min_amt:
            await message.answer("Amount সঠিক নয়, Minimum ও Available Balance পরীক্ষা করে আবার লিখুন।")
            return True
        state.update(step="withdraw_payid", amount=str(amount))
        await message.answer("তোমার Binance Pay ID/Account লিখো:")
        return True

    if step == "withdraw_payid":
        if len(text) < 3 or len(text) > 100:
            await message.answer("Binance Pay ID সঠিকভাবে লিখুন।")
            return True
        amount = money(state["amount"])
        if user_balance(uid) < amount:
            pending_inputs.pop(uid, None)
            await message.answer("পর্যাপ্ত Balance নেই।")
            return True
        adjust_balance(uid, -amount, "withdraw_reserve", "Withdrawal request reserve")
        cur = db.execute(
            "INSERT INTO withdrawals(user_id,amount,pay_id,created_at) VALUES(?,?,?,?)",
            (uid, str(amount), text, now_iso())
        )
        db.commit()
        wid = cur.lastrowid
        pending_inputs.pop(uid, None)
        await message.answer(f"✅ Withdraw Request #{wid} জমা হয়েছে। Admin Payment যাচাই করবে।")
        for aid in ADMIN_IDS:
            try:
                kb = InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(text="✅ Mark Paid", callback_data=f"wd:paid:{wid}"),
                    InlineKeyboardButton(text="❌ Reject", callback_data=f"wd:reject:{wid}")
                ]])
                await bot.send_message(
                    aid,
                    f"💸 Withdraw #{wid}\nUser: {uid}\nAmount: {fmt(amount)}\nBinance Pay ID: {text}",
                    reply_markup=kb
                )
            except Exception:
                log.exception("Could not notify admin")
        return True

    if step in ("admin_addgroup", "admin_addchannel") and is_admin(uid):
        kind_label = "Group" if step == "admin_addgroup" else "Channel"
        try:
            chat_id, title, max_members = parse_chat_add_input(text)
            me = await bot.get_me()
            bot_member = await bot.get_chat_member(chat_id, me.id)
            if bot_member.status not in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR):
                await message.answer(
                    f"⚠️ বট এখনো এই {kind_label}-এ <b>Admin</b> নয়!\n"
                    f"আগে বটকে {kind_label}-এ Admin (Invite Link permission সহ) দিন, তারপর আবার চেষ্টা করুন।",
                    parse_mode=ParseMode.HTML
                )
                pending_inputs.pop(uid, None)
                return True
            db.execute(
                """INSERT INTO groups(chat_id,title,max_members,created_at) VALUES(?,?,?,?)
                   ON CONFLICT(chat_id) DO UPDATE SET title=excluded.title, max_members=excluded.max_members, active=1""",
                (chat_id, title, max_members, now_iso())
            )
            db.commit()
            limit_txt = str(max_members) if max_members > 0 else "Unlimited"
            await message.answer(
                f"✅ {kind_label} যুক্ত হয়েছে: <b>{title}</b>\n"
                f"ID: <code>{chat_id}</code> | Limit: <b>{limit_txt}</b>",
                parse_mode=ParseMode.HTML
            )
        except Exception as e:
            await message.answer(
                f"ফরম্যাট: -1001234567890 {kind_label} Name 5000\n"
                f"(Limit না দিলে 0 ধরা হবে)\nকারণ: {e}"
            )
        pending_inputs.pop(uid, None)
        return True

    if step == "admin_refcount" and is_admin(uid):
        try:
            val = int(text)
            if val < 1:
                await message.answer("সংখ্যাটি অন্তত 1 হতে হবে।")
            else:
                set_setting("refs_per_count", str(val))
                await message.answer(f"✅ এখন প্রতি <b>{val}</b> জন রেফারেলে <b>1</b> Count হবে।", parse_mode=ParseMode.HTML)
        except ValueError:
            await message.answer("সঠিক পূর্ণসংখ্যা লিখুন (যেমন: 3)।")
        pending_inputs.pop(uid, None)
        return True

    if step == "admin_minwithdraw" and is_admin(uid):
        val = money(text)
        if val <= 0:
            await message.answer("Minimum Withdraw অ্যামাউন্ট শূন্যের বেশি হতে হবে।")
        else:
            set_setting("min_withdraw", str(val))
            await message.answer(f"✅ Minimum Withdraw এখন <b>{fmt(val)}</b>", parse_mode=ParseMode.HTML)
        pending_inputs.pop(uid, None)
        return True

    if step == "admin_rate" and is_admin(uid):
        val = money(text)
        if val < 0:
            await message.answer("Rate শূন্য বা তার বেশি হতে হবে।")
        else:
            set_setting("member_rate", str(val))
            await message.answer(f"✅ Member Rate এখন {fmt(val)}")
        pending_inputs.pop(uid, None)
        return True

    if step == "admin_balance" and is_admin(uid):
        parts = text.split(maxsplit=2)
        if len(parts) < 2:
            await message.answer(
                "ফরম্যাট: <code>@username AMOUNT NOTE</code> অথবা <code>USER_ID AMOUNT NOTE</code>\n"
                "উদাহরণ: <code>@Rostom_1234 5000 bonus</code>",
                parse_mode=ParseMode.HTML
            )
            return True
        target_id = resolve_user_id(parts[0])
        if not target_id:
            await message.answer(
                f"❌ <code>{parts[0]}</code> ইউজারটি ডাটাবেজে পাওয়া যায়নি। ইউজারকে বটে একবার <code>/start</code> দিতে বলুন অথবা <code>USER_ID</code> ব্যবহার করুন।",
                parse_mode=ParseMode.HTML
            )
            pending_inputs.pop(uid, None)
            return True
        try:
            amount = money(parts[1])
            note = parts[2] if len(parts) > 2 else "Admin adjustment"
            adjust_balance(target_id, amount, "admin_add" if amount >= 0 else "admin_deduct", note)
            await message.answer(
                f"✅ Balance updated!\nUser ID: <code>{target_id}</code>\nNew Balance: <b>{fmt(user_balance(target_id))}</b>",
                parse_mode=ParseMode.HTML
            )
        except Exception as e:
            await message.answer(f"❌ Balance update হয়নি। কারণ: {e}")
        pending_inputs.pop(uid, None)
        return True

    if step == "admin_broadcast_all" and is_admin(uid):
        users = db.execute("SELECT user_id FROM users WHERE blocked=0").fetchall()
        sent = 0
        for u in users:
            try:
                await bot.send_message(u["user_id"], text)
                sent += 1
                await asyncio.sleep(0.04)
            except Exception:
                pass
        pending_inputs.pop(uid, None)
        await message.answer(f"✅ All Broadcast শেষ। পাঠানো হয়েছে: {sent}")
        return True

    if step == "admin_broadcast_user" and is_admin(uid):
        try:
            parts = text.split(maxsplit=1)
            if len(parts) < 2 or not parts[1].strip():
                raise ValueError("Missing user or message")
            target_id = resolve_user_id(parts[0])
            if not target_id:
                await message.answer("❌ এই @username বা USER_ID ডাটাবেজে পাওয়া যায়নি।")
                pending_inputs.pop(uid, None)
                return True
            msg_body = parts[1].strip()
            await bot.send_message(target_id, msg_body)
            pending_inputs.pop(uid, None)
            await message.answer(f"✅ ইউজার <code>{target_id}</code>-এর কাছে Broadcast পাঠানো হয়েছে।", parse_mode=ParseMode.HTML)
        except Exception as e:
            await message.answer(f"ফরম্যাট: <code>@username মেসেজ</code> অথবা <code>USER_ID মেসেজ</code>\nকারণ: {e}", parse_mode=ParseMode.HTML)
        return True

    return False


async def process_member_update(event: ChatMemberUpdated):
    member_id = event.new_chat_member.user.id
    new_status = event.new_chat_member.status
    old_status = event.old_chat_member.status

    active_statuses = (
        ChatMemberStatus.MEMBER,
        ChatMemberStatus.ADMINISTRATOR,
        ChatMemberStatus.CREATOR,
        ChatMemberStatus.RESTRICTED,
    )

    # Member left or was kicked/banned during 24H pending -> mark invalid so it doesn't count
    if old_status in active_statuses and new_status not in active_statuses:
        cur = db.execute(
            "UPDATE referrals SET status='invalid' WHERE member_id=? AND chat_id=? AND status='pending'",
            (member_id, event.chat.id)
        )
        if cur.rowcount:
            db.commit()
        return

    # Member joined
    if new_status not in (
        ChatMemberStatus.MEMBER, ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.RESTRICTED
    ):
        return
    if old_status in (
        ChatMemberStatus.MEMBER, ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.RESTRICTED
    ):
        return

    invite = event.invite_link
    if not invite:
        return
    link = db.execute(
        "SELECT * FROM links WHERE invite_url=? AND active=1", (invite.invite_link,)
    ).fetchone()
    if not link:
        return

    owner_id = link["owner_id"]
    if member_id == owner_id:
        return
    ensure_user(event.new_chat_member.user)
    try:
        db.execute(
            """INSERT OR IGNORE INTO referrals(owner_id,member_id,link_id,chat_id,joined_at,status)
               VALUES(?,?,?,?,?,'pending')""",
            (owner_id, member_id, link["id"], event.chat.id, now_iso())
        )
        db.commit()
    except Exception:
        log.exception("Referral tracking failed")


async def verification_worker():
    while True:
        try:
            cutoff = (datetime.now(timezone.utc) - timedelta(hours=PENDING_HOURS)).isoformat()
            rows = db.execute(
                "SELECT * FROM referrals WHERE status='pending' AND joined_at<=?", (cutoff,)
            ).fetchall()
            for r in rows:
                try:
                    member = await bot.get_chat_member(r["chat_id"], r["member_id"])
                    valid = member.status in (
                        ChatMemberStatus.MEMBER,
                        ChatMemberStatus.ADMINISTRATOR,
                        ChatMemberStatus.CREATOR,
                        ChatMemberStatus.RESTRICTED
                    )
                except Exception:
                    valid = False
                if valid:
                    cur = db.execute(
                        "UPDATE referrals SET status='credited',credited_at=? WHERE id=? AND status='pending'",
                        (now_iso(), r["id"])
                    )
                    if cur.rowcount:
                        db.commit()
                else:
                    db.execute("UPDATE referrals SET status='invalid' WHERE id=? AND status='pending'", (r["id"],))
                    db.commit()

            # After 24H updates, credit balance for any newly completed groups of `unit` credited refs
            owners = db.execute("SELECT DISTINCT owner_id FROM referrals WHERE status='credited'").fetchall()
            unit = get_refs_per_count()
            rate = money(setting("member_rate", str(DEFAULT_RATE)))
            if rate > 0:
                for o in owners:
                    owner_id = o["owner_id"]
                    credited_refs = owner_credited_refs(owner_id)
                    credited_units = credited_refs // unit
                    already_paid_units = int(
                        db.execute(
                            "SELECT COUNT(*) n FROM transactions WHERE user_id=? AND kind='referral'",
                            (owner_id,)
                        ).fetchone()["n"]
                    )
                    new_units = credited_units - already_paid_units
                    if new_units > 0:
                        payout = money(new_units) * rate
                        adjust_balance(
                            owner_id,
                            payout,
                            "referral",
                            f"{new_units} count unit(s) credited after {PENDING_HOURS}H"
                        )
                        try:
                            await bot.send_message(
                                owner_id,
                                f"✅ 24H Verification complete! +{fmt(payout)} added to Available Balance."
                            )
                        except Exception:
                            pass
        except Exception:
            log.exception("Verification worker error")
        await asyncio.sleep(CHECK_INTERVAL)


async def official_channel(message: Message):
    kb = build_official_channel_keyboard()
    await message.answer(
        f"📢 <b>Official Channel:</b> {get_official_channel_url()}\n\nJoin করে Verify Join চাপুন।",
        reply_markup=kb,
        parse_mode=ParseMode.HTML
    )


async def verify_channel(call: CallbackQuery):
    if not get_official_channel():
        await call.answer("Official Channel ID সেট করা হয়নি।", show_alert=True)
        return
    joined = await is_official_member(call.from_user.id)
    if not joined:
        await call.answer("❌ আগে Official Channel Join করুন।", show_alert=True)
        return
    ensure_user(call.from_user)
    bonus = money(setting("channel_bonus", "0.00"))
    already = db.execute(
        "SELECT 1 FROM transactions WHERE user_id=? AND kind='channel_bonus'", (call.from_user.id,)
    ).fetchone()
    bonus_msg = ""
    if not already and bonus > 0:
        adjust_balance(call.from_user.id, bonus, "channel_bonus", "Official channel join bonus")
        bonus_msg = f"\n🎁 Join Bonus: <b>{fmt(bonus)}</b>"
    await call.answer("✅ Membership verified!", show_alert=True)
    if call.message:
        await call.message.answer(
            f"✅ <b>Channel membership verified.</b>{bonus_msg}",
            parse_mode=ParseMode.HTML
        )
        await send_dashboard(call.message)


async def admin_panel(message: Message):
    if not is_admin(message.from_user.id):
        return
    pending_inputs.pop(message.from_user.id, None)
    await message.answer("⚙️ <b>ADMIN CONTROL PANEL</b>", reply_markup=admin_keyboard(), parse_mode=ParseMode.HTML)


async def admin_callback(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Access denied", show_alert=True)
        return
    data = call.data
    if data == "adm:addgroup":
        pending_inputs[call.from_user.id] = {"step": "admin_addgroup"}
        await call.message.answer(
            "👥 <b>Add Group</b>\n\n"
            "আগে বটকে Group-এ <b>Admin</b> দিন।\n"
            "তারপর Group Chat ID, নাম এবং Limit (শেষে সংখ্যা) দিন:\n"
            "উদাহরণ: <code>-1001234567890 Group A 5000</code>",
            parse_mode=ParseMode.HTML
        )
    elif data == "adm:addchannel":
        pending_inputs[call.from_user.id] = {"step": "admin_addchannel"}
        await call.message.answer(
            "📢 <b>Add Channel</b>\n\n"
            "আগে অবশ্যই বটকে Channel-এ <b>Admin</b> (Invite Link permission সহ) দিন।\n"
            "তারপর Channel Chat ID, নাম এবং Limit (শেষে সংখ্যা) দিন:\n"
            "উদাহরণ: <code>-1001234567890 My Channel 5000</code>",
            parse_mode=ParseMode.HTML
        )
    elif data == "adm:setofficial":
        await call.answer("Default Official Channel locked", show_alert=True)
        await call.message.answer(
            f"🔒 <b>Default Official Channel Locked</b>\n\n"
            f"Link: {get_official_channel_url()}\n"
            "এই Official Channel স্থায়ীভাবে লক করা আছে—অ্যাডমিন বা অন্য কেউ এটি এডিট বা ডিলিট করতে পারবে না।",
            parse_mode=ParseMode.HTML
        )
    elif data == "adm:refcount":
        pending_inputs[call.from_user.id] = {"step": "admin_refcount"}
        cur_unit = get_refs_per_count()
        await call.message.answer(
            f"🔢 <b>Set Refs Per Count</b>\n\n"
            f"বর্তমান সেটিং: প্রতি <b>{cur_unit}</b> জন রেফারেলে <b>1</b> Count।\n"
            "কতজন ইউজারে 1টা Count হবে সেই সংখ্যা লিখুন (যেমন: <code>3</code>):",
            parse_mode=ParseMode.HTML
        )
    elif data == "adm:minwithdraw":
        pending_inputs[call.from_user.id] = {"step": "admin_minwithdraw"}
        cur_min = money(setting("min_withdraw", str(MIN_WITHDRAW)))
        await call.message.answer(
            f"📉 <b>Set Minimum Withdraw</b>\n\n"
            f"বর্তমান Minimum Withdraw: <b>{fmt(cur_min)}</b>\n"
            "নতুন Minimum Withdraw অ্যামাউন্ট লিখুন (যেমন: <code>100</code>):",
            parse_mode=ParseMode.HTML
        )
    elif data == "adm:groups":
        rows = db.execute("SELECT * FROM groups ORDER BY created_at DESC").fetchall()
        if not rows:
            await call.message.answer("কোনো Group/Channel নেই।")
        else:
            for r in rows:
                used = chat_member_count(r["chat_id"])
                limit = int(r["max_members"] or 0)
                limit_txt = f"{used}/{limit}" if limit > 0 else "Unlimited"
                kb = InlineKeyboardMarkup(inline_keyboard=[[
                    InlineKeyboardButton(
                        text="Deactivate" if r["active"] else "Activate",
                        callback_data=f"grp:toggle:{r['chat_id']}"
                    ),
                    InlineKeyboardButton(
                        text="🗑️ Remove",
                        callback_data=f"grp:remove:{r['chat_id']}"
                    )
                ]])
                await call.message.answer(
                    f"{r['title']} (<code>{r['chat_id']}</code>)\n"
                    f"Total Joined: <b>{used}</b> | Limit: <b>{limit_txt}</b> | {'Active' if r['active'] else 'Inactive'}",
                    reply_markup=kb,
                    parse_mode=ParseMode.HTML
                )
    elif data == "adm:rate":
        pending_inputs[call.from_user.id] = {"step": "admin_rate"}
        await call.message.answer("নতুন Member Rate লিখুন:")
    elif data == "adm:balance":
        pending_inputs[call.from_user.id] = {"step": "admin_balance"}
        await call.message.answer(
            "ফরম্যাট: <code>@username AMOUNT NOTE</code> অথবা <code>USER_ID AMOUNT NOTE</code>\n"
            "Positive = Add, Negative = Deduct\n"
            "উদাহরণ: <code>@Rostom_1234 5000 bonus</code>",
            parse_mode=ParseMode.HTML
        )
    elif data == "adm:withdrawals":
        rows = db.execute("SELECT * FROM withdrawals WHERE status='pending' ORDER BY id").fetchall()
        if not rows:
            await call.message.answer("Pending Withdraw নেই।")
        for r in rows:
            kb = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="✅ Mark Paid", callback_data=f"wd:paid:{r['id']}"),
                InlineKeyboardButton(text="❌ Reject", callback_data=f"wd:reject:{r['id']}")
            ]])
            await call.message.answer(
                f"Request #{r['id']} | User {r['user_id']} | {fmt(money(r['amount']))}\nPay ID: {r['pay_id']}",
                reply_markup=kb
            )
    elif data == "adm:users":
        rows = db.execute("SELECT user_id,username,balance FROM users ORDER BY created_at DESC LIMIT 30").fetchall()
        await call.message.answer(
            "👥 Recent Users\n" + "\n".join(
                f"{r['user_id']} @{r['username']} — {fmt(money(r['balance']))}" for r in rows
            )
        )
    elif data == "adm:stats":
        users = db.execute("SELECT COUNT(*) n FROM users").fetchone()["n"]
        links = db.execute("SELECT COUNT(*) n FROM links WHERE active=1").fetchone()["n"]
        valid_refs = db.execute("SELECT COUNT(*) n FROM referrals WHERE status!='invalid'").fetchone()["n"]
        credited_refs = db.execute("SELECT COUNT(*) n FROM referrals WHERE status='credited'").fetchone()["n"]
        unit = get_refs_per_count()
        counted_units = credited_refs // unit
        pending_units = max(0, (valid_refs // unit) - counted_units)
        wds = db.execute("SELECT COUNT(*) n FROM withdrawals WHERE status='pending'").fetchone()["n"]
        min_w = money(setting("min_withdraw", str(MIN_WITHDRAW)))
        await call.message.answer(
            f"📊 Stats\nUsers: {users}\nActive Links: {links}\nValid Referrals: {valid_refs}\nCounted Units: {counted_units}\nPending 24H Units: {pending_units}\nPending Withdrawals: {wds}\nMin Withdraw: {fmt(min_w)}"
        )
    elif data == "adm:broadcast":
        await call.message.answer(
            "📢 <b>Broadcast Menu</b>\n\nকোন ধরনের Broadcast পাঠাতে চান তা নির্বাচন করুন:",
            reply_markup=broadcast_mode_keyboard(),
            parse_mode=ParseMode.HTML
        )
    elif data == "adm:bcast_all":
        pending_inputs[call.from_user.id] = {"step": "admin_broadcast_all"}
        await call.message.answer("🌐 <b>All Broadcast</b>\nসব ইউজারকে পাঠানোর জন্য মেসেজ লিখুন:", parse_mode=ParseMode.HTML)
    elif data == "adm:bcast_user":
        pending_inputs[call.from_user.id] = {"step": "admin_broadcast_user"}
        await call.message.answer(
            "🎯 <b>Broadcast to User</b>\n\n"
            "ফরম্যাট: <code>@username মেসেজ</code> অথবা <code>USER_ID মেসেজ</code>\n"
            "উদাহরণ: <code>@Rostom_1234 আপনার ব্যালেন্স আপডেট হয়েছে</code>",
            parse_mode=ParseMode.HTML
        )
    await call.answer()


async def group_toggle(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Access denied", show_alert=True)
        return
    chat_id = int(call.data.split(":")[2])
    db.execute("UPDATE groups SET active=CASE active WHEN 1 THEN 0 ELSE 1 END WHERE chat_id=?", (chat_id,))
    db.commit()
    await call.answer("Group status updated")


async def group_remove(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Access denied", show_alert=True)
        return
    chat_id = int(call.data.split(":")[2])
    row = db.execute("SELECT title FROM groups WHERE chat_id=?", (chat_id,)).fetchone()
    if not row:
        await call.answer("Channel/Group পাওয়া যায়নি।", show_alert=True)
        return
    active_links = db.execute("SELECT id, invite_url FROM links WHERE chat_id=? AND active=1", (chat_id,)).fetchall()
    for l in active_links:
        try:
            await bot.revoke_chat_invite_link(chat_id, l["invite_url"])
        except Exception:
            pass
    db.execute("UPDATE links SET active=0 WHERE chat_id=?", (chat_id,))
    db.execute("DELETE FROM groups WHERE chat_id=?", (chat_id,))
    set_setting("link_rr_index", "0")
    db.commit()
    await call.answer("Removed", show_alert=True)
    if call.message:
        await call.message.edit_text(
            f"🗑️ <b>{row['title']}</b> (<code>{chat_id}</code>) রিমুভ করা হয়েছে।",
            parse_mode=ParseMode.HTML
        )


async def delete_link_callback(call: CallbackQuery):
    if not is_admin(call.from_user.id) and not await is_official_member(call.from_user.id):
        await call.answer("আগে Official Channel-এ Join করুন!", show_alert=True)
        await send_force_join(call)
        return
    link_id = int(call.data.split(":")[1])
    cur = db.execute(
        "UPDATE links SET active=0 WHERE id=? AND owner_id=? AND active=1",
        (link_id, call.from_user.id)
    )
    if cur.rowcount:
        db.commit()
        try:
            row = db.execute("SELECT invite_url, chat_id FROM links WHERE id=?", (link_id,)).fetchone()
            await bot.revoke_chat_invite_link(row["chat_id"], row["invite_url"])
        except Exception:
            log.exception("Invite link revocation failed")
        await call.answer("Link deleted", show_alert=True)
        await call.message.edit_text("✅ Link Delete করা হয়েছে।")
    else:
        await call.answer("Link পাওয়া যায়নি।", show_alert=True)


async def withdrawal_action(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Access denied", show_alert=True)
        return
    _, action, wid_s = call.data.split(":")
    wid = int(wid_s)
    row = db.execute("SELECT * FROM withdrawals WHERE id=? AND status='pending'", (wid,)).fetchone()
    if not row:
        await call.answer("Request already processed.", show_alert=True)
        return
    if action == "paid":
        db.execute(
            "UPDATE withdrawals SET status='paid',reviewed_at=?,admin_id=? WHERE id=?",
            (now_iso(), call.from_user.id, wid)
        )
        u = db.execute("SELECT total_withdrawn FROM users WHERE user_id=?", (row["user_id"],)).fetchone()
        db.execute(
            "UPDATE users SET total_withdrawn=? WHERE user_id=?",
            (str(money(u["total_withdrawn"]) + money(row["amount"])), row["user_id"])
        )
        db.execute(
            "INSERT INTO transactions(user_id,amount,kind,note,created_at) VALUES(?,?,?,?,?)",
            (row["user_id"], "0.00", "withdraw_paid", f"Withdrawal #{wid} paid", now_iso())
        )
        db.commit()
        await bot.send_message(row["user_id"], f"✅ Withdraw #{wid} Paid হয়েছে: {fmt(money(row['amount']))}")
        await call.message.edit_text(f"✅ Request #{wid} marked PAID by admin {call.from_user.id}.")
    elif action == "reject":
        db.execute(
            "UPDATE withdrawals SET status='rejected',reviewed_at=?,admin_id=? WHERE id=?",
            (now_iso(), call.from_user.id, wid)
        )
        adjust_balance(row["user_id"], money(row["amount"]), "withdraw_refund", f"Rejected withdrawal #{wid}")
        db.commit()
        await bot.send_message(row["user_id"], f"❌ Withdraw #{wid} Rejected. টাকা Balance-এ ফেরত দেওয়া হয়েছে।")
        await call.message.edit_text(f"❌ Request #{wid} rejected; reserved balance refunded.")
    await call.answer()


async def start(message: Message):
    pending_inputs.pop(message.from_user.id, None)
    if not is_admin(message.from_user.id) and not await is_official_member(message.from_user.id):
        await send_force_join(message)
        return
    ensure_user(message.from_user)
    await send_dashboard(message)


async def text_router(message: Message):
    if not message.text:
        return
    if not is_admin(message.from_user.id) and not await is_official_member(message.from_user.id):
        await send_force_join(message)
        return
    if await handle_text_input(message):
        return
    text = message.text.strip()
    if text == "➕ Create Link":
        await create_link_prompt(message)
    elif text == "🔗 My Link List":
        await show_links(message)
    elif text == "🗑️ Delete Link":
        await delete_link_prompt(message)
    elif text == "💸 Withdraw":
        await withdraw_start(message)
    elif text == "⏳ Withdraw Pending":
        await withdraw_pending_view(message)
    elif text == "📜 Withdraw History":
        await withdraw_history_view(message)
    elif text == "👤 My Account":
        await account(message)
    elif text == "🔄 Refresh":
        await send_dashboard(message)
    elif text == "📢 Official Channel":
        await official_channel(message)
    elif text == "/admin" and is_admin(message.from_user.id):
        await admin_panel(message)


async def main():
    global bot
    init_db()
    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    dp.message.register(start, CommandStart())
    dp.message.register(admin_panel, Command("admin"))
    dp.message.register(text_router, F.text)
    dp.callback_query.register(verify_channel, F.data == "channel:verify")
    dp.callback_query.register(link_action_callback, F.data.startswith("link:"))
    dp.callback_query.register(admin_callback, F.data.startswith("adm:"))
    dp.callback_query.register(group_toggle, F.data.startswith("grp:toggle:"))
    dp.callback_query.register(group_remove, F.data.startswith("grp:remove:"))
    dp.callback_query.register(delete_link_callback, F.data.startswith("del:"))
    dp.callback_query.register(withdrawal_action, F.data.startswith("wd:"))
    dp.chat_member.register(process_member_update)
    asyncio.create_task(verification_worker())
    log.info("Bot is running")
    await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())


if __name__ == "__main__":
    asyncio.run(main())

import os
import shutil
import sqlite3
import logging
from datetime import datetime

from telegram import (
    Update,
    BotCommand,
    ReplyKeyboardMarkup,
)

from telegram.ext import (
    ApplicationBuilder,
    MessageHandler,
    CommandHandler,
    ContextTypes,
    filters,
)

# =========================================================
# LOGGING SETUP
# =========================================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler("bot.log", mode="a"),
    ]
)

# Silence noisy telegram/httpx internals
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("telegram").setLevel(logging.WARNING)
logging.getLogger("apscheduler").setLevel(logging.WARNING)

log = logging.getLogger("bot")

log.info("━" * 50)
log.info("  Bot started")
log.info("━" * 50)

# =========================================================
# CONFIG
# =========================================================

BOT_TOKEN = "8857765450:AAFVKhIO-wQWos3x1HFNtWhpUjqggv7j8ps"
OWNER_ID      = 6337743764
CHANNEL_ID    = -1003791633834          # channel to push updated txt files
ADMINS_DB_FILE = "admins.db"
DATA_FOLDER    = "admin_data"
BACKUP_FOLDER  = "backups"
EXPORT_FOLDER  = "user_exports"          # auto-updated txt files per user
SHUTDOWN_FLAG  = ".graceful_shutdown"  # flag file to track graceful shutdowns

log.info(f"  Owner ID   : {OWNER_ID}")
log.info(f"  Channel ID : {CHANNEL_ID}")

# =========================================================
# BUTTON MENUS
# =========================================================

admin_keyboard = ReplyKeyboardMarkup(
    [
        ["/count", "/check"],
        ["/list", "/export"],
        ["/backup", "/add"],
    ],
    resize_keyboard=True
)

owner_keyboard = ReplyKeyboardMarkup(
    [
        ["/count", "/check"],
        ["/list", "/export"],
        ["/backup", "/add"],
        ["/addadmin", "/removeadmin"],
        ["/listadmins", "/viewadmin"],
        ["/addto", "/deletefrom"],
        ["/requests", "/approved"],
        ["/approve", "/deny"],
        ["/maintenance", "/ghost"],
    ],
    resize_keyboard=True
)

# Keyboard shown when asking user to pick a mode
mode_select_keyboard = ReplyKeyboardMarkup(
    [["🏦 SBI", "🏦 UGB"]],
    resize_keyboard=True,
    one_time_keyboard=False
)

# Keyboard shown while in add session (after mode selected)
add_session_keyboard = ReplyKeyboardMarkup(
    [["🔄 Change Mode", "❌ Exit"]],
    resize_keyboard=True,
    one_time_keyboard=False
)

def get_keyboard(user_id):
    return owner_keyboard if user_id == OWNER_ID else admin_keyboard

# =========================================================
# MAINTENANCE MODE
# =========================================================

maintenance_mode = False   # toggled by owner via /maintenance on|off

# =========================================================
# GHOST MODE
# =========================================================

# =========================================================
# GHOST MODE TRACKING
# Owner can impersonate any admin
# =========================================================

ghost_mode = {}   # owner_id -> target_admin_id

def is_in_ghost_mode(user_id):
    """Returns target admin ID if owner is in ghost mode, else None."""
    return ghost_mode.get(user_id)

def get_effective_user_id(user_id):
    """Returns the effective user ID (ghost target if in ghost mode, else original)."""
    if user_id == OWNER_ID and user_id in ghost_mode:
        return ghost_mode[user_id]
    return user_id

# =========================================================
# SAVE MODE TRACKING
# "sbi" (default) or "ugb" per user
# =========================================================

user_save_mode = {}   # user_id -> "sbi" | "ugb"

def get_save_mode(user_id):
    return user_save_mode.get(user_id, "sbi")  # SBI is the default mode

def set_save_mode(user_id, mode):
    user_save_mode[user_id] = mode

# add session states: "selecting_mode" | "adding"
add_session = {}   # user_id -> {"state": ..., "mode": ...}

# =========================================================
# CHECK MODE USERS
# =========================================================

check_mode_users = set()

# =========================================================
# DATABASE SETUP
# =========================================================

log.info("  Databases ready")
os.makedirs(DATA_FOLDER, exist_ok=True)

admins_conn   = sqlite3.connect(ADMINS_DB_FILE, check_same_thread=False)
admins_cursor = admins_conn.cursor()

admins_cursor.execute("""
CREATE TABLE IF NOT EXISTS admins (
    user_id INTEGER PRIMARY KEY,
    added_at TEXT
)
""")

admins_cursor.execute("""
CREATE TABLE IF NOT EXISTS access_requests (
    user_id    INTEGER PRIMARY KEY,
    username   TEXT,
    full_name  TEXT,
    requested_at TEXT,
    status     TEXT DEFAULT 'pending'
)
""")

admins_cursor.execute(
    "INSERT OR IGNORE INTO admins (user_id, added_at) VALUES (?, ?)",
    (OWNER_ID, datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
)
admins_conn.commit()

# =========================================================
# PER-ADMIN DB HELPERS
# =========================================================

def get_admin_db_path(user_id):
    return os.path.join(DATA_FOLDER, f"data_{user_id}.db")

def get_mode_db_path(user_id, mode="sbi"):
    """Returns DB path for a given mode."""
    if mode == "ugb":
        return os.path.join(DATA_FOLDER, f"{user_id}_ugb.db")
    # sbi is the default — maps to the existing data_{id}.db
    return os.path.join(DATA_FOLDER, f"data_{user_id}.db")


def get_mode_conn(user_id, mode="sbi"):
    """Opens (or creates) a connection to a mode-specific DB."""
    db_path = get_mode_db_path(user_id, mode)
    conn = sqlite3.connect(db_path, check_same_thread=False)
    cur  = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS numbers (
            number   TEXT PRIMARY KEY,
            added_at TEXT
        )
    """)
    conn.commit()
    return conn, cur


_admin_connections = {}

def get_conn(user_id, mode="sbi"):
    """Returns cached (conn, cursor) for a user+mode, creating DB if needed."""
    key = (user_id, mode)
    if key not in _admin_connections:
        _admin_connections[key] = get_mode_conn(user_id, mode)
    return _admin_connections[key]

# =========================================================
# ADMIN MANAGEMENT HELPERS
# =========================================================

def is_owner(user_id):
    return user_id == OWNER_ID


def is_admin(user_id):
    if user_id == OWNER_ID:
        return True
    admins_cursor.execute("SELECT 1 FROM admins WHERE user_id = ?", (user_id,))
    return admins_cursor.fetchone() is not None


def add_admin(user_id):
    admins_cursor.execute(
        "INSERT OR IGNORE INTO admins (user_id, added_at) VALUES (?, ?)",
        (user_id, datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    )
    admins_conn.commit()
    get_conn(user_id)
    log.info(f"  Admin added  → {user_id}")


def remove_admin(user_id):
    admins_cursor.execute("DELETE FROM admins WHERE user_id = ?", (user_id,))
    admins_conn.commit()
    for mode in ("sbi", "ugb"):
        key = (user_id, mode)
        if key in _admin_connections:
            conn, _ = _admin_connections.pop(key)
            conn.close()
    log.info(f"  Admin removed → {user_id}")


def list_admins():
    admins_cursor.execute("SELECT user_id, added_at FROM admins ORDER BY added_at ASC")
    return admins_cursor.fetchall()

# =========================================================
# ACCESS REQUEST HELPERS
# =========================================================

def has_pending_request(user_id):
    admins_cursor.execute(
        "SELECT 1 FROM access_requests WHERE user_id = ? AND status = 'pending'", (user_id,)
    )
    return admins_cursor.fetchone() is not None


def add_request(user_id, username, full_name):
    admins_cursor.execute(
        "INSERT OR REPLACE INTO access_requests (user_id, username, full_name, requested_at, status) VALUES (?, ?, ?, ?, 'pending')",
        (user_id, username or "", full_name or "", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    )
    admins_conn.commit()
    log.info(f"  Access request  → User {user_id} ({full_name}, {username})")


def update_request_status(user_id, status):
    admins_cursor.execute(
        "UPDATE access_requests SET status = ? WHERE user_id = ?", (status, user_id)
    )
    admins_conn.commit()


def get_requests_by_status(status):
    admins_cursor.execute(
        "SELECT user_id, username, full_name, requested_at FROM access_requests WHERE status = ? ORDER BY requested_at DESC",
        (status,)
    )
    return admins_cursor.fetchall()


def remove_request(user_id):
    admins_cursor.execute("DELETE FROM access_requests WHERE user_id = ?", (user_id,))
    admins_conn.commit()

# =========================================================
# NUMBER OPERATIONS
# =========================================================

def get_count(user_id, mode="sbi"):
    conn, cur = get_conn(user_id, mode)
    cur.execute("SELECT COUNT(*) FROM numbers")
    return cur.fetchone()[0]


def number_exists(number, user_id, mode="sbi"):
    conn, cur = get_conn(user_id, mode)
    cur.execute("SELECT 1 FROM numbers WHERE number = ?", (number,))
    return cur.fetchone() is not None


def save_number(number, user_id, mode="sbi"):
    conn, cur = get_conn(user_id, mode)
    cur.execute(
        "INSERT INTO numbers (number, added_at) VALUES (?, ?)",
        (number, datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    )
    conn.commit()


def get_all_numbers(user_id, mode="sbi"):
    conn, cur = get_conn(user_id, mode)
    cur.execute("SELECT number FROM numbers ORDER BY number ASC")
    return [r[0] for r in cur.fetchall()]


def auto_export_user(user_id, mode="sbi"):
    """Rebuild the user's txt file from their current DB. Called after every save/delete."""
    os.makedirs(EXPORT_FOLDER, exist_ok=True)
    numbers  = get_all_numbers(user_id, mode)
    out_file = os.path.join(EXPORT_FOLDER, f"{user_id}_{mode}.txt")
    with open(out_file, "w") as f:
        for n in numbers:
            f.write(n + "\n")
    log.info(f"  Auto-export updated  → {out_file}  ({len(numbers)} numbers)")
    return out_file


async def push_to_channel(bot, user_id, mode, out_file, count):
    """Send the updated txt file to the channel."""
    try:
        caption = f"📋 Admin {user_id} | {mode.upper()} | {count} numbers"
        with open(out_file, "rb") as f:
            await bot.send_document(chat_id=CHANNEL_ID, document=f, caption=caption)
        log.info(f"  Channel push  → {out_file}  ({count} numbers)")
    except Exception as e:
        log.warning(f"  Channel push failed  → {out_file}: {e}")


def delete_number(number, user_id, mode="sbi"):
    conn, cur = get_conn(user_id, mode)
    cur.execute("DELETE FROM numbers WHERE number = ?", (number,))
    conn.commit()
    return cur.rowcount > 0

# =========================================================
# BACKUP HELPERS
# =========================================================

def create_admin_backup(user_id):
    os.makedirs(BACKUP_FOLDER, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    src = get_admin_db_path(user_id)
    dst = os.path.join(BACKUP_FOLDER, f"backup_{user_id}_{timestamp}.db")
    shutil.copy(src, dst)
    log.info(f"  Backup created  → {dst}")
    return dst


def create_owner_backup():
    os.makedirs(BACKUP_FOLDER, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    zip_base  = os.path.join(BACKUP_FOLDER, f"full_backup_{timestamp}")
    archive   = shutil.make_archive(zip_base, "zip", DATA_FOLDER)
    log.info(f"  Full backup created  → {archive}")
    return archive

# =========================================================
# COMMAND MENU
# =========================================================

async def set_commands(app):
    commands = [
        BotCommand("start",          "Open bot menu"),
        BotCommand("count",          "Show your total saved numbers"),
        BotCommand("check",          "Check if number(s) exist in your data"),
        BotCommand("add",            "Add numbers (select SBI or UGB mode)"),
        BotCommand("list",           "Show your saved numbers in chat"),
        BotCommand("export",         "Export your numbers as txt file"),
        BotCommand("backup",         "Backup your database"),
        BotCommand("addadmin",       "Owner: Add an admin"),
        BotCommand("removeadmin",    "Owner: Remove an admin"),
        BotCommand("listadmins",     "Owner: List all admins"),
        BotCommand("viewadmin",      "Owner: View an admin's numbers"),
        BotCommand("addto",          "Owner: Add numbers to any admin's data"),
        BotCommand("deletefrom",     "Owner: Delete numbers from any admin's data"),
        BotCommand("approve",        "Owner: Approve access request"),
        BotCommand("deny",           "Owner: Deny access request"),
        BotCommand("requests",       "Owner: List pending access requests"),
        BotCommand("approved",       "Owner: List approved requests"),
        BotCommand("denied",         "Owner: List denied requests"),
        BotCommand("request_access", "Request access to this bot"),
        BotCommand("maintenance",    "Owner: Enable or disable maintenance mode"),
        BotCommand("ghost",          "Owner: Enter ghost mode to act as any admin"),
    ]
    await app.bot.set_my_commands(commands)
    log.info("  Commands registered with Telegram")

# =========================================================
# MAINTENANCE CHECK HELPER
# =========================================================

async def check_maintenance(update: Update) -> bool:
    """Returns True (and replies) if maintenance mode is ON and user is not owner."""
    if maintenance_mode and update.effective_user.id != OWNER_ID:
        await update.message.reply_text(
            "🔧 Bot is under maintenance.\n\n"
            "Please wait while we make improvements.\n"
            "You'll be notified when the bot is back online."
        )
        return True
    return False


# =========================================================
# MAINTENANCE COMMAND (Owner only)
# =========================================================

async def maintenance_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global maintenance_mode
    user_id = update.effective_user.id

    if not is_owner(user_id):
        await deny(update)
        return

    if not context.args or context.args[0].lower() not in ("on", "off"):
        status = "ON 🔧" if maintenance_mode else "OFF ✅"
        await update.message.reply_text(
            f"Current maintenance status: {status}\n\n"
            "Usage:\n"
            "/maintenance on  — enable maintenance\n"
            "/maintenance off — disable maintenance",
            reply_markup=get_keyboard(user_id)
        )
        return

    action = context.args[0].lower()

    if action == "on":
        maintenance_mode = True
        log.info("  Maintenance mode ON — notifying all admins...")

        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        # Notify all admins
        admins = list_admins()
        notified = 0
        for admin_id, _ in admins:
            if admin_id == OWNER_ID:
                continue
            try:
                await context.bot.send_message(
                    chat_id=admin_id,
                    text=(
                        "🔧 Maintenance Mode Enabled\n\n"
                        "The bot is temporarily under maintenance.\n"
                        "Please stop your current work and wait.\n"
                        "You'll be notified when the bot is back online.\n\n"
                        f"⏰ Time: {timestamp}"
                    )
                )
                notified += 1
            except Exception as e:
                log.warning(f"  Maintenance notify failed for {admin_id}: {e}")

        log.info(f"  Maintenance ON  |  Notified {notified} admin(s)")
        await update.message.reply_text(
            f"🔧 Maintenance mode is now ON.\n"
            f"Notified {notified} admin(s).",
            reply_markup=get_keyboard(user_id)
        )

    else:  # off
        maintenance_mode = False
        log.info("  Maintenance mode OFF — notifying all admins...")

        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        admins = list_admins()
        notified = 0
        for admin_id, _ in admins:
            if admin_id == OWNER_ID:
                continue
            try:
                await context.bot.send_message(
                    chat_id=admin_id,
                    text=(
                        "✅ Maintenance Complete\n\n"
                        "The bot is back online.\n"
                        "You can resume your work now.\n\n"
                        f"⏰ Time: {timestamp}"
                    )
                )
                notified += 1
            except Exception as e:
                log.warning(f"  Maintenance notify failed for {admin_id}: {e}")

        log.info(f"  Maintenance OFF  |  Notified {notified} admin(s)")
        await update.message.reply_text(
            f"✅ Maintenance mode is now OFF.\n"
            f"Notified {notified} admin(s).",
            reply_markup=get_keyboard(user_id)
        )


# =========================================================

async def deny(update: Update):
    user_id = update.effective_user.id
    log.info(f"  Unauthorized access attempt  → User {user_id}")
    await update.message.reply_text(
        "❌ You don't have access to this bot.\n\n"
        "To request access send:\n"
        "/request_access\n\n"
        "Your request will be sent to the bot owner for approval."
    )

# =========================================================
# GHOST MODE COMMAND (Owner only)
# =========================================================

async def ghost_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    if not is_owner(user_id):
        await deny(update)
        return

    # Exit ghost mode
    if context.args and context.args[0].lower() == "exit":
        if user_id not in ghost_mode:
            await update.message.reply_text(
                "⚠️ You are not in ghost mode.",
                reply_markup=get_keyboard(user_id)
            )
            return
        
        target_id = ghost_mode.pop(user_id)
        log.info(f"  👻 Ghost mode OFF  → Owner {user_id} exited from admin {target_id}")
        await update.message.reply_text(
            f"✅ Exited ghost mode.\n\n"
            f"You are no longer acting as admin {target_id}.",
            reply_markup=get_keyboard(user_id)
        )
        return

    # Enter ghost mode
    if not context.args:
        current_ghost = is_in_ghost_mode(user_id)
        status = f"Currently ghosting as: {current_ghost}" if current_ghost else "Not in ghost mode"
        await update.message.reply_text(
            f"👻 Ghost Mode\n\n"
            f"{status}\n\n"
            "Usage:\n"
            "/ghost <user_id>  — enter ghost mode as that admin\n"
            "/ghost exit       — exit ghost mode",
            reply_markup=get_keyboard(user_id)
        )
        return

    try:
        target_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ Invalid user ID.", reply_markup=get_keyboard(user_id))
        return

    if target_id == OWNER_ID:
        await update.message.reply_text(
            "❌ Cannot ghost as yourself.",
            reply_markup=get_keyboard(user_id)
        )
        return

    if not is_admin(target_id):
        await update.message.reply_text(
            f"❌ User {target_id} is not an admin.",
            reply_markup=get_keyboard(user_id)
        )
        return

    ghost_mode[user_id] = target_id
    sbi_count = get_count(target_id, "sbi")
    ugb_count = get_count(target_id, "ugb")
    log.info(f"  👻 Ghost mode ON  → Owner {user_id} now acting as admin {target_id}")

    await update.message.reply_text(
        f"👻 Ghost Mode Activated\n\n"
        f"You are now acting as admin {target_id}.\n\n"
        f"📊 Their data:\n"
        f"🏦 SBI: {sbi_count}\n"
        f"🏦 UGB: {ugb_count}\n\n"
        f"All commands will affect their data.\n"
        f"Use /ghost exit to return to owner mode.",
        reply_markup=admin_keyboard  # Show admin keyboard in ghost mode
    )

# =========================================================
# START
# =========================================================

async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user    = update.effective_user
    user_id = user.id

    if not is_admin(user_id):
        await deny(update)
        return

    if await check_maintenance(update):
        return

    effective_id = get_effective_user_id(user_id)
    ghost_indicator = f" 👻 [Ghosting as {effective_id}]" if is_in_ghost_mode(user_id) else ""
    role = "Owner" if is_owner(user_id) else "Admin"
    log.info(f"  /start  → User {user_id} ({user.username or 'no username'})  [{role}]{ghost_indicator}")

    await update.message.reply_text(
        f"Data List{ghost_indicator}\n\n"
        "✅ Send 4-digit numbers to save them.\n"
        "✅ Multiple numbers per message supported.\n"
        "✅ Duplicates are skipped automatically.\n\n"
        "⚠️ SBI mode is ON by default.\n"
        "Your numbers will be saved in the SBI list.\n"
        "To switch mode use /add command.",
        reply_markup=admin_keyboard if is_in_ghost_mode(user_id) else get_keyboard(user_id)
    )

# =========================================================
# COUNT
# =========================================================

async def count_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    if not is_admin(user_id):
        await deny(update)
        return

    if await check_maintenance(update):
        return

    effective_id = get_effective_user_id(user_id)
    ghost_indicator = f" 👻 [Admin {effective_id}]" if is_in_ghost_mode(user_id) else ""
    
    sbi_count = get_count(effective_id, "sbi")
    ugb_count = get_count(effective_id, "ugb")
    total     = sbi_count + ugb_count
    mode      = get_save_mode(effective_id)
    log.info(f"  /count  → User {user_id}{ghost_indicator}  |  SBI:{sbi_count} UGB:{ugb_count} Total:{total}")

    await update.message.reply_text(
        f"📊 Your Numbers{ghost_indicator}\n\n"
        f"🏦 SBI : {sbi_count}\n"
        f"🏦 UGB : {ugb_count}\n"
        f"─────────────\n"
        f"Total  : {total}\n\n"
        f"Active mode: {mode.upper()}",
        reply_markup=admin_keyboard if is_in_ghost_mode(user_id) else get_keyboard(user_id)
    )

# =========================================================
# CHECK
# =========================================================

async def check_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    if not is_admin(user_id):
        await deny(update)
        return

    if await check_maintenance(update):
        return

    effective_id = get_effective_user_id(user_id)
    ghost_indicator = f" 👻 [Admin {effective_id}]" if is_in_ghost_mode(user_id) else ""
    
    check_mode_users.add(user_id)
    log.info(f"  /check  → User {user_id}{ghost_indicator}  |  Check mode ON")

    await update.message.reply_text(
        f"🔍 Send 4-digit number(s) to check in your data.{ghost_indicator}",
        reply_markup=admin_keyboard if is_in_ghost_mode(user_id) else get_keyboard(user_id)
    )

# =========================================================
# ADD COMMAND — starts an add session with mode selection
# =========================================================

async def add_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    if not is_admin(user_id):
        await deny(update)
        return

    if await check_maintenance(update):
        return

    effective_id = get_effective_user_id(user_id)
    ghost_indicator = f" 👻 [Admin {effective_id}]" if is_in_ghost_mode(user_id) else ""
    
    # Start add session in mode-selecting state
    add_session[user_id] = {"state": "selecting_mode", "mode": None}
    log.info(f"  /add  → User {user_id}{ghost_indicator}  |  Waiting for mode selection")

    await update.message.reply_text(
        f"➕ Add Numbers{ghost_indicator}\n\n"
        "Select the mode to save numbers in:",
        reply_markup=mode_select_keyboard
    )


# =========================================================
# LIST
# =========================================================

async def list_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    if not is_admin(user_id):
        await deny(update)
        return

    if await check_maintenance(update):
        return

    effective_id = get_effective_user_id(user_id)
    ghost_indicator = f" 👻 [Admin {effective_id}]" if is_in_ghost_mode(user_id) else ""
    
    sbi_nums = get_all_numbers(effective_id, "sbi")
    ugb_nums = get_all_numbers(effective_id, "ugb")

    total = len(sbi_nums) + len(ugb_nums)
    log.info(f"  /list  → User {user_id}{ghost_indicator}  |  SBI:{len(sbi_nums)} UGB:{len(ugb_nums)}")

    if total == 0:
        await update.message.reply_text(
            f"⚠️ You have no numbers saved yet.{ghost_indicator}",
            reply_markup=admin_keyboard if is_in_ghost_mode(user_id) else get_keyboard(user_id)
        )
        return

    MAX_PER_PAGE = 100

    async def send_section(title, numbers):
        if not numbers:
            await update.message.reply_text(f"{title}{ghost_indicator}\n\n— No numbers saved —")
            return
        pages = (len(numbers) + MAX_PER_PAGE - 1) // MAX_PER_PAGE
        for page in range(pages):
            start = page * MAX_PER_PAGE
            chunk = numbers[start:start + MAX_PER_PAGE]
            header = f"{title} ({len(numbers)} total)" if pages == 1 else f"{title} — Page {page+1}/{pages}"
            await update.message.reply_text(f"{header}\n\n" + "\n".join(chunk))

    await send_section("🏦 SBI", sbi_nums)
    await send_section("🏦 UGB", ugb_nums)

    await update.message.reply_text(
        f"✅ Total across all modes: {total}{ghost_indicator}",
        reply_markup=admin_keyboard if is_in_ghost_mode(user_id) else get_keyboard(user_id)
    )

# =========================================================
# EXPORT
# =========================================================

async def export_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    if not is_admin(user_id):
        await deny(update)
        return

    if await check_maintenance(update):
        return

    effective_id = get_effective_user_id(user_id)
    ghost_indicator = f" 👻 [Admin {effective_id}]" if is_in_ghost_mode(user_id) else ""
    
    mode    = get_save_mode(effective_id)
    numbers = get_all_numbers(effective_id, mode)

    if not numbers:
        log.info(f"  /export  → User {user_id}{ghost_indicator} [{mode.upper()}]  |  No numbers to export")
        await update.message.reply_text(
            f"⚠️ You have no numbers saved in {mode.upper()} mode yet.{ghost_indicator}",
            reply_markup=admin_keyboard if is_in_ghost_mode(user_id) else get_keyboard(user_id)
        )
        return

    export_file = f"export_{effective_id}_{mode}.txt"
    with open(export_file, "w") as f:
        for n in numbers:
            f.write(n + "\n")

    log.info(f"  /export  → User {user_id}{ghost_indicator} [{mode.upper()}]  |  Exported {len(numbers)} numbers")
    await update.message.reply_document(
        document=open(export_file, "rb"),
        caption=f"✅ Export done [{mode.upper()}]. Total: {len(numbers)} numbers.{ghost_indicator}"
    )
    os.remove(export_file)

# =========================================================
# BACKUP
# =========================================================

async def backup_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    if not is_admin(user_id):
        await deny(update)
        return

    if await check_maintenance(update):
        return

    if is_in_ghost_mode(user_id):
        # In ghost mode — backup the target admin's DB
        effective_id = get_effective_user_id(user_id)
        backup_file  = create_admin_backup(effective_id)
        caption      = f"✅ Backup for admin {effective_id} 👻"
        log.info(f"  /backup  → Owner {user_id} 👻 [Admin {effective_id}]  |  File: {backup_file}")
        await update.message.reply_document(
            document=open(backup_file, "rb"),
            caption=caption,
            reply_markup=admin_keyboard
        )
    elif is_owner(user_id):
        backup_file = create_owner_backup()
        caption = "✅ Full backup — all admin databases (zip)."
        log.info(f"  /backup  → Owner {user_id}  |  File: {backup_file}")
        await update.message.reply_document(
            document=open(backup_file, "rb"),
            caption=caption,
            reply_markup=get_keyboard(user_id)
        )
    else:
        backup_file = create_admin_backup(user_id)
        caption = f"✅ Your database backup (data_{user_id}.db)."
        log.info(f"  /backup  → User {user_id}  |  File: {backup_file}")
        await update.message.reply_document(
            document=open(backup_file, "rb"),
            caption=caption,
            reply_markup=get_keyboard(user_id)
        )

# =========================================================
# ADD ADMIN
# =========================================================

async def addadmin_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    if not is_owner(user_id):
        await deny(update)
        return

    if not context.args:
        await update.message.reply_text("Usage: /addadmin <user_id>", reply_markup=get_keyboard(user_id))
        return

    try:
        new_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ Invalid user ID.", reply_markup=get_keyboard(user_id))
        return

    if new_id == OWNER_ID:
        await update.message.reply_text("⚠️ Owner is already super admin.", reply_markup=get_keyboard(user_id))
        return

    add_admin(new_id)
    await update.message.reply_text(
        f"✅ Admin added: {new_id}\nTheir DB: admin_data/data_{new_id}.db",
        reply_markup=get_keyboard(user_id)
    )

# =========================================================
# REMOVE ADMIN
# =========================================================

async def removeadmin_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    if not is_owner(user_id):
        await deny(update)
        return

    if not context.args:
        await update.message.reply_text("Usage: /removeadmin <user_id>", reply_markup=get_keyboard(user_id))
        return

    try:
        target_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ Invalid user ID.", reply_markup=get_keyboard(user_id))
        return

    if target_id == OWNER_ID:
        await update.message.reply_text("❌ Cannot remove the bot owner.", reply_markup=get_keyboard(user_id))
        return

    remove_admin(target_id)
    await update.message.reply_text(
        f"✅ Admin removed: {target_id}\nNote: Their DB file is kept in admin_data/ for records.",
        reply_markup=get_keyboard(user_id)
    )

# =========================================================
# LIST ADMINS
# =========================================================

async def listadmins_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    if not is_owner(user_id):
        await deny(update)
        return

    admins = list_admins()
    if not admins:
        await update.message.reply_text("No admins found.")
        return

    log.info(f"  /listadmins  → Owner {user_id}  |  {len(admins)} admins")
    lines_out = ["👥 Admin List:\n"]
    for admin_id, added_at in admins:
        total = get_count(admin_id, "sbi") + get_count(admin_id, "ugb")
        tag   = " 👑 Owner" if admin_id == OWNER_ID else ""
        lines_out.append(
            f"• ID: {admin_id}{tag}\n"
            f"  DB: data_{admin_id}.db\n"
            f"  Numbers: {total} | Since: {added_at}"
        )

    await update.message.reply_text("\n".join(lines_out), reply_markup=get_keyboard(user_id))

# =========================================================
# VIEW ADMIN DATA
# =========================================================

async def viewadmin_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    if not is_owner(user_id):
        await deny(update)
        return

    if not context.args:
        await update.message.reply_text("Usage: /viewadmin <user_id>", reply_markup=get_keyboard(user_id))
        return

    try:
        target_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ Invalid user ID.", reply_markup=get_keyboard(user_id))
        return

    numbers = get_all_numbers(target_id)
    if not numbers:
        log.info(f"  /viewadmin  → Owner {user_id}  |  Admin {target_id} has no numbers")
        await update.message.reply_text(f"⚠️ Admin {target_id} has no numbers saved.", reply_markup=get_keyboard(user_id))
        return

    export_file = f"view_{target_id}.txt"
    with open(export_file, "w") as f:
        for n in numbers:
            f.write(n + "\n")

    log.info(f"  /viewadmin  → Owner {user_id}  |  Admin {target_id}  |  {len(numbers)} numbers")
    await update.message.reply_document(
        document=open(export_file, "rb"),
        caption=f"📋 Admin {target_id} — {len(numbers)} numbers."
    )
    os.remove(export_file)

# =========================================================
# ADD TO / DELETE FROM (Owner modify mode)
# =========================================================

owner_modify_mode = {}  # owner_id -> {"action": "add"/"delete", "target": int}


async def addto_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    log.info(f"[CMD] /addto — user={user_id} args={context.args}")

    if not is_owner(user_id):
        await deny(update)
        return

    if not context.args:
        await update.message.reply_text(
            "Usage: /addto <user_id>\nThen send the 4-digit numbers to add.",
            reply_markup=get_keyboard(user_id)
        )
        return

    try:
        target_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ Invalid user ID.", reply_markup=get_keyboard(user_id))
        return

    owner_modify_mode[user_id] = {"action": "add", "target": target_id}
    log.info(f"  /addto  → Owner {user_id}  |  Target admin: {target_id}  |  Waiting for numbers...")

    await update.message.reply_text(
        f"✏️ Add mode — target admin: {target_id}\n\nSend the 4-digit numbers to add.",
        reply_markup=get_keyboard(user_id)
    )


async def deletefrom_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    log.info(f"[CMD] /deletefrom — user={user_id} args={context.args}")

    if not is_owner(user_id):
        await deny(update)
        return

    if not context.args:
        await update.message.reply_text(
            "Usage: /deletefrom <user_id>\nThen send the 4-digit numbers to delete.",
            reply_markup=get_keyboard(user_id)
        )
        return

    try:
        target_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ Invalid user ID.", reply_markup=get_keyboard(user_id))
        return

    owner_modify_mode[user_id] = {"action": "delete", "target": target_id}
    log.info(f"  /deletefrom  → Owner {user_id}  |  Target admin: {target_id}  |  Waiting for numbers...")

    await update.message.reply_text(
        f"🗑️ Delete mode — target admin: {target_id}\n\nSend the 4-digit numbers to delete.",
        reply_markup=get_keyboard(user_id)
    )

# =========================================================
# REQUEST ACCESS
# =========================================================

async def request_access_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user    = update.effective_user
    user_id = user.id

    if is_admin(user_id):
        await update.message.reply_text("✅ You already have access.", reply_markup=get_keyboard(user_id))
        return

    if has_pending_request(user_id):
        log.info(f"  /request_access  → User {user_id}  |  Already pending")
        await update.message.reply_text("⏳ Your request is already pending.\nPlease wait for the owner to approve it.")
        return

    full_name = f"{user.first_name or ''} {user.last_name or ''}".strip()
    username  = f"@{user.username}" if user.username else "no username"
    add_request(user_id, username, full_name)

    await update.message.reply_text(
        "✅ Access request sent!\n\n"
        "The bot owner has been notified.\n"
        "You'll receive a message once your request is reviewed."
    )

    await context.bot.send_message(
        chat_id=OWNER_ID,
        text=(
            "🔔 New Access Request\n\n"
            f"👤 Name: {full_name}\n"
            f"🔖 Username: {username}\n"
            f"🆔 User ID: {user_id}\n"
            f"🕐 Time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n"
            f"To approve: /approve {user_id}\n"
            f"To deny:    /deny {user_id}"
        )
    )

# =========================================================
# APPROVE
# =========================================================

async def approve_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    log.info(f"[CMD] /approve — user={user_id} args={context.args}")

    if not is_owner(user_id):
        await deny(update)
        return

    if not context.args:
        await update.message.reply_text("Usage: /approve <user_id>", reply_markup=get_keyboard(user_id))
        return

    try:
        target_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ Invalid user ID.", reply_markup=get_keyboard(user_id))
        return

    if is_admin(target_id):
        log.info(f"[CMD] /approve — user {target_id} already has access")
        await update.message.reply_text(f"⚠️ User {target_id} already has access.", reply_markup=get_keyboard(user_id))
        return

    add_admin(target_id)
    update_request_status(target_id, "approved")
    log.info(f"  /approve  → Owner approved User {target_id}")

    await update.message.reply_text(
        f"✅ Access approved for user {target_id}.\nThey have been added as admin.",
        reply_markup=get_keyboard(user_id)
    )

    try:
        await context.bot.send_message(
            chat_id=target_id,
            text="✅ Access Approved!\n\nWelcome to Data List.\nSend /start to open the menu."
        )
    except Exception as e:
        log.warning(f"  /approve  → Could not notify user {target_id}: {e}")

# =========================================================
# DENY
# =========================================================

async def deny_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    log.info(f"[CMD] /deny — user={user_id} args={context.args}")

    if not is_owner(user_id):
        await deny(update)
        return

    if not context.args:
        await update.message.reply_text("Usage: /deny <user_id>", reply_markup=get_keyboard(user_id))
        return

    try:
        target_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("❌ Invalid user ID.", reply_markup=get_keyboard(user_id))
        return

    update_request_status(target_id, "denied")
    log.info(f"  /deny  → Owner denied User {target_id}")

    await update.message.reply_text(f"❌ Access denied for user {target_id}.", reply_markup=get_keyboard(user_id))

    try:
        await context.bot.send_message(
            chat_id=target_id,
            text=(
                "❌ Access Denied.\n\n"
                "Your request was not approved by the owner.\n"
                "Contact the owner directly if you think this is a mistake."
            )
        )
    except Exception as e:
        log.warning(f"  /deny  → Could not notify user {target_id}: {e}")

# =========================================================
# REQUESTS / APPROVED / DENIED LIST COMMANDS
# =========================================================

async def requests_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    if not is_owner(user_id):
        await deny(update)
        return

    rows = get_requests_by_status("pending")
    log.info(f"  /requests  → Owner {user_id}  |  {len(rows)} pending")
    if not rows:
        await update.message.reply_text("📭 No pending access requests.", reply_markup=get_keyboard(user_id))
        return

    lines = [f"⏳ Pending Requests ({len(rows)}):\n"]
    for req_id, username, full_name, requested_at in rows:
        lines.append(
            f"• {full_name} ({username})\n"
            f"  ID: {req_id} | {requested_at}\n"
            f"  /approve {req_id}  |  /deny {req_id}"
        )
    await update.message.reply_text("\n".join(lines), reply_markup=get_keyboard(user_id))


async def approved_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    if not is_owner(user_id):
        await deny(update)
        return

    rows = get_requests_by_status("approved")
    log.info(f"  /approved  → Owner {user_id}  |  {len(rows)} approved")
    if not rows:
        await update.message.reply_text("📭 No approved requests on record.", reply_markup=get_keyboard(user_id))
        return

    lines = [f"✅ Approved Requests ({len(rows)}):\n"]
    for req_id, username, full_name, requested_at in rows:
        lines.append(f"• {full_name} ({username})\n  ID: {req_id} | {requested_at}")
    await update.message.reply_text("\n".join(lines), reply_markup=get_keyboard(user_id))


async def denied_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id

    if not is_owner(user_id):
        await deny(update)
        return

    rows = get_requests_by_status("denied")
    log.info(f"  /denied  → Owner {user_id}  |  {len(rows)} denied")
    if not rows:
        await update.message.reply_text("📭 No denied requests on record.", reply_markup=get_keyboard(user_id))
        return

    lines = [f"❌ Denied Requests ({len(rows)}):\n"]
    for req_id, username, full_name, requested_at in rows:
        lines.append(f"• {full_name} ({username})\n  ID: {req_id} | {requested_at}")
    await update.message.reply_text("\n".join(lines), reply_markup=get_keyboard(user_id))

# =========================================================
# MESSAGE HANDLER (Save & Check)
# =========================================================

async def save_numbers_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user    = update.effective_user
    user_id = user.id

    if not is_admin(user_id):
        await deny(update)
        return

    if await check_maintenance(update):
        return

    effective_id = get_effective_user_id(user_id)
    ghost_indicator = f" 👻 [Admin {effective_id}]" if is_in_ghost_mode(user_id) else ""
    
    text  = update.message.text.strip()
    lines = text.splitlines()

    # --------------------------------------------------
    # ADD SESSION — mode selection & number saving
    # --------------------------------------------------
    if user_id in add_session:
        session = add_session[user_id]

        # ── Exit button ──────────────────────────────
        if text == "❌ Exit":
            del add_session[user_id]
            log.info(f"  Add session  → User {user_id}{ghost_indicator}  |  Exited")
            await update.message.reply_text(
                "✅ Exited add mode.",
                reply_markup=admin_keyboard if is_in_ghost_mode(user_id) else get_keyboard(user_id)
            )
            return

        # ── Change Mode button ───────────────────────
        if text == "🔄 Change Mode":
            session["state"] = "selecting_mode"
            session["mode"]  = None
            log.info(f"  Add session  → User {user_id}{ghost_indicator}  |  Changing mode")
            await update.message.reply_text(
                "Select the mode to save numbers in:",
                reply_markup=mode_select_keyboard
            )
            return

        # ── Mode selection ───────────────────────────
        if session["state"] == "selecting_mode":
            if text == "🏦 SBI":
                chosen = "sbi"
            elif text == "🏦 UGB":
                chosen = "ugb"
            else:
                await update.message.reply_text(
                    "Please select a mode using the buttons below:",
                    reply_markup=mode_select_keyboard
                )
                return

            session["state"] = "adding"
            session["mode"]  = chosen
            set_save_mode(effective_id, chosen)
            count = get_count(effective_id, chosen)
            log.info(f"  Add session  → User {user_id}{ghost_indicator}  |  Mode selected: {chosen.upper()}  |  Current total: {count}")

            await update.message.reply_text(
                f"🏦 {chosen.upper()} mode selected.{ghost_indicator}\n\n"
                f"Current {chosen.upper()} total: {count}\n\n"
                "Send your 4-digit numbers now.\n"
                "Use the buttons below to change mode or exit.",
                reply_markup=add_session_keyboard
            )
            return

        # ── Saving numbers in active add session ─────
        if session["state"] == "adding":
            mode = session["mode"]
            saved, duplicates, invalid = [], [], []
            unique_input = set()

            for line in lines:
                number = line.strip()
                if not (number.isdigit() and len(number) == 4):
                    invalid.append(number)
                    continue
                if number in unique_input:
                    duplicates.append(number)
                    continue
                unique_input.add(number)

                if number_exists(number, effective_id, mode):
                    duplicates.append(number)
                    continue

                save_number(number, effective_id, mode)
                saved.append(number)

            total_after = get_count(effective_id, mode)
            log.info(f"  User {user_id}{ghost_indicator} [{mode.upper()}] added {len(saved)} number(s)  |  Duplicates: {len(duplicates)}  |  Invalid: {len(invalid)}  |  Total: {total_after}")

            if saved:
                out_file = auto_export_user(effective_id, mode)
                await push_to_channel(context.bot, effective_id, mode, out_file, total_after)

            response = []
            if saved:
                response.append(f"✅ Saved {len(saved)} → {mode.upper()}  |  Total: {total_after}\n\n" + "\n".join(saved))
            if duplicates:
                response.append(f"\n⚠️ Duplicate skipped ({len(duplicates)})\n\n" + "\n".join(duplicates))
            if invalid:
                response.append(f"\n❌ Invalid ({len(invalid)})\n\n" + "\n".join(invalid))
            if not response:
                response.append("Nothing to save.")

            await update.message.reply_text(
                "\n".join(response),
                reply_markup=add_session_keyboard
            )
            return

    # --------------------------------------------------
    # OWNER MODIFY MODE
    # --------------------------------------------------
    if is_owner(user_id) and user_id in owner_modify_mode:
        mode      = owner_modify_mode.pop(user_id)
        action    = mode["action"]
        target_id = mode["target"]

        done, skipped, invalid = [], [], []
        unique_input = set()

        for line in lines:
            number = line.strip()
            if not (number.isdigit() and len(number) == 4):
                invalid.append(number)
                continue
            if number in unique_input:
                skipped.append(number)
                continue
            unique_input.add(number)

            if action == "add":
                if number_exists(number, target_id, "sbi"):
                    skipped.append(number)
                else:
                    save_number(number, target_id, "sbi")
                    done.append(number)
            else:
                if delete_number(number, target_id, "sbi"):
                    done.append(number)
                else:
                    skipped.append(number)

        verb       = "Added" if action == "add" else "Deleted"
        skip_label = "Already exists" if action == "add" else "Not found"
        total_after = get_count(target_id, "sbi")
        log.info(f"  Owner {user_id} {verb.lower()} {len(done)} number(s) for admin {target_id}  |  Skipped: {len(skipped)}  |  Admin total: {total_after}")

        if done:
            out_file = auto_export_user(target_id, "sbi")
            await push_to_channel(context.bot, target_id, "sbi", out_file, total_after)

        response = []
        if done:
            response.append(f"✅ {verb} ({len(done)}) in admin {target_id}\n\n" + "\n".join(done))
        if skipped:
            response.append(f"\n⚠️ {skip_label} ({len(skipped)})\n\n" + "\n".join(skipped))
        if invalid:
            response.append(f"\n❌ Invalid ({len(invalid)})\n\n" + "\n".join(invalid))
        if not response:
            response.append("Nothing to process.")

        await update.message.reply_text("\n".join(response), reply_markup=get_keyboard(user_id))
        return

    # --------------------------------------------------
    # CHECK MODE — searches across all modes
    # --------------------------------------------------
    if user_id in check_mode_users:
        check_mode_users.remove(user_id)

        # found_in: number -> list of modes it was found in
        found_in   = {}
        not_found  = []
        invalid    = []
        unique_input = set()

        for line in lines:
            number = line.strip()
            if not (number.isdigit() and len(number) == 4):
                invalid.append(number)
                continue
            if number in unique_input:
                continue
            unique_input.add(number)

            modes_found = []
            for mode in ("sbi", "ugb"):
                if number_exists(number, effective_id, mode):
                    modes_found.append(mode.upper())

            if modes_found:
                found_in[number] = modes_found
            else:
                not_found.append(number)

        log.info(f"  User {user_id}{ghost_indicator} checked {len(unique_input)} number(s)  |  Found: {len(found_in)}  |  Not found: {len(not_found)}")

        response = []
        if found_in:
            lines_found = [f"{num}  [{', '.join(modes)}]" for num, modes in found_in.items()]
            response.append(f"✅ Found ({len(found_in)})\n\n" + "\n".join(lines_found))
        if not_found:
            response.append(f"\n❌ Not Found ({len(not_found)})\n\n" + "\n".join(not_found))
        if invalid:
            response.append(f"\n⚠️ Invalid ({len(invalid)})\n\n" + "\n".join(invalid))
        if not response:
            response.append("Nothing checked.")

        await update.message.reply_text("\n".join(response), reply_markup=admin_keyboard if is_in_ghost_mode(user_id) else get_keyboard(user_id))
        return

    # --------------------------------------------------
    # SAVE MODE — saves to active mode's DB
    # --------------------------------------------------
    mode = get_save_mode(effective_id)
    saved, duplicates, invalid = [], [], []
    unique_input = set()

    for line in lines:
        number = line.strip()
        if not (number.isdigit() and len(number) == 4):
            invalid.append(number)
            continue
        if number in unique_input:
            duplicates.append(number)
            continue
        unique_input.add(number)

        if number_exists(number, effective_id, mode):
            duplicates.append(number)
            continue

        save_number(number, effective_id, mode)
        saved.append(number)

    total_after = get_count(effective_id, mode)
    mode_label  = mode.upper()
    log.info(f"  User {user_id}{ghost_indicator} [{mode_label}] added {len(saved)} number(s)  |  Duplicates: {len(duplicates)}  |  Invalid: {len(invalid)}  |  Total: {total_after}")

    if saved:
        out_file = auto_export_user(effective_id, mode)
        await push_to_channel(context.bot, effective_id, mode, out_file, total_after)

    response = []
    if saved:
        response.append(f"✅ Saved {len(saved)} number(s) → {mode_label}\n\n" + "\n".join(saved))
    if duplicates:
        response.append(f"\n⚠️ Duplicate skipped ({len(duplicates)})\n\n" + "\n".join(duplicates))
    if invalid:
        response.append(f"\n❌ Invalid input ({len(invalid)})\n\n" + "\n".join(invalid))
    if not response:
        response.append("Nothing to save.")

    await update.message.reply_text("\n".join(response), reply_markup=admin_keyboard if is_in_ghost_mode(user_id) else get_keyboard(user_id))

# =========================================================
# GRACEFUL SHUTDOWN & STARTUP HANDLERS
# =========================================================

async def notify_all_admins(app, message: str):
    """Send a message to all admins except owner."""
    admins = list_admins()
    notified = 0
    for admin_id, _ in admins:
        if admin_id == OWNER_ID:
            continue
        try:
            await app.bot.send_message(chat_id=admin_id, text=message)
            notified += 1
        except Exception as e:
            log.warning(f"  Notify failed for admin {admin_id}: {e}")
    return notified


async def handle_shutdown(app):
    """Called on Ctrl+C / SIGINT / SIGTERM."""
    log.info("  Shutdown signal received — notifying all admins...")
    
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    message = (
        "🔧 Bot Maintenance\n\n"
        "The bot is going offline for maintenance.\n"
        "You'll be notified when it's back online.\n\n"
        f"⏰ Time: {timestamp}"
    )
    
    notified = await notify_all_admins(app, message)
    log.info(f"  Shutdown notification sent to {notified} admin(s)")
    
    # Create flag file to remember this was a graceful shutdown
    with open(SHUTDOWN_FLAG, "w") as f:
        f.write(timestamp)
    
    log.info("  Graceful shutdown complete")


async def check_startup_notification(app):
    """Called on startup — send 'back online' if previous shutdown was graceful."""
    if not os.path.exists(SHUTDOWN_FLAG):
        return
    
    log.info("  Graceful shutdown flag detected — sending 'back online' notification...")
    
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    message = (
        "✅ Bot Back Online\n\n"
        "Maintenance is complete.\n"
        "The bot is now ready to use.\n\n"
        f"⏰ Time: {timestamp}"
    )
    
    notified = await notify_all_admins(app, message)
    log.info(f"  Back online notification sent to {notified} admin(s)")
    
    # Remove flag file
    os.remove(SHUTDOWN_FLAG)
    log.info("  Startup notification complete")


# =========================================================
# MAIN
# =========================================================

def main():
    app = ApplicationBuilder().token(BOT_TOKEN).build()
    
    # Register startup notification check
    async def post_init_wrapper(application):
        await set_commands(application)
        await check_startup_notification(application)
    
    app.post_init = post_init_wrapper

    app.add_handler(CommandHandler("start",          start_command))
    app.add_handler(CommandHandler("count",          count_command))
    app.add_handler(CommandHandler("check",          check_command))
    app.add_handler(CommandHandler("add",            add_command))
    app.add_handler(CommandHandler("list",           list_command))
    app.add_handler(CommandHandler("export",         export_command))
    app.add_handler(CommandHandler("backup",         backup_command))
    app.add_handler(CommandHandler("addadmin",       addadmin_command))
    app.add_handler(CommandHandler("removeadmin",    removeadmin_command))
    app.add_handler(CommandHandler("listadmins",     listadmins_command))
    app.add_handler(CommandHandler("viewadmin",      viewadmin_command))
    app.add_handler(CommandHandler("addto",          addto_command))
    app.add_handler(CommandHandler("deletefrom",     deletefrom_command))
    app.add_handler(CommandHandler("request_access", request_access_command))
    app.add_handler(CommandHandler("approve",        approve_command))
    app.add_handler(CommandHandler("deny",           deny_command))
    app.add_handler(CommandHandler("requests",       requests_command))
    app.add_handler(CommandHandler("approved",       approved_command))
    app.add_handler(CommandHandler("denied",         denied_command))
    app.add_handler(CommandHandler("maintenance",    maintenance_command))
    app.add_handler(CommandHandler("ghost",          ghost_command))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, save_numbers_handler))

    # Register shutdown handler - use post_stop (before connection closes) not post_shutdown (after)
    async def on_stop(application):
        await handle_shutdown(application)
    
    app.post_stop = on_stop

    log.info("  Polling started — waiting for messages...")
    app.run_polling()

# =========================================================
# ENTRY POINT
# =========================================================

if __name__ == "__main__":
    main()

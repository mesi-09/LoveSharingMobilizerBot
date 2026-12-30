
import logging
import os
import re
import sqlite3
from datetime import datetime

from dotenv import load_dotenv

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)

from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    ConversationHandler,
    MessageHandler,
    ContextTypes,
    filters,
)


# ==================================================
# 1. CONFIGURATION
# ==================================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATABASE = os.path.join(BASE_DIR, "applications.db")

load_dotenv(
    os.path.join(BASE_DIR, ".env"),
    override=True
)

BOT_TOKEN = os.getenv("BOT_TOKEN")


logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)

# Prevent Telegram request URLs containing tokens
# from appearing in HTTP logs.
logging.getLogger("httpx").setLevel(logging.WARNING)

logger = logging.getLogger(__name__)


# ==================================================
# 2. CONVERSATION STATES
# ==================================================

SELECTING_CATEGORIES = 1
SELECTING_CONTACT_METHOD = 2
WRITING_PHONE = 3
WRITING_ADDRESS = 4
WRITING_DESCRIPTION = 5
# ADMIN CONVERSATION STATES

ADMIN_MENU = 10
ADMIN_WAIT_ADD_ID = 11
ADMIN_WAIT_REMOVE_ID = 12
ADMIN_WAIT_DEPUTY_ID = 13
ADMIN_WAIT_TRANSFER_ID = 14
ADMIN_CONFIRM_REMOVE = 15
ADMIN_CONFIRM_DEPUTY = 16
ADMIN_CONFIRM_TRANSFER = 17
APP_HANDOVER_SELECT_ADMIN = 18
APP_HANDOVER_ENTER_REASON = 19
APP_REJECTION_ENTER_REASON = 20


# ==================================================
# 3. ASSISTANCE CATEGORIES
# ==================================================

MATERIAL_CATEGORIES = {
    "sanitary": "🩹 Sanitary napkins",
    "clothes": "👕 Clothes",
    "bible": "📖 Bible",
    "soap": "\U0001F9FC Soap",
    "toothbrush": "🪥 Toothbrush and toothpaste",
}

SUPPORT_CATEGORY = {
    "support": "❤️ Permanent or Temporary Support",
}

ALL_CATEGORIES = {
    **MATERIAL_CATEGORIES,
    **SUPPORT_CATEGORY,
}


# ==================================================
# 4. DATABASE INITIALIZATION
# ==================================================

def initialize_database():

    connection = sqlite3.connect(DATABASE)
    cursor = connection.cursor()

    # Existing applications table - preserve all requests.
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS applications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            case_number TEXT,
            chat_id INTEGER NOT NULL,
            categories TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            status TEXT DEFAULT 'Pending',
            created_at TEXT NOT NULL,
            phone TEXT,
            address TEXT
        )
    """)

    columns = [
        column[1]
        for column in cursor.execute(
            "PRAGMA table_info(applications)"
        ).fetchall()
    ]

    if "phone" not in columns:
        cursor.execute(
            "ALTER TABLE applications ADD COLUMN phone TEXT"
        )

    if "telegram_username" not in columns:
        cursor.execute(
            "ALTER TABLE applications ADD COLUMN telegram_username TEXT"
        )

    if "address" not in columns:
        cursor.execute(
            "ALTER TABLE applications ADD COLUMN address TEXT"
        )
            # Permanent application action history.
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS application_actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            application_id INTEGER NOT NULL,
            actor_id INTEGER NOT NULL,
            action TEXT NOT NULL,
            previous_admin_id INTEGER,
            new_admin_id INTEGER,
            reason TEXT,
            created_at TEXT NOT NULL
        )
    """)

    # Administrator accounts.
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS admins (
            user_id INTEGER PRIMARY KEY,
            role TEXT NOT NULL,
            added_by INTEGER,
            added_at TEXT NOT NULL,
            is_active INTEGER DEFAULT 1
        )
    """)

    # Administrator activity history.
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS admin_activity (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            actor_id INTEGER NOT NULL,
            action TEXT NOT NULL,
            target_id INTEGER,
            details TEXT,
            created_at TEXT NOT NULL
        )
    """)

    # Main Admin transfer requests.
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS admin_transfers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            current_admin_id INTEGER NOT NULL,
            new_admin_id INTEGER NOT NULL,
            status TEXT DEFAULT 'Pending',
            created_at TEXT NOT NULL,
            completed_at TEXT
        )
    """)

    # Deputy Main Admin takeover requests.
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS admin_takeovers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            deputy_id INTEGER NOT NULL,
            current_admin_id INTEGER NOT NULL,
            status TEXT DEFAULT 'Pending',
            created_at TEXT NOT NULL,
            completed_at TEXT
        )
    """)
        # Application responsibility tracking columns.
    application_columns = [
        column[1]
        for column in cursor.execute(
            "PRAGMA table_info(applications)"
        ).fetchall()
    ]

    if "assigned_admin_id" not in application_columns:
        cursor.execute("""
            ALTER TABLE applications
            ADD COLUMN assigned_admin_id INTEGER
        """)

    if "pending_handover_to" not in application_columns:
        cursor.execute("""
            ALTER TABLE applications
            ADD COLUMN pending_handover_to INTEGER
        """)

    if "pending_handover_reason" not in application_columns:
        cursor.execute("""
            ALTER TABLE applications
            ADD COLUMN pending_handover_reason TEXT
        """)


        # Register the initial Main Admin from .env.
    main_admin_id = os.getenv("MAIN_ADMIN_ID")

    if main_admin_id and main_admin_id.isdigit():

        cursor.execute("""
            INSERT OR IGNORE INTO admins (
                user_id,
                role,
                added_by,
                added_at,
                is_active
            )
            VALUES (?, ?, ?, ?, ?)
        """, (
            int(main_admin_id),
            "main_admin",
            int(main_admin_id),
            datetime.now().isoformat(timespec="seconds"),
            1
        ))

    connection.commit()
    connection.close()

    logger.info("Database initialized successfully.")


# ==================================================
# 5. SAVE APPLICATION
# ==================================================

def save_application(
    chat_id,
    categories,
    description="",
    phone=None,
    address=None,
    telegram_username=None,
):

    connection = sqlite3.connect(DATABASE)
    cursor = connection.cursor()

    # Preserve the original category order.
    category_text = ", ".join(
        ALL_CATEGORIES[key]
        for key in ALL_CATEGORIES
        if key in categories
    )

    cursor.execute("""
        INSERT INTO applications (
            chat_id,
            categories,
            description,
            status,
            created_at,
            phone,
            address,
            telegram_username
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        chat_id,
        category_text,
        description,
        "Pending",
        datetime.now().isoformat(timespec="seconds"),
        phone,
        address,
        telegram_username,
    ))

    application_id = cursor.lastrowid

    case_number = (
        f"LSM-{datetime.now().year}-{application_id:04d}"
    )

    cursor.execute("""
        UPDATE applications
        SET case_number = ?
        WHERE id = ?
    """, (
        case_number,
        application_id,
    ))

    connection.commit()
    connection.close()

    return case_number, application_id


# ==================================================
# ADMIN ROLE AND PERMISSION FUNCTIONS
# ==================================================

def get_admin(user_id):

    connection = sqlite3.connect(DATABASE)
    cursor = connection.cursor()

    cursor.execute("""
        SELECT role
        FROM admins
        WHERE user_id = ? AND is_active = 1
    """, (user_id,))

    result = cursor.fetchone()

    connection.close()

    return result[0] if result else None


def is_main_admin(user_id):
    return get_admin(user_id) == "main_admin"


def is_deputy_admin(user_id):
    return get_admin(user_id) == "deputy_main_admin"


def is_regular_admin(user_id):
    return get_admin(user_id) == "regular_admin"


def is_authorized_admin(user_id):
    return get_admin(user_id) is not None

def record_application_action(
    application_id,
    actor_id,
    action,
    previous_admin_id=None,
    new_admin_id=None,
    reason=None
):
    with sqlite3.connect(DATABASE) as connection:
        cursor = connection.cursor()

        cursor.execute("""
            INSERT INTO application_actions (
                application_id,
                actor_id,
                action,
                previous_admin_id,
                new_admin_id,
                reason,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            application_id,
            actor_id,
            action,
            previous_admin_id,
            new_admin_id,
            reason,
            datetime.now().isoformat(timespec="seconds")
        ))

        connection.commit()

async def claim_application_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    user_id = query.from_user.id

    if not is_authorized_admin(user_id):
        await query.answer("Access denied.", show_alert=True)
        return

    application_id = int(query.data.split(":")[2])

    try:
        with sqlite3.connect(DATABASE) as connection:
            cursor = connection.cursor()

            cursor.execute("BEGIN IMMEDIATE")

            cursor.execute("""
                SELECT case_number
                FROM applications
                WHERE id = ?
                  AND status = 'Pending'
                  AND assigned_admin_id IS NULL
                  AND pending_handover_to IS NULL
            """, (application_id,))

            request = cursor.fetchone()

            if not request:
                await query.answer(
                    "This application is already assigned, "
                    "or it is no longer available to claim.",
                    show_alert=True
                )
                return

            cursor.execute("""
                UPDATE applications
                SET assigned_admin_id = ?
                WHERE id = ?
                  AND status = 'Pending'
                  AND assigned_admin_id IS NULL
                  AND pending_handover_to IS NULL
            """, (user_id, application_id))

            if cursor.rowcount != 1:
                raise RuntimeError(
                    "Application claim could not be completed."
                )

            cursor.execute("""
                INSERT INTO application_actions (
                    application_id,
                    actor_id,
                    action,
                    previous_admin_id,
                    new_admin_id,
                    reason,
                    created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                application_id,
                user_id,
                "assigned",
                None,
                user_id,
                None,
                datetime.now().isoformat(timespec="seconds")
            ))

    except Exception:
        logger.exception(
            "Could not claim application %s",
            application_id
        )

        await query.answer(
            "An error occurred while claiming this application.",
            show_alert=True
        )
        return

    record_admin_activity(
        user_id,
        "claimed_application",
        target_id=application_id
    )

    await query.answer("Application claimed successfully.")

    await query.message.reply_text(
        f"Application #{application_id} "
        "has been assigned to you."
    )

async def approve_application_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    user_id = query.from_user.id

    if not is_authorized_admin(user_id):
        await query.answer("Access denied.", show_alert=True)
        return

    application_id = int(query.data.split(":")[2])

    try:
        with sqlite3.connect(DATABASE) as connection:
            cursor = connection.cursor()

            cursor.execute("BEGIN IMMEDIATE")

            cursor.execute("""
                SELECT chat_id
                FROM applications
                WHERE id = ?
                  AND assigned_admin_id = ?
                  AND status = 'Pending'
                  AND pending_handover_to IS NULL
            """, (application_id, user_id))

            request = cursor.fetchone()

            if not request:
                await query.answer(
                    "You cannot approve this application. "
                    "Check its status and responsibility.",
                    show_alert=True
                )
                return

            applicant_chat_id = request[0]

            cursor.execute("""
                UPDATE applications
                SET status = 'Approved'
                WHERE id = ?
                  AND assigned_admin_id = ?
                  AND status = 'Pending'
                  AND pending_handover_to IS NULL
            """, (application_id, user_id))

            if cursor.rowcount != 1:
                await query.answer(
                    "The application could not be approved.",
                    show_alert=True
                )
                return

            cursor.execute("""
                INSERT INTO application_actions (
                    application_id,
                    actor_id,
                    action,
                    previous_admin_id,
                    new_admin_id,
                    reason,
                    created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                application_id,
                user_id,
                "approved",
                user_id,
                user_id,
                None,
                datetime.now().isoformat(timespec="seconds")
            ))

    except Exception:
        logger.exception("Application approval failed.")
        await query.answer(
            "An error occurred. Please try again.",
            show_alert=True
        )
        return

    record_admin_activity(
        user_id,
        "approved_application",
        target_id=application_id
    )

    await query.answer("Application approved.")

    await query.message.reply_text(
        f"Application #{application_id} has been approved successfully."
    )

    try:
        await context.bot.send_message(
            chat_id=applicant_chat_id,
            text=(
                f"Your application #{application_id} "
                "has been approved.\n\n"
                "Thank you for contacting Love Sharing Mobilizer."
            )
        )
    except Exception:
        logger.exception(
            "Could not notify applicant for application %s.",
            application_id
        )


async def reject_application_start(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    user_id = query.from_user.id
    application_id = int(query.data.split(":")[2])

    if not is_authorized_admin(user_id):
        await query.answer("Access denied.", show_alert=True)
        return ConversationHandler.END

    with sqlite3.connect(DATABASE) as connection:
        cursor = connection.cursor()

        cursor.execute("""
            SELECT assigned_admin_id, status, pending_handover_to
            FROM applications
            WHERE id = ?
        """, (application_id,))

        request = cursor.fetchone()

    if not request:
        await query.answer("Application not found.", show_alert=True)
        return ConversationHandler.END

    assigned_admin_id, status, pending_handover_to = request

    if (
        assigned_admin_id != user_id
        or status != "Pending"
        or pending_handover_to is not None
    ):
        await query.answer(
            "You cannot reject this application. Check its responsibility and status.",
            show_alert=True
        )
        return ConversationHandler.END

    context.user_data["rejection_application_id"] = application_id

    await query.answer()
    await query.message.reply_text(
        f"You are rejecting application #{application_id}.\n\n"
        "Please enter the reason for rejection:"
    )

    return APP_REJECTION_ENTER_REASON

async def receive_application_rejection_reason(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    user_id = update.effective_user.id
    reason = (update.message.text or "").strip()

    if not is_authorized_admin(user_id):
        await update.message.reply_text("Access denied.")
        return ConversationHandler.END

    if not reason:
        await update.message.reply_text(
            "Please enter a reason for rejection."
        )
        return APP_REJECTION_ENTER_REASON

    if len(reason) > 500:
        await update.message.reply_text(
            "The reason must not exceed 500 characters. Please try again."
        )
        return APP_REJECTION_ENTER_REASON

    application_id = context.user_data.get(
        "rejection_application_id"
    )

    if not application_id:
        await update.message.reply_text(
            "Rejection information was not found. Please start again."
        )
        return ConversationHandler.END

    try:
        with sqlite3.connect(DATABASE) as connection:
            cursor = connection.cursor()

            # Lock the database for this transaction.
            cursor.execute("BEGIN IMMEDIATE")

            cursor.execute("""
                SELECT chat_id
                FROM applications
                WHERE id = ?
                  AND assigned_admin_id = ?
                  AND status = 'Pending'
                  AND pending_handover_to IS NULL
            """, (application_id, user_id))

            request = cursor.fetchone()

            if not request:
                connection.rollback()

                await update.message.reply_text(
                    "You cannot reject this application now. "
                    "Its status or responsibility may have changed."
                )

                context.user_data.pop(
                    "rejection_application_id", None
                )
                return ConversationHandler.END

            applicant_chat_id = request[0]

            cursor.execute("""
                UPDATE applications
                SET status = 'Rejected'
                WHERE id = ?
                  AND assigned_admin_id = ?
                  AND status = 'Pending'
                  AND pending_handover_to IS NULL
            """, (application_id, user_id))

            if cursor.rowcount != 1:
                raise RuntimeError(
                    "Application rejection update failed."
                )

            cursor.execute("""
                INSERT INTO application_actions (
                    application_id,
                    actor_id,
                    action,
                    previous_admin_id,
                    new_admin_id,
                    reason,
                    created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                application_id,
                user_id,
                "rejected",
                user_id,
                user_id,
                reason,
                datetime.now().isoformat(timespec="seconds")
            ))

        # The application status and action history are now committed.

    except Exception:
        logger.exception(
            "Could not reject application %s",
            application_id
        )

        await update.message.reply_text(
            "An error occurred while rejecting the application. "
            "No rejection was completed. Please try again."
        )
        return ConversationHandler.END

    record_admin_activity(
        user_id,
        "rejected_application",
        target_id=application_id,
        details=f"Rejection reason: {reason}"
    )

    context.user_data.pop(
        "rejection_application_id", None
    )

    await update.message.reply_text(
        f"Application #{application_id} has been rejected.\n\n"
        f"Reason: {reason}"
    )

    try:
        await context.bot.send_message(
            chat_id=applicant_chat_id,
            text=(
                f"Your application #{application_id} has been rejected.\n\n"
                f"Reason: {reason}"
            )
        )
    except Exception as error:
        logger.exception(
            "Could not notify applicant for application %s: %s",
            application_id,
            error
        )

    return ConversationHandler.END

def record_admin_activity(
    actor_id,
    action,
    target_id=None,
    details=""
):

    connection = sqlite3.connect(DATABASE)
    cursor = connection.cursor()

    cursor.execute("""
        INSERT INTO admin_activity (
            actor_id,
            action,
            target_id,
            details,
            created_at
        )
        VALUES (?, ?, ?, ?, ?)
    """, (
        actor_id,
        action,
        target_id,
        details,
        datetime.now().isoformat(timespec="seconds")
    ))

    connection.commit()
    connection.close()

def create_main_admin_transfer(actor_id, target_admin_id):

    if not is_main_admin(actor_id):
        return False, "Only the Main Admin can initiate a transfer."

    if actor_id == target_admin_id:
        return False, "You cannot transfer the role to yourself."

    connection = sqlite3.connect(DATABASE)
    cursor = connection.cursor()

    # Verify that the selected person is an active Deputy.
    cursor.execute("""
        SELECT role, is_active
        FROM admins
        WHERE user_id = ?
    """, (target_admin_id,))

    target = cursor.fetchone()

    if not target or target[1] != 1:
        connection.close()
        return False, "The selected administrator is not active."

    if target[0] != "deputy_main_admin":
        connection.close()
        return False, "Only the active Deputy Main Admin can receive the transfer."

    # Prevent multiple pending transfer requests.
    cursor.execute("""
        SELECT id
        FROM admin_transfers
        WHERE status = 'Pending'
        LIMIT 1
    """)

    pending = cursor.fetchone()

    if pending:
        connection.close()
        return False, "There is already a pending Main Admin transfer."

    # Create the transfer request.
    cursor.execute("""
        INSERT INTO admin_transfers (
            current_admin_id,
            new_admin_id,
            status,
            created_at
        )
        VALUES (?, ?, 'Pending', ?)
    """, (
        actor_id,
        target_admin_id,
        datetime.now().isoformat(timespec="seconds")
    ))

    connection.commit()
    connection.close()

    record_admin_activity(
        actor_id,
        "requested_main_admin_transfer",
        target_admin_id
    )

    return True, "Transfer request created successfully."

async def propose_application_handover(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    user_id = query.from_user.id

    if not is_authorized_admin(user_id):
        await query.answer("Access denied.", show_alert=True)
        return ConversationHandler.END

    application_id = int(query.data.split(":")[2])

    with sqlite3.connect(DATABASE) as connection:
        cursor = connection.cursor()

        cursor.execute("""
            SELECT assigned_admin_id, pending_handover_to
            FROM applications
            WHERE id = ?
        """, (application_id,))

        request = cursor.fetchone()

        if not request:
            await query.answer("Request not found.", show_alert=True)
            return ConversationHandler.END

        assigned_admin_id, pending_handover_to = request

        if assigned_admin_id != user_id:
            await query.answer(
                "Only the responsible admin can propose a handover.",
                show_alert=True
            )
            return ConversationHandler.END

        if pending_handover_to is not None:
            await query.answer(
                "A handover is already pending.",
                show_alert=True
            )
            return ConversationHandler.END

        cursor.execute("""
            SELECT user_id, role
            FROM admins
            WHERE is_active = 1
              AND user_id != ?
            ORDER BY user_id
        """, (user_id,))

        available_admins = cursor.fetchall()

    if not available_admins:
        await query.answer(
            "No other active administrators are available.",
            show_alert=True
        )
        return ConversationHandler.END

    keyboard = []

    for admin_id, role in available_admins:
        keyboard.append([
            InlineKeyboardButton(
                f"{admin_id} ({role.replace('_', ' ').title()})",
                callback_data=f"app:handover_to:{application_id}:{admin_id}"
            )
        ])

    await query.answer()

    await query.message.reply_text(
        f"🔄 HANDOVER REQUEST — Application #{application_id}\n\n"
        "Select the active administrator who should receive responsibility:",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )

    return APP_HANDOVER_SELECT_ADMIN


async def receive_handover_recipient(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    user_id = query.from_user.id

    if not is_authorized_admin(user_id):
        await query.answer("Access denied.", show_alert=True)
        return ConversationHandler.END

    parts = query.data.split(":")
    application_id = int(parts[2])
    target_admin_id = int(parts[3])

    with sqlite3.connect(DATABASE) as connection:
        cursor = connection.cursor()

        cursor.execute("""
            SELECT assigned_admin_id, pending_handover_to
            FROM applications
            WHERE id = ?
        """, (application_id,))

        request = cursor.fetchone()

        if not request:
            await query.answer("Request not found.", show_alert=True)
            return ConversationHandler.END

        assigned_admin_id, pending_handover_to = request

        if assigned_admin_id != user_id:
            await query.answer(
                "Only the responsible admin can propose a handover.",
                show_alert=True
            )
            return ConversationHandler.END

        if pending_handover_to is not None:
            await query.answer(
                "A handover is already pending.",
                show_alert=True
            )
            return ConversationHandler.END

        cursor.execute("""
            SELECT user_id
            FROM admins
            WHERE user_id = ?
              AND is_active = 1
        """, (target_admin_id,))

        recipient = cursor.fetchone()

    if not recipient or target_admin_id == user_id:
        await query.answer(
            "The selected administrator is not eligible.",
            show_alert=True
        )
        return ConversationHandler.END

    context.user_data["handover_application_id"] = application_id
    context.user_data["handover_target_admin_id"] = target_admin_id

    await query.answer()

    await query.message.reply_text(
        f"Selected administrator: {target_admin_id}\n\n"
        f"Application: #{application_id}\n\n"
        "Please enter the reason for transferring responsibility:"
    )

    return APP_HANDOVER_ENTER_REASON



async def receive_handover_reason(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    user_id = update.effective_user.id
    reason = (update.message.text or "").strip()

    if not is_authorized_admin(user_id):
        await update.message.reply_text("Access denied.")
        return ConversationHandler.END

    if not reason:
        await update.message.reply_text(
            "Please enter a reason for the handover."
        )
        return APP_HANDOVER_ENTER_REASON

    if len(reason) > 500:
        await update.message.reply_text(
            "The reason must not exceed 500 characters. Please try again."
        )
        return APP_HANDOVER_ENTER_REASON

    application_id = context.user_data.get(
        "handover_application_id"
    )
    target_admin_id = context.user_data.get(
        "handover_target_admin_id"
    )

    if not application_id or not target_admin_id:
        await update.message.reply_text(
            "Handover information was not found. Please start again."
        )
        return ConversationHandler.END

    with sqlite3.connect(DATABASE) as connection:
        cursor = connection.cursor()

        cursor.execute("""
            SELECT assigned_admin_id, pending_handover_to
            FROM applications
            WHERE id = ?
        """, (application_id,))

        request = cursor.fetchone()

        if (
            not request
            or request[0] != user_id
            or request[1] is not None
        ):
            await update.message.reply_text(
                "The request is no longer available for handover."
            )
            return ConversationHandler.END

        cursor.execute("""
            SELECT user_id
            FROM admins
            WHERE user_id = ?
              AND is_active = 1
        """, (target_admin_id,))

        if not cursor.fetchone():
            await update.message.reply_text(
                "The receiving administrator is no longer active."
            )
            return ConversationHandler.END

        cursor.execute("""
            UPDATE applications
            SET pending_handover_to = ?,
                pending_handover_reason = ?
            WHERE id = ?
              AND assigned_admin_id = ?
              AND pending_handover_to IS NULL
        """, (
            target_admin_id,
            reason,
            application_id,
            user_id
        ))

        if cursor.rowcount != 1:
            await update.message.reply_text(
                "The handover could not be created. Please try again."
            )
            return ConversationHandler.END

    record_application_action(
        application_id,
        user_id,
        "handover_proposed",
        previous_admin_id=user_id,
        new_admin_id=target_admin_id,
        reason=reason
    )

    record_admin_activity(
        user_id,
        "proposed_application_handover",
        target_id=application_id,
        details=f"Handover proposed to admin {target_admin_id}: {reason}"
    )

    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "✅ Accept Handover",
                callback_data=f"app:handover_accept:{application_id}"
            )
        ],
        [
            InlineKeyboardButton(
                "❌ Reject Handover",
                callback_data=f"app:handover_reject:{application_id}"
            )
        ]
    ])

    await context.bot.send_message(
        chat_id=target_admin_id,
        text=(
            f"🔄 APPLICATION HANDOVER REQUEST\n\n"
            f"Application ID: {application_id}\n"
            f"Current responsible admin: {user_id}\n"
            f"Proposed receiving admin: {target_admin_id}\n\n"
            f"Reason:\n{reason}\n\n"
            "Do you accept responsibility for this request?"
        ),
        reply_markup=keyboard
    )

    await update.message.reply_text(
        "✅ HANDOVER PROPOSAL CREATED\n\n"
        f"Application: #{application_id}\n"
        f"Receiving admin: {target_admin_id}\n\n"
        "The current responsibility has not changed. "
        "It will change only if the receiving admin accepts."
    )

    context.user_data.pop("handover_application_id", None)
    context.user_data.pop("handover_target_admin_id", None)

    return ConversationHandler.END

async def accept_application_handover(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    user_id = query.from_user.id

    if not is_authorized_admin(user_id):
        await query.answer("Access denied.", show_alert=True)
        return

    application_id = int(query.data.split(":")[2])

    with sqlite3.connect(DATABASE) as connection:
        cursor = connection.cursor()

        cursor.execute("""
            SELECT
                assigned_admin_id,
                pending_handover_to,
                pending_handover_reason
            FROM applications
            WHERE id = ?
        """, (application_id,))

        request = cursor.fetchone()

        if not request:
            await query.answer("Request not found.", show_alert=True)
            return

        old_admin_id, target_admin_id, reason = request

        if target_admin_id != user_id:
            await query.answer(
                "Only the selected receiving admin can accept this handover.",
                show_alert=True
            )
            return

        if old_admin_id is None:
            await query.answer(
                "The current responsibility could not be verified.",
                show_alert=True
            )
            return

        cursor.execute("""
            SELECT 1
            FROM admins
            WHERE user_id = ?
              AND is_active = 1
        """, (user_id,))

        if not cursor.fetchone():
            await query.answer(
                "You are no longer an active administrator.",
                show_alert=True
            )
            return

        cursor.execute("""
            UPDATE applications
            SET assigned_admin_id = ?,
                pending_handover_to = NULL,
                pending_handover_reason = NULL
            WHERE id = ?
              AND assigned_admin_id = ?
              AND pending_handover_to = ?
        """, (
            user_id,
            application_id,
            old_admin_id,
            user_id
        ))

        if cursor.rowcount != 1:
            await query.answer(
                "The handover has already changed or been cancelled.",
                show_alert=True
            )
            return

    record_application_action(
        application_id,
        user_id,
        "handover_accepted",
        previous_admin_id=old_admin_id,
        new_admin_id=user_id,
        reason=reason
    )

    record_admin_activity(
        user_id,
        "accepted_application_handover",
        target_id=application_id,
        details=f"Accepted responsibility from admin {old_admin_id}."
    )

    await query.answer("Handover accepted successfully.")

    await query.message.reply_text(
        "✅ HANDOVER ACCEPTED\n\n"
        f"Application: #{application_id}\n"
        f"You are now responsible for this request."
    )

    try:
        await context.bot.send_message(
            chat_id=old_admin_id,
            text=(
                "✅ APPLICATION HANDOVER ACCEPTED\n\n"
                f"Application: #{application_id}\n"
                f"New responsible admin: {user_id}\n"
                "Responsibility has been transferred successfully."
            )
        )
    except Exception:
        logger.exception(
            "Could not notify previous admin about accepted handover."
        )

async def reject_application_handover(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    user_id = query.from_user.id

    if not is_authorized_admin(user_id):
        await query.answer("Access denied.", show_alert=True)
        return

    application_id = int(query.data.split(":")[2])

    with sqlite3.connect(DATABASE) as connection:
        cursor = connection.cursor()

        cursor.execute("""
            SELECT
                assigned_admin_id,
                pending_handover_to,
                pending_handover_reason
            FROM applications
            WHERE id = ?
        """, (application_id,))

        request = cursor.fetchone()

        if not request:
            await query.answer(
                "Request not found.",
                show_alert=True
            )
            return

        old_admin_id, target_admin_id, reason = request

        if target_admin_id != user_id:
            await query.answer(
                "Only the selected receiving admin can reject this handover.",
                show_alert=True
            )
            return

        if old_admin_id is None:
            await query.answer(
                "The current responsible admin could not be verified.",
                show_alert=True
            )
            return

        cursor.execute("""
            UPDATE applications
            SET pending_handover_to = NULL,
                pending_handover_reason = NULL
            WHERE id = ?
              AND assigned_admin_id = ?
              AND pending_handover_to = ?
        """, (
            application_id,
            old_admin_id,
            user_id
        ))

        if cursor.rowcount != 1:
            await query.answer(
                "The handover has already changed or been cancelled.",
                show_alert=True
            )
            return

    record_application_action(
        application_id,
        user_id,
        "handover_rejected",
        previous_admin_id=old_admin_id,
        new_admin_id=old_admin_id,
        reason=reason
    )

    record_admin_activity(
        user_id,
        "rejected_application_handover",
        target_id=application_id,
        details=f"Rejected handover proposed by admin {old_admin_id}."
    )

    await query.answer("Handover rejected.")

    await query.message.reply_text(
        "❌ HANDOVER REJECTED\n\n"
        f"Application: #{application_id}\n"
        "The original administrator remains responsible."
    )

    try:
        await context.bot.send_message(
            chat_id=old_admin_id,
            text=(
                "❌ APPLICATION HANDOVER REJECTED\n\n"
                f"Application: #{application_id}\n"
                f"Your proposed receiving admin ({user_id}) rejected the handover.\n"
                "You remain responsible for this request."
            )
        )
    except Exception:
        logger.exception(
            "Could not notify original admin about rejected handover."
        )

async def cancel_application_handover(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    user_id = query.from_user.id

    if not is_authorized_admin(user_id):
        await query.answer("Access denied.", show_alert=True)
        return

    application_id = int(query.data.split(":")[2])

    with sqlite3.connect(DATABASE) as connection:
        cursor = connection.cursor()

        cursor.execute("""
            SELECT assigned_admin_id, pending_handover_to,
                   pending_handover_reason
            FROM applications
            WHERE id = ?
        """, (application_id,))

        request = cursor.fetchone()

        if not request:
            await query.answer(
                "Request not found.",
                show_alert=True
            )
            return

        old_admin_id, target_admin_id, reason = request

        if old_admin_id != user_id:
            await query.answer(
                "Only the responsible admin can cancel this handover.",
                show_alert=True
            )
            return

        if target_admin_id is None:
            await query.answer(
                "There is no pending handover to cancel.",
                show_alert=True
            )
            return

        cursor.execute("""
            UPDATE applications
            SET pending_handover_to = NULL,
                pending_handover_reason = NULL
            WHERE id = ?
              AND assigned_admin_id = ?
              AND pending_handover_to = ?
        """, (
            application_id,
            user_id,
            target_admin_id
        ))

        if cursor.rowcount != 1:
            await query.answer(
                "The handover has already changed.",
                show_alert=True
            )
            return

    record_application_action(
        application_id,
        user_id,
        "handover_cancelled",
        previous_admin_id=user_id,
        new_admin_id=user_id,
        reason=reason
    )

    record_admin_activity(
        user_id,
        "cancelled_application_handover",
        target_id=application_id,
        details=f"Cancelled proposed handover to admin {target_admin_id}."
    )

    await query.answer("Handover cancelled.")

    await query.message.reply_text(
        "✅ HANDOVER CANCELLED\n\n"
        f"Application: #{application_id}\n"
        "You remain responsible for this request."
    )

    try:
        await context.bot.send_message(
            chat_id=target_admin_id,
            text=(
                "ℹ️ APPLICATION HANDOVER CANCELLED\n\n"
                f"Application: #{application_id}\n"
                f"The responsible admin ({user_id}) cancelled the proposal.\n"
                "You are not responsible for this request."
            )
        )
    except Exception:
        logger.exception(
            "Could not notify receiving admin about cancelled handover."
        )

async def view_application_history_callback(update, context):
    query = update.callback_query
    user_id = query.from_user.id

    if not is_authorized_admin(user_id):
        await query.answer("Access denied.", show_alert=True)
        return

    application_id = int(query.data.split(":")[2])

    with sqlite3.connect(DATABASE) as connection:
        cursor = connection.cursor()

        cursor.execute("""
            SELECT case_number
            FROM applications
            WHERE id = ?
        """, (application_id,))

        app_row = cursor.fetchone()

        if not app_row:
            await query.answer("Request not found.", show_alert=True)
            return

        case_number = app_row[0]

        cursor.execute("""
            SELECT actor_id, action, previous_admin_id,
                   new_admin_id, reason, created_at
            FROM application_actions
            WHERE application_id = ?
            ORDER BY id ASC
        """, (application_id,))

        actions = cursor.fetchall()

    await query.answer()

    if not actions:
        await query.message.reply_text(
            f"📜 ACTION HISTORY — {case_number}\n\n"
            "No actions recorded yet."
        )
        return

    record_admin_activity(
        user_id,
        "view_application_history",
        target_id=application_id,
        details=f"Viewed action history for {case_number}."
    )

    message = f"📜 ACTION HISTORY — {case_number}\n\n"

    for index, action in enumerate(actions, start=1):
        (
            actor_id,
            action_name,
            previous_admin_id,
            new_admin_id,
            reason,
            created_at
        ) = action

        message += (
            f"{index}. Action: {action_name.replace('_', ' ').title()}\n"
            f"Administrator: {actor_id}\n"
            f"Previous responsible admin: "
            f"{previous_admin_id if previous_admin_id is not None else 'None'}\n"
            f"New responsible admin: "
            f"{new_admin_id if new_admin_id is not None else 'None'}\n"
            f"Reason: {reason or 'Not provided'}\n"
            f"Time: {created_at}\n"
            "--------------------------\n"
        )

    # Split long histories into Telegram-safe messages.
    chunks = []
    current_chunk = ""

    for line in message.splitlines(keepends=True):
        if len(current_chunk) + len(line) > 3500:
            chunks.append(current_chunk)
            current_chunk = ""

        current_chunk += line

    if current_chunk:
        chunks.append(current_chunk)

    for chunk in chunks:
        await query.message.reply_text(chunk)




async def transfer_main_admin_start(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):

    query = update.callback_query

    if query:
        actor_id = query.from_user.id
        message_target = query.message
    else:
        actor_id = update.effective_user.id
        message_target = update.effective_message

    if not is_main_admin(actor_id):
        if query:
            await query.answer(
                "Only the Main Admin can initiate a transfer.",
                show_alert=True
            )
        else:
            await message_target.reply_text(
                "Only the Main Admin can initiate a transfer."
            )
        return ConversationHandler.END

    if query:
        await query.answer()

    await message_target.reply_text(
        "TRANSFER MAIN ADMIN\n\n"
        "Enter the Telegram ID of the active Deputy Main Admin.\n\n"
        "The Deputy must accept the transfer before any roles change.\n\n"
        "Send /cancel to stop."
    )

    return ADMIN_WAIT_TRANSFER_ID


async def receive_transfer_admin_id(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):

    actor_id = update.effective_user.id
    text = update.effective_message.text.strip()

    if not is_main_admin(actor_id):
        await update.effective_message.reply_text(
            "Access denied."
        )
        return ConversationHandler.END

    if not text.isdigit() or int(text) <= 0:
        await update.effective_message.reply_text(
            "Invalid Telegram ID. Enter a positive numeric ID."
        )
        return ADMIN_WAIT_TRANSFER_ID

    target_admin_id = int(text)

    if get_admin(target_admin_id) != "deputy_main_admin":
        await update.effective_message.reply_text(
            "This ID does not belong to an active Deputy Main Admin."
        )
        return ADMIN_WAIT_TRANSFER_ID

    connection = sqlite3.connect(DATABASE)
    cursor = connection.cursor()

    cursor.execute("""
        SELECT id, current_admin_id, new_admin_id
        FROM admin_transfers
        WHERE status = 'Pending'
        ORDER BY id DESC
        LIMIT 1
    """)

    pending = cursor.fetchone()
    connection.close()

    if pending:
        if (
            pending[1] != actor_id
            or pending[2] != target_admin_id
        ):
            await update.effective_message.reply_text(
                "Another Main Admin transfer is already pending. "
                "No new request was created."
            )
            return ConversationHandler.END

        # Reuse the existing pending transfer.
        transfer_id = pending[0]

    else:
        success, message = create_main_admin_transfer(
            actor_id,
            target_admin_id
        )

        if not success:
            await update.effective_message.reply_text(
                message
            )
            return ConversationHandler.END

        connection = sqlite3.connect(DATABASE)
        cursor = connection.cursor()

        cursor.execute("""
            SELECT id
            FROM admin_transfers
            WHERE current_admin_id = ?
              AND new_admin_id = ?
              AND status = 'Pending'
            ORDER BY id DESC
            LIMIT 1
        """, (actor_id, target_admin_id))

        result = cursor.fetchone()
        connection.close()

        if not result:
            await update.effective_message.reply_text(
                "Transfer record could not be verified."
            )
            return ConversationHandler.END

        transfer_id = result[0]

    keyboard = [
        [
            InlineKeyboardButton(
                "Accept Transfer",
                callback_data="admin:transfer_accept"
            ),
            InlineKeyboardButton(
                "Reject Transfer",
                callback_data="admin:transfer_reject"
            )
        ]
    ]

    try:
        await context.bot.send_message(
            chat_id=target_admin_id,
            text=(
                "MAIN ADMIN TRANSFER REQUEST\n\n"
                "The current Main Admin wants to transfer "
                "Main Admin privileges to you.\n\n"
                f"Transfer ID: {transfer_id}\n\n"
                "Do you accept this transfer?\n\n"
                "Your role will change only after acceptance."
            ),
            reply_markup=InlineKeyboardMarkup(keyboard)
        )

    except Exception as error:
        logging.error(
            "Transfer notification failed: %s",
            error
        )

        await update.effective_message.reply_text(
            "The transfer is still pending, but Telegram "
            "could not deliver the notification.\n\n"
            "Ask the Deputy to open the bot and send /start. "
            "Then retry the notification."
        )
        return ConversationHandler.END

    await update.effective_message.reply_text(
        "TRANSFER REQUEST SENT\n\n"
        f"Transfer ID: {transfer_id}\n"
        "The Deputy has been notified.\n"
        "Waiting for their decision.\n\n"
        "No administrator roles have changed."
    )

    return ConversationHandler.END


def complete_main_admin_transfer(
    current_admin_id,
    new_admin_id
):

    connection = sqlite3.connect(DATABASE)
    cursor = connection.cursor()

    try:

        cursor.execute("BEGIN IMMEDIATE")

        # Find the pending transfer.
        cursor.execute("""
            SELECT id
            FROM admin_transfers
            WHERE current_admin_id = ?
              AND new_admin_id = ?
              AND status = 'Pending'
            ORDER BY id DESC
            LIMIT 1
        """, (current_admin_id, new_admin_id))

        transfer = cursor.fetchone()

        if not transfer:
            connection.rollback()
            return False, "No pending transfer request was found."

        transfer_id = transfer[0]

        # Verify the current Main Admin.
        cursor.execute("""
            SELECT role, is_active
            FROM admins
            WHERE user_id = ?
        """, (current_admin_id,))

        current_admin = cursor.fetchone()

        if not current_admin or current_admin[0] != "main_admin" or current_admin[1] != 1:
            connection.rollback()
            return False, "The current Main Admin is no longer authorized."

        # Verify the Deputy.
        cursor.execute("""
            SELECT role, is_active
            FROM admins
            WHERE user_id = ?
        """, (new_admin_id,))

        deputy = cursor.fetchone()

        if not deputy or deputy[0] != "deputy_main_admin" or deputy[1] != 1:
            connection.rollback()
            return False, "The Deputy is no longer active or eligible."

        # Former Main Admin becomes Regular Admin.
        cursor.execute("""
            UPDATE admins
            SET role = 'regular_admin'
            WHERE user_id = ?
        """, (current_admin_id,))

        # Deputy becomes the new Main Admin.
        cursor.execute("""
            UPDATE admins
            SET role = 'main_admin'
            WHERE user_id = ?
        """, (new_admin_id,))

        # Complete the transfer.
        cursor.execute("""
            UPDATE admin_transfers
            SET status = 'Accepted',
                completed_at = ?
            WHERE id = ?
        """, (
            datetime.now().isoformat(timespec="seconds"),
            transfer_id
        ))

        connection.commit()

    except Exception:
        connection.rollback()
        raise

    finally:
        connection.close()

    record_admin_activity(
        new_admin_id,
        "completed_main_admin_transfer",
        current_admin_id
    )

    return True, "Main Admin transfer completed successfully."

async def check_main_admin_transfer_status(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):

    query = update.callback_query

    if query:
        actor_id = query.from_user.id
        message_target = query.message
        await query.answer()
    else:
        actor_id = update.effective_user.id
        message_target = update.effective_message

    if not is_main_admin(actor_id):
        await message_target.reply_text(
            "? Only the Main Admin can check transfer status."
        )
        return

    connection = sqlite3.connect(DATABASE)
    cursor = connection.cursor()

    cursor.execute("""
        SELECT status, created_at, completed_at
        FROM admin_transfers
        ORDER BY id DESC
        LIMIT 1
    """)

    transfer = cursor.fetchone()
    connection.close()

    if not transfer:
        await message_target.reply_text(
            "\u26a0\ufe0f No Main Admin transfer requests have been created."
        )
        return

    status = transfer[0]
    created_at = transfer[1]
    completed_at = transfer[2]

    response = (
        "\U0001f4ca MAIN ADMIN TRANSFER STATUS\n\n"
        f"Status: {status}\n"
        f"Created: {created_at}\n"
    )

    if completed_at:
        response += f"Completed: {completed_at}\n"

    if status == "Pending":
        response += (
            "\n? Waiting for the Deputy Main Admin to respond."
        )

    elif status == "Accepted":
        response += (
            "\n? The transfer was accepted and completed."
        )

    elif status == "Rejected":
        response += (
            "\n? The Deputy rejected the transfer."
        )

    elif status == "Delivery Failed":
        response += (
            "\n\u26a0\ufe0f Telegram could not deliver the request."
        )

    keyboard = None

    if status == "Pending":
        keyboard = InlineKeyboardMarkup([
            [
                InlineKeyboardButton(
                    "Cancel Pending Transfer",
                    callback_data="admin:transfer_cancel"
                )
            ]
        ])

    await message_target.reply_text(
        response,
        reply_markup=keyboard
    )


async def request_main_admin_takeover(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):

    query = update.callback_query

    if query:
        deputy_id = query.from_user.id
        message_target = query.message
        await query.answer()
    else:
        deputy_id = update.effective_user.id
        message_target = update.effective_message

    # Only the active Deputy can request takeover.
    if not is_deputy_admin(deputy_id):
        await message_target.reply_text(
            "? Only the active Deputy Main Admin can request takeover."
        )
        return

    connection = sqlite3.connect(DATABASE)
    cursor = connection.cursor()

    # Find the active Main Admin.
    cursor.execute("""
        SELECT user_id
        FROM admins
        WHERE role = 'main_admin'
          AND is_active = 1
        LIMIT 1
    """)

    main_admin = cursor.fetchone()

    if not main_admin:
        connection.close()
        await message_target.reply_text(
            "\u26a0\ufe0f No active Main Admin was found."
        )
        return

    current_admin_id = main_admin[0]

    # Prevent duplicate pending takeover requests.
    cursor.execute("""
        SELECT id
        FROM admin_takeovers
        WHERE deputy_id = ?
          AND status = 'Pending'
        LIMIT 1
    """, (deputy_id,))

    pending = cursor.fetchone()

    if pending:
        connection.close()
        await message_target.reply_text(
            "? You already have a pending takeover request."
        )
        return

    # Create the takeover request.
    cursor.execute("""
        INSERT INTO admin_takeovers (
            deputy_id,
            current_admin_id,
            status,
            created_at
        )
        VALUES (?, ?, 'Pending', ?)
    """, (
        deputy_id,
        current_admin_id,
        datetime.now().isoformat(timespec="seconds")
    ))

    connection.commit()
    connection.close()

    record_admin_activity(
        deputy_id,
        "requested_main_admin_takeover",
        current_admin_id
    )

    keyboard = [
        [
            InlineKeyboardButton(
                "? Approve Takeover",
                callback_data="admin:takeover_accept"
            ),
            InlineKeyboardButton(
                "? Reject Takeover",
                callback_data="admin:takeover_reject"
            ),
        ]
    ]

    try:
        await context.bot.send_message(
            chat_id=current_admin_id,
            text=(
                "\U0001f514 MAIN ADMIN TAKEOVER REQUEST\n\n"
                "The Deputy Main Admin has requested to become "
                "the new Main Admin.\n\n"
                "Do you approve this request?\n\n"
                "Your role will change to Regular Admin only "
                "if you approve."
            ),
            reply_markup=InlineKeyboardMarkup(keyboard)
        )

    except Exception:
        connection = sqlite3.connect(DATABASE)
        cursor = connection.cursor()

        cursor.execute("""
            UPDATE admin_takeovers
            SET status = 'Delivery Failed',
                completed_at = ?
            WHERE deputy_id = ?
              AND status = 'Pending'
        """, (
            datetime.now().isoformat(timespec="seconds"),
            deputy_id
        ))

        connection.commit()
        connection.close()

        await message_target.reply_text(
            "\u26a0\ufe0f Telegram could not deliver the takeover request "
            "to the Main Admin.\n\n"
            "Ask the Main Admin to open the bot and send /start."
        )
        return

    await message_target.reply_text(
        "? TAKEOVER REQUEST SENT\n\n"
        "The Main Admin has been notified.\n"
        "Your role remains Deputy Main Admin until approval."
    )


async def approve_main_admin_takeover(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):

    query = update.callback_query
    main_admin_id = query.from_user.id

    await query.answer()

    if not is_main_admin(main_admin_id):
        await query.message.reply_text(
            "⛔ Only the active Main Admin can approve a takeover."
        )
        return

    connection = sqlite3.connect(DATABASE)
    cursor = connection.cursor()

    try:
        cursor.execute("BEGIN IMMEDIATE")

        # Find the pending request addressed to this Main Admin.
        cursor.execute("""
            SELECT id, deputy_id
            FROM admin_takeovers
            WHERE current_admin_id = ?
              AND status = 'Pending'
            ORDER BY id DESC
            LIMIT 1
        """, (main_admin_id,))

        request = cursor.fetchone()

        if not request:
            connection.rollback()
            await query.edit_message_text(
                "⚠️ No pending takeover request was found."
            )
            return

        request_id = request[0]
        deputy_id = request[1]

        # Verify that the Deputy is still active.
        cursor.execute("""
            SELECT role, is_active
            FROM admins
            WHERE user_id = ?
        """, (deputy_id,))

        deputy = cursor.fetchone()

        if not deputy or deputy[0] != "deputy_main_admin" or deputy[1] != 1:
            connection.rollback()
            await query.edit_message_text(
                "⚠️ The Deputy is no longer active or eligible."
            )
            return

        # Verify that the approving Main Admin is still active.
        cursor.execute("""
            SELECT role, is_active
            FROM admins
            WHERE user_id = ?
        """, (main_admin_id,))

        current_admin = cursor.fetchone()

        if not current_admin or current_admin[0] != "main_admin" or current_admin[1] != 1:
            connection.rollback()
            await query.edit_message_text(
                "⚠️ Your Main Admin authorization could not be verified."
            )
            return

        # Do not allow conflicting pending transfer requests.
        cursor.execute("""
            SELECT id
            FROM admin_transfers
            WHERE status = 'Pending'
            LIMIT 1
        """)

        if cursor.fetchone():
            connection.rollback()
            await query.edit_message_text(
                "⚠️ A Main Admin transfer is already pending.\n\n"
                "Resolve that transfer before approving this takeover."
            )
            return

        # Former Main Admin becomes Regular Admin.
        cursor.execute("""
            UPDATE admins
            SET role = 'regular_admin'
            WHERE user_id = ?
        """, (main_admin_id,))

        # Deputy becomes the new Main Admin.
        cursor.execute("""
            UPDATE admins
            SET role = 'main_admin'
            WHERE user_id = ?
        """, (deputy_id,))

        # Mark takeover request as approved.
        cursor.execute("""
            UPDATE admin_takeovers
            SET status = 'Approved',
                completed_at = ?
            WHERE id = ?
              AND status = 'Pending'
        """, (
            datetime.now().isoformat(timespec="seconds"),
            request_id
        ))

        connection.commit()

    except Exception:
        connection.rollback()
        raise

    finally:
        connection.close()

    record_admin_activity(
        main_admin_id,
        "approved_main_admin_takeover",
        deputy_id
    )

    await query.edit_message_text(
        "✅ MAIN ADMIN TAKEOVER APPROVED\n\n"
        "The Deputy is now the Main Admin.\n"
        "You are now a Regular Admin."
    )

    await context.bot.send_message(
        chat_id=deputy_id,
        text=(
            "👑 MAIN ADMIN TAKEOVER APPROVED\n\n"
            "You are now the Main Admin.\n"
            "Send /admin to open your new dashboard."
        )
    )

async def reject_main_admin_takeover(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):

    query = update.callback_query
    main_admin_id = query.from_user.id

    await query.answer()

    if not is_main_admin(main_admin_id):
        await query.message.reply_text(
            "⛔ Only the active Main Admin can reject a takeover."
        )
        return

    connection = sqlite3.connect(DATABASE)
    cursor = connection.cursor()

    cursor.execute("""
        SELECT id, deputy_id
        FROM admin_takeovers
        WHERE current_admin_id = ?
          AND status = 'Pending'
        ORDER BY id DESC
        LIMIT 1
    """, (main_admin_id,))

    request = cursor.fetchone()

    if not request:
        connection.close()
        await query.edit_message_text(
            "⚠️ No pending takeover request was found."
        )
        return

    request_id = request[0]
    deputy_id = request[1]

    cursor.execute("""
        UPDATE admin_takeovers
        SET status = 'Rejected',
            completed_at = ?
        WHERE id = ?
          AND status = 'Pending'
    """, (
        datetime.now().isoformat(timespec="seconds"),
        request_id
    ))

    connection.commit()
    connection.close()

    record_admin_activity(
        main_admin_id,
        "rejected_main_admin_takeover",
        deputy_id
    )

    await query.edit_message_text(
        "❌ MAIN ADMIN TAKEOVER REJECTED\n\n"
        "The Deputy's request was rejected.\n"
        "Your Main Admin role remains unchanged."
    )

    await context.bot.send_message(
        chat_id=deputy_id,
        text=(
            "ℹ️ MAIN ADMIN TAKEOVER REJECTED\n\n"
            "The Main Admin has rejected your request.\n"
            "Your Deputy Main Admin role remains unchanged."
        )
    )

async def cancel_main_admin_takeover(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query

    if query:
        deputy_id = query.from_user.id
        message_target = query.message
        await query.answer()
    else:
        deputy_id = update.effective_user.id
        message_target = update.effective_message

    if not is_deputy_admin(deputy_id):
        message = (
            "Access denied. Only the active Deputy Main Admin "
            "can cancel their takeover request."
        )

        if query:
            await query.edit_message_text(message)
        else:
            await message_target.reply_text(message)
        return

    connection = sqlite3.connect(DATABASE)
    cursor = connection.cursor()

    cursor.execute("""
        SELECT id, current_admin_id
        FROM admin_takeovers
        WHERE deputy_id = ?
          AND status = 'Pending'
        ORDER BY id DESC
        LIMIT 1
    """, (deputy_id,))

    request = cursor.fetchone()

    if not request:
        connection.close()
        message = "There is no pending takeover request to cancel."

        if query:
            await query.edit_message_text(message)
        else:
            await message_target.reply_text(message)
        return

    request_id, current_admin_id = request
    completed_at = datetime.now().isoformat(timespec="seconds")

    cursor.execute("""
        UPDATE admin_takeovers
        SET status = 'Cancelled',
            completed_at = ?
        WHERE id = ?
          AND deputy_id = ?
          AND status = 'Pending'
    """, (completed_at, request_id, deputy_id))

    updated = cursor.rowcount
    connection.commit()
    connection.close()

    if not updated:
        message = "This takeover request is no longer pending."

        if query:
            await query.edit_message_text(message)
        else:
            await message_target.reply_text(message)
        return

    record_admin_activity(
        deputy_id,
        "cancelled_main_admin_takeover",
        current_admin_id
    )

    message = (
        "TAKEOVER REQUEST CANCELLED\n\n"
        "Your pending takeover request has been cancelled.\n"
        "Your Deputy Main Admin role remains unchanged."
    )

    if query:
        await query.edit_message_text(message)
    else:
        await message_target.reply_text(message)

    try:
        await context.bot.send_message(
            chat_id=current_admin_id,
            text=(
                "TAKEOVER REQUEST CANCELLED\n\n"
                "The Deputy Main Admin has cancelled their "
                "pending takeover request.\n"
                "No administrator roles were changed."
            )
        )
    except Exception:
        pass



async def accept_main_admin_transfer(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):

    query = update.callback_query
    deputy_id = query.from_user.id

    await query.answer()

    # Only the active Deputy can accept.
    if not is_deputy_admin(deputy_id):
        await query.message.reply_text(
            "⛔ Only the active Deputy Main Admin can accept this transfer."
        )
        return

    connection = sqlite3.connect(DATABASE)
    cursor = connection.cursor()

    cursor.execute("""
        SELECT id, current_admin_id
        FROM admin_transfers
        WHERE new_admin_id = ?
          AND status = 'Pending'
        ORDER BY id DESC
        LIMIT 1
    """, (deputy_id,))

    transfer = cursor.fetchone()

    connection.close()

    if not transfer:
        await query.edit_message_text(
            "⚠️ This transfer request is no longer available."
        )
        return

    current_admin_id = transfer[1]

    success, message = complete_main_admin_transfer(
        current_admin_id,
        deputy_id
    )

    if not success:
        await query.edit_message_text(
            "⚠️ " + message
        )
        return

    await query.edit_message_text(
        "✅ MAIN ADMIN TRANSFER ACCEPTED\n\n"
        "You are now the Main Admin."
    )

    # Notify the former Main Admin.
    await context.bot.send_message(
        chat_id=current_admin_id,
        text=(
            "ℹ️ MAIN ADMIN TRANSFER COMPLETED\n\n"
            "The Deputy has accepted the transfer.\n"
            "You are now a Regular Admin."
        )
    )

    # Notify the new Main Admin.
    await context.bot.send_message(
        chat_id=deputy_id,
        text=(
            "👑 You now have Main Admin privileges.\n\n"
            "Use /admin to open your administrator dashboard."
        )
    )
async def reject_main_admin_transfer(

    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):

      query = update.callback_query
      deputy_id = query.from_user.id

      await query.answer()

      if not is_deputy_admin(deputy_id):
        await query.message.reply_text(
            "⛔ Only the active Deputy Main Admin can reject this transfer."
        )
        return

      connection = sqlite3.connect(DATABASE)
      cursor = connection.cursor()

      cursor.execute("""
        SELECT id, current_admin_id
        FROM admin_transfers
        WHERE new_admin_id = ?
          AND status = 'Pending'
        ORDER BY id DESC
        LIMIT 1
    """, (deputy_id,))

      transfer = cursor.fetchone()

      if not transfer:
        connection.close()

        await query.edit_message_text(
            "⚠️ This transfer request is no longer available."
        )
        return

      transfer_id = transfer[0]
      current_admin_id = transfer[1]

      cursor.execute("""
        UPDATE admin_transfers
        SET status = 'Rejected',
            completed_at = ?
        WHERE id = ?
          AND status = 'Pending'
    """, (
        datetime.now().isoformat(timespec="seconds"),
        transfer_id
    ))

      connection.commit()
      connection.close()

      record_admin_activity(
        deputy_id,
        "rejected_main_admin_transfer",
        current_admin_id
    )

      await query.edit_message_text(
        "❌ TRANSFER REJECTED\n\n"
        "You declined the Main Admin transfer.\n"
        "Your Deputy role remains unchanged."
    )

      await context.bot.send_message(
        chat_id=current_admin_id,
        text=(
            "ℹ️ MAIN ADMIN TRANSFER REJECTED\n\n"
            "The Deputy has declined the transfer.\n"
            "Your Main Admin role remains unchanged."
        )
    )
      
async def cancel_main_admin_transfer(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    actor_id = query.from_user.id

    await query.answer()

    # Only the current Main Admin can cancel a transfer.
    if not is_main_admin(actor_id):
        await query.edit_message_text(
            "Access denied. Only the current Main Admin can cancel this transfer."
        )
        return

    connection = sqlite3.connect(DATABASE)
    cursor = connection.cursor()

    cursor.execute("""
        SELECT id, new_admin_id
        FROM admin_transfers
        WHERE current_admin_id = ?
          AND status = 'Pending'
        ORDER BY id DESC
        LIMIT 1
    """, (actor_id,))

    transfer = cursor.fetchone()

    if not transfer:
        connection.close()
        await query.edit_message_text(
            "This pending transfer is no longer available."
        )
        return

    transfer_id, deputy_id = transfer

    cursor.execute("""
        UPDATE admin_transfers
        SET status = 'Cancelled',
            completed_at = ?
        WHERE id = ?
          AND current_admin_id = ?
          AND status = 'Pending'
    """, (
        datetime.now().isoformat(timespec="seconds"),
        transfer_id,
        actor_id
    ))

    updated = cursor.rowcount
    connection.commit()
    connection.close()

    if not updated:
        await query.edit_message_text(
            "The transfer was already completed or cancelled."
        )
        return

    record_admin_activity(
        actor_id,
        "cancelled_main_admin_transfer",
        deputy_id
    )

    await query.edit_message_text(
        "MAIN ADMIN TRANSFER CANCELLED\n\n"
        "You cancelled the pending transfer.\n"
        "Your Main Admin role remains unchanged."
    )

    try:
        await context.bot.send_message(
            chat_id=deputy_id,
            text=(
                "MAIN ADMIN TRANSFER CANCELLED\n\n"
                "The current Main Admin cancelled the transfer.\n"
                "Your Deputy role remains unchanged."
            )
        )
    except Exception as error:
        logging.error(
            "Transfer cancellation notification failed: %s",
            error
        )


# ==================================================
# ADD AND REMOVE ADMIN FUNCTIONS
# ==========================================================================

def add_regular_admin(actor_id, new_admin_id):

    if not is_main_admin(actor_id):
        return False, "Only the Main Admin can add admins."

    if new_admin_id == actor_id:
        return False, "You are already the Main Admin."

    connection = sqlite3.connect(DATABASE)
    cursor = connection.cursor()

    cursor.execute("""
        SELECT role, is_active
        FROM admins
        WHERE user_id = ?
    """, (new_admin_id,))

    existing = cursor.fetchone()

    if existing and existing[1] == 1:
        connection.close()
        return False, "This person is already an active admin."

    cursor.execute("""
        INSERT INTO admins (
            user_id, role, added_by, added_at, is_active
        )
        VALUES (?, ?, ?, ?, 1)
        ON CONFLICT(user_id) DO UPDATE SET
            role = 'regular_admin',
            added_by = excluded.added_by,
            added_at = excluded.added_at,
            is_active = 1
    """, (
        new_admin_id,
        "regular_admin",
        actor_id,
        datetime.now().isoformat(timespec="seconds")
    ))

    connection.commit()
    connection.close()

    record_admin_activity(
        actor_id,
        "added_regular_admin",
        new_admin_id
    )

    return True, "Regular Admin added successfully."

def remove_regular_admin(actor_id, target_admin_id):

    # Only Main Admin can remove administrators.
    if not is_main_admin(actor_id):
        return False, "Only the Main Admin can remove admins."

    connection = sqlite3.connect(DATABASE)
    cursor = connection.cursor()

    cursor.execute("""
        SELECT role, is_active
        FROM admins
        WHERE user_id = ?
    """, (target_admin_id,))

    existing = cursor.fetchone()

    if not existing or existing[1] != 1:
        connection.close()
        return False, "This administrator does not exist or is inactive."

    if existing[0] != "regular_admin":
        connection.close()
        return False, "Only Regular Admins can be removed."

    cursor.execute("""
        UPDATE admins
        SET is_active = 0
        WHERE user_id = ?
    """, (target_admin_id,))

    connection.commit()
    connection.close()

    record_admin_activity(
        actor_id,
        "removed_regular_admin",
        target_admin_id
    )

    return True, "Regular Admin removed successfully."




async def remove_admin_start(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query

    if query:
        user_id = query.from_user.id
        message_target = query.message
    else:
        user_id = update.effective_user.id
        message_target = update.effective_message

    # Only the Main Admin can remove administrators.
    if not is_main_admin(user_id):
        if query:
            await query.answer(
                "Access denied. Only the Main Admin can remove administrators.",
                show_alert=True
            )
        else:
            await message_target.reply_text(
                "Access denied. Only the Main Admin can remove administrators."
            )
        return ConversationHandler.END

    if query:
        await query.answer()

    await message_target.reply_text(
        "? REMOVE REGULAR ADMIN\n\n"
        "Please send the Telegram numeric user ID "
        "of the Regular Admin you want to remove.\n\n"
        "Only Regular Admins can be removed here.\n"
        "Send /cancel to cancel."
    )

    return ADMIN_WAIT_REMOVE_ID


async def receive_remove_admin_id(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    actor_id = update.effective_user.id
    text = update.effective_message.text.strip()

    # Check authorization again.
    if not is_main_admin(actor_id):
        await update.effective_message.reply_text(
            "⛔ Access denied."
        )
        return ConversationHandler.END

    # Validate the Telegram ID.
    if not text.isdigit() or int(text) <= 0:
        await update.effective_message.reply_text(
            "⚠️ Invalid Telegram ID.\n\n"
            "Please send a positive numeric ID or /cancel."
        )
        return ADMIN_WAIT_REMOVE_ID

    target_admin_id = int(text)

    # Only active Regular Admins can be removed.
    if get_admin(target_admin_id) != "regular_admin":
        await update.effective_message.reply_text(
            "⚠️ This ID does not belong to an active Regular Admin.\n\n"
            "Please check the ID and try again, or send /cancel."
        )
        return ADMIN_WAIT_REMOVE_ID

    # Store the target ID until confirmation.
    context.user_data["pending_remove_admin_id"] = target_admin_id

    keyboard = [
        [
            InlineKeyboardButton(
                "✅ Confirm Removal",
                callback_data="admin:remove_confirm"
            ),
            InlineKeyboardButton(
                "❌ Cancel",
                callback_data="admin:remove_cancel"
            ),
        ]
    ]

    await update.effective_message.reply_text(
        "⚠️ CONFIRM ADMIN REMOVAL\n\n"
        f"Administrator ID: {target_admin_id}\n\n"
        "Are you sure you want to remove this Regular Admin?",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )

    return ADMIN_CONFIRM_REMOVE

async def confirm_remove_admin_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    actor_id = query.from_user.id

    # Verify Main Admin permission again.
    if not is_main_admin(actor_id):
        await query.answer(
            "⛔ Access denied.",
            show_alert=True
        )
        context.user_data.pop("pending_remove_admin_id", None)
        return ConversationHandler.END

    target_admin_id = context.user_data.get(
        "pending_remove_admin_id"
    )

    if not target_admin_id:
        await query.answer(
            "No pending removal request found.",
            show_alert=True
        )
        return ConversationHandler.END

    # Perform the removal after confirmation.
    success, message = remove_regular_admin(
        actor_id,
        target_admin_id
    )

    context.user_data.pop("pending_remove_admin_id", None)

    await query.answer()

    await query.message.reply_text(
        ("✅ " if success else "⚠️ ") + message
    )

    return ConversationHandler.END

async def cancel_remove_admin_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    actor_id = query.from_user.id

    if not is_main_admin(actor_id):
        await query.answer(
            "⛔ Access denied.",
            show_alert=True
        )
        context.user_data.pop("pending_remove_admin_id", None)
        return ConversationHandler.END

    context.user_data.pop("pending_remove_admin_id", None)

    await query.answer("Removal cancelled.")

    await query.message.reply_text(
        "❌ Administrator removal cancelled."
    )

    return ConversationHandler.END


# ==================================================
# APPOINT DEPUTY MAIN ADMIN
# ==================================================


def appoint_deputy_admin(actor_id, target_admin_id):

    if not is_main_admin(actor_id):
        return False, "Only the Main Admin can appoint a Deputy."

    if actor_id == target_admin_id:
        return False, "You cannot appoint yourself."

    connection = sqlite3.connect(DATABASE)
    cursor = connection.cursor()

    cursor.execute("""
        SELECT role, is_active
        FROM admins
        WHERE user_id = ?
    """, (target_admin_id,))

    target = cursor.fetchone()

    if not target or target[1] != 1:
        connection.close()
        return False, "This person is not an active admin."

    if target[0] != "regular_admin":
        connection.close()
        return False, "Only an active Regular Admin can become Deputy."

    # Restore any previous Deputy to Regular Admin.
    cursor.execute("""
        UPDATE admins
        SET role = 'regular_admin'
        WHERE role = 'deputy_main_admin'
          AND is_active = 1
    """)

    # Appoint the selected admin.
    cursor.execute("""
        UPDATE admins
        SET role = 'deputy_main_admin'
        WHERE user_id = ?
          AND is_active = 1
    """, (target_admin_id,))

    connection.commit()
    connection.close()

    record_admin_activity(
        actor_id,
        "appointed_deputy",
        target_admin_id
    )

    return True, "Deputy Main Admin appointed successfully."


def demote_deputy_admin(actor_id, target_admin_id):

    if not is_main_admin(actor_id):
        return False, "Only the Main Admin can demote the Deputy."

    if actor_id == target_admin_id:
        return False, "You cannot demote yourself."

    connection = sqlite3.connect(DATABASE)
    cursor = connection.cursor()

    cursor.execute("""
        UPDATE admins
        SET role = 'regular_admin'
        WHERE user_id = ?
          AND role = 'deputy_main_admin'
          AND is_active = 1
    """, (target_admin_id,))

    if cursor.rowcount != 1:
        connection.rollback()
        connection.close()
        return False, "This person is no longer the active Deputy Main Admin."

    connection.commit()
    connection.close()

    record_admin_activity(
        actor_id,
        "demoted_deputy_to_regular_admin",
        target_admin_id,
        "Deputy Main Admin demoted to Regular Admin; account remains active."
    )

    return True, "Deputy Main Admin successfully demoted to Regular Admin."




    connection = sqlite3.connect(DATABASE)
    cursor = connection.cursor()

    cursor.execute("""
        INSERT INTO admin_activity (
            actor_id,
            action,
            target_id,
            details,
            created_at
        )
        VALUES (?, ?, ?, ?, ?)
    """, (
        actor_id,
        action,
        target_id,
        details,
        datetime.now().isoformat(timespec="seconds")
    ))

    connection.commit()
    connection.close()

async def demote_deputy_start(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query

    if query:
        actor_id = query.from_user.id
        message_target = query.message
    else:
        actor_id = update.effective_user.id
        message_target = update.effective_message

    if not is_main_admin(actor_id):
        if query:
            await query.answer(
                "Access denied. Only the Main Admin can demote the Deputy.",
                show_alert=True
            )
        else:
            await message_target.reply_text(
                "Access denied. Only the Main Admin can demote the Deputy."
            )
        return

    connection = sqlite3.connect(DATABASE)
    cursor = connection.cursor()

    cursor.execute("""
        SELECT user_id
        FROM admins
        WHERE role = 'deputy_main_admin'
          AND is_active = 1
    """)

    deputies = cursor.fetchall()
    connection.close()

    if len(deputies) == 0:
        message = "There is no active Deputy Main Admin."
        if query:
            await query.answer(message, show_alert=True)
        else:
            await message_target.reply_text(message)
        return

    if len(deputies) > 1:
        message = "Multiple active Deputies were found. Please resolve this first."
        if query:
            await query.answer(message, show_alert=True)
        else:
            await message_target.reply_text(message)
        return

    target_admin_id = deputies[0][0]
    context.user_data["pending_demote_deputy_id"] = target_admin_id

    keyboard = [
        [
            InlineKeyboardButton(
                "? Confirm Demotion",
                callback_data="admin:demote_deputy_confirm"
            )
        ],
        [
            InlineKeyboardButton(
                "? Cancel",
                callback_data="admin:demote_deputy_cancel"
            )
        ]
    ]

    if query:
        await query.answer()

    await message_target.reply_text(
        "\u26a0\ufe0f CONFIRM DEPUTY DEMOTION\n\n"
        f"Deputy Telegram ID: {target_admin_id}\n\n"
        "This will change the Deputy Main Admin role "
        "to Regular Admin.\n\n"
        "The administrator account will remain active. "
        "No account or history will be deleted.\n\n"
        "Do you want to continue?",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )


async def confirm_demote_deputy_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    actor_id = query.from_user.id

    if not is_main_admin(actor_id):
        await query.answer(
            "Access denied. Only the Main Admin can demote the Deputy.",
            show_alert=True
        )
        return

    target_admin_id = context.user_data.get(
        "pending_demote_deputy_id"
    )

    if not target_admin_id:
        await query.answer(
            "This confirmation has expired. Please start again.",
            show_alert=True
        )
        return

    success, message = demote_deputy_admin(
        actor_id,
        target_admin_id
    )

    context.user_data.pop("pending_demote_deputy_id", None)

    await query.answer()

    if not success:
        await query.message.reply_text("\u2705 " + message)
        return

    notification_sent = True

    try:
        await context.bot.send_message(
            chat_id=target_admin_id,
            text=(
                "\U0001f465 ADMINISTRATOR ROLE UPDATE\n\n"
                "Your role as Deputy Main Admin has been changed "
                "to Regular Admin by the Main Admin.\n\n"
                "Your administrator account remains active."
            )
        )
    except Exception:
        notification_sent = False

    response = "? " + message

    if notification_sent:
        response += "\n\nThe affected administrator has been notified."
    else:
        response += (
            "\n\n\u26a0\ufe0f The role was changed, but Telegram could not "
            "deliver the notification."
        )

    await query.message.reply_text(response)


async def cancel_demote_deputy_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    actor_id = query.from_user.id

    if not is_main_admin(actor_id):
        await query.answer(
            "Access denied. Only the Main Admin can cancel this action.",
            show_alert=True
        )
        return

    context.user_data.pop("pending_demote_deputy_id", None)

    await query.answer("Demotion cancelled.")
    await query.message.reply_text(
        "? Deputy demotion cancelled. No administrator roles were changed."
    )


async def appoint_deputy_start(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query

    if query:
        actor_id = query.from_user.id
        message_target = query.message
    else:
        actor_id = update.effective_user.id
        message_target = update.effective_message

    # Only Main Admin can appoint a Deputy.
    if not is_main_admin(actor_id):
        if query:
            await query.answer(
                "Access denied. Only the Main Admin can appoint a Deputy.",
                show_alert=True
            )
        else:
            await message_target.reply_text(
                "Access denied. Only the Main Admin can appoint a Deputy."
            )
        return ConversationHandler.END

    if query:
        await query.answer()

    await message_target.reply_text(
        "\U0001f464 APPOINT DEPUTY MAIN ADMIN\n\n"
        "Please send the Telegram numeric user ID "
        "of an active Regular Admin.\n\n"
        "Only an existing Regular Admin can be appointed.\n"
        "Send /cancel to cancel."
    )

    return ADMIN_WAIT_DEPUTY_ID


async def receive_deputy_admin_id(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    actor_id = update.effective_user.id
    text = update.effective_message.text.strip()

    # Verify Main Admin permission again.
    if not is_main_admin(actor_id):
        await update.effective_message.reply_text(
            "⛔ Access denied."
        )
        return ConversationHandler.END

    # Validate the Telegram ID.
    if not text.isdigit() or int(text) <= 0:
        await update.effective_message.reply_text(
            "⚠️ Invalid Telegram ID.\n\n"
            "Please send a positive numeric ID or /cancel."
        )
        return ADMIN_WAIT_DEPUTY_ID

    target_admin_id = int(text)

    # Only active Regular Admins are eligible.
    if get_admin(target_admin_id) != "regular_admin":
        await update.effective_message.reply_text(
            "⚠️ This ID does not belong to an active Regular Admin.\n\n"
            "Please check the ID and try again, or send /cancel."
        )
        return ADMIN_WAIT_DEPUTY_ID

    # Store the selected ID until confirmation.
    context.user_data["pending_deputy_admin_id"] = target_admin_id

    keyboard = [
        [
            InlineKeyboardButton(
                "✅ Confirm Appointment",
                callback_data="admin:deputy_confirm"
            ),
            InlineKeyboardButton(
                "❌ Cancel",
                callback_data="admin:deputy_cancel"
            ),
        ]
    ]

    await update.effective_message.reply_text(
        "⚠️ CONFIRM DEPUTY APPOINTMENT\n\n"
        f"Administrator ID: {target_admin_id}\n\n"
        "Do you want to appoint this person as Deputy Main Admin?\n\n"
        "If another Deputy exists, that person will become a Regular Admin.",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )

    return ADMIN_CONFIRM_DEPUTY

async def confirm_deputy_admin_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    actor_id = query.from_user.id

    # Verify Main Admin permission again.
    if not is_main_admin(actor_id):
        await query.answer(
            "⛔ Access denied.",
            show_alert=True
        )
        context.user_data.pop("pending_deputy_admin_id", None)
        return ConversationHandler.END

    target_admin_id = context.user_data.get(
        "pending_deputy_admin_id"
    )

    if not target_admin_id:
        await query.answer(
            "No pending Deputy appointment found.",
            show_alert=True
        )
        return ConversationHandler.END

    # Appoint the selected Regular Admin.
    success, message = appoint_deputy_admin(
        actor_id,
        target_admin_id
    )

    context.user_data.pop("pending_deputy_admin_id", None)

    await query.answer()

    await query.message.reply_text(
        ("✅ " if success else "⚠️ ") + message
    )

    return ConversationHandler.END

async def cancel_deputy_admin_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query
    actor_id = query.from_user.id

    if not is_main_admin(actor_id):
        await query.answer(
            "⛔ Access denied.",
            show_alert=True
        )
        context.user_data.pop("pending_deputy_admin_id", None)
        return ConversationHandler.END

    context.user_data.pop("pending_deputy_admin_id", None)

    await query.answer("Appointment cancelled.")

    await query.message.reply_text(
        "❌ Deputy appointment cancelled."
    )

    return ConversationHandler.END



# ==================================================
# 6. CATEGORY CHECKING FUNCTIONS
# ==================================================

def has_material_request(context):

    selected = context.user_data.get(
        "selected_categories", set()
    )

    return any(
        category in MATERIAL_CATEGORIES
        for category in selected
    )


def has_support_request(context):

    selected = context.user_data.get(
        "selected_categories", set()
    )

    return "support" in selected


# ==================================================
# 7. CATEGORY KEYBOARD
# ==================================================

def category_keyboard(context):

    selected = context.user_data.get(
        "selected_categories", set()
    )

    buttons = []

    for key, label in ALL_CATEGORIES.items():

        if key in selected:
            label = "✅ " + label

        buttons.append([
            InlineKeyboardButton(
                label,
                callback_data=f"cat:{key}"
            )
        ])

    buttons.append([
        InlineKeyboardButton(
            "✅ Submit selected categories",
            callback_data="finish"
        )
    ])

    buttons.append([
        InlineKeyboardButton(
            "❌ Cancel",
            callback_data="cancel"
        )
    ])

    return InlineKeyboardMarkup(buttons)

   
# ==================================================
# VIEW ASSISTANCE REQUESTS
# ==================================================

async def view_requests_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query

    if query:
        user_id = query.from_user.id
        message_target = query.message
    else:
        user_id = update.effective_user.id
        message_target = update.effective_message

    role = get_admin(user_id)

    if not role:
        if query:
            await query.answer(
                "Access denied.",
                show_alert=True
            )
        else:
            await message_target.reply_text("Access denied.")
        return

    if query:
        await query.answer()

    page = 1

    if query and query.data.startswith("admin:requests_page:"):
        page = int(query.data.split(":")[-1])

    page = max(1, page)
    page_size = 5

    with sqlite3.connect(DATABASE) as connection:
        cursor = connection.cursor()

        cursor.execute("SELECT COUNT(*) FROM applications")
        total = cursor.fetchone()[0]

        total_pages = max(1, (total + page_size - 1) // page_size)
        page = min(page, total_pages)
        offset = (page - 1) * page_size

        cursor.execute("""
            SELECT
                id,
                case_number,
                categories,
                description,
                status,
                created_at,
                phone,
                address,
                assigned_admin_id,
                pending_handover_to,
                pending_handover_reason,
                telegram_username
            FROM applications
            ORDER BY id ASC
            LIMIT ? OFFSET ?
        """, (page_size, offset))

        requests = cursor.fetchall()

    if not requests:
        await message_target.reply_text(
            "📭 No assistance requests have been submitted yet."
        )
        return

    record_admin_activity(
        user_id,
        "view_requests",
        details="Viewed assistance requests."
    )

    await message_target.reply_text(
        "📋 ASSISTANCE REQUESTS\n"
        f"Administrator role: {role.replace('_', ' ').title()}\n"
        f"Page: {page}/{total_pages}\n"
        f"Showing: {len(requests)} of {total} requests"
    )

    for request in requests:

        (
            application_id,
            case_number,
            categories,
            description,
            status,
            created_at,
            phone,
            address,
            assigned_admin_id,
            pending_handover_to,
            pending_handover_reason,
            telegram_username
        ) = request

        description = description or "Not provided"

        if len(description) > 1200:
            description = description[:1200] + "..."

        responsible = "Unassigned"

        if assigned_admin_id is not None:
            try:
                from telegram.error import TelegramError

                admin_chat = await context.bot.get_chat(
                    assigned_admin_id
                )

                if admin_chat.username:
                    responsible = f"@{admin_chat.username}"
                else:
                    responsible = (
                        admin_chat.full_name
                        or str(assigned_admin_id)
                    )

            except TelegramError:
                responsible = str(assigned_admin_id)


        message = (
            f"📌 Case: {case_number}\n\n"
            f"📂 Categories: {categories}\n\n"
            f"📝 Explanation:\n{description}\n\n"
            f"📊 Status: {status}\n"
            f"📅 Submitted: {created_at}\n\n"
            f"📞 Phone: {phone or 'Not provided'}\n"
            f"📍 Address: {address or 'Not provided'}\n\n"
            f"📱 Telegram Username: {telegram_username or 'Not provided'}\n\n"
            f"👤 Responsible Admin: {responsible}"
        )

        if pending_handover_to is not None:
            message += (
                f"\n⏳ Handover pending to: {pending_handover_to}"
                f"\nReason: {pending_handover_reason or 'Not provided'}"
            )

        
        keyboard = []

        # Claim responsibility
        if assigned_admin_id is None and status == "Pending":
            keyboard.append([
                InlineKeyboardButton(
                    "🙋 Claim Responsibility",
                    callback_data=f"app:claim:{application_id}"
                )
            ])

        # Approve or reject application
        if (
            status == "Pending"
            and assigned_admin_id == user_id
            and pending_handover_to is None
        ):
            keyboard.append([
                InlineKeyboardButton(
                    "Approve Application",
                    callback_data=f"app:approve:{application_id}"
                ),
                InlineKeyboardButton(
                    "Reject Application",
                    callback_data=f"app:reject:{application_id}"
                )
            ])

        # Propose handover
        if (
            assigned_admin_id == user_id
            and pending_handover_to is None
        ):
            keyboard.append([
                InlineKeyboardButton(
                    "🔄 Propose Handover",
                    callback_data=f"app:handover:{application_id}"
                )
            ])

        # Cancel pending handover
        if (
            assigned_admin_id == user_id
            and pending_handover_to is not None
        ):
            keyboard.append([
                InlineKeyboardButton(
                    "❌ Cancel Pending Handover",
                    callback_data=f"app:handover_cancel:{application_id}"
                )
            ])

        # View action history (all active admins)
        keyboard.append([
            InlineKeyboardButton(
                "📜 View Action History",
                callback_data=f"app:history:{application_id}"
            )
        ])

        reply_markup = (
            InlineKeyboardMarkup(keyboard)
            if keyboard else None
        )

        await message_target.reply_text(
            message,
            reply_markup=reply_markup
        )

# ==================================================

    navigation = []

    if page > 1:
        navigation.append(
            InlineKeyboardButton(
                "⬅️ Previous",
                callback_data=f"admin:requests_page:{page - 1}"
            )
        )

    if page < total_pages:
        navigation.append(
            InlineKeyboardButton(
                "Next ➡️",
                callback_data=f"admin:requests_page:{page + 1}"
            )
        )

    if navigation:
        await message_target.reply_text(
            f"📄 Page {page} of {total_pages}",
            reply_markup=InlineKeyboardMarkup([navigation])
        )

# VIEW ADMINISTRATORS
# ==================================================

async def view_admins_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query

    if query:
        user_id = query.from_user.id
        message_target = query.message
    else:
        user_id = update.effective_user.id
        message_target = update.effective_message

    if not is_main_admin(user_id):
        if query:
            await query.answer(
                "Only the Main Admin can view administrators.",
                show_alert=True
            )
        else:
            await message_target.reply_text(
                "Only the Main Admin can view administrators."
            )
        return

    if query:
        await query.answer()

    with sqlite3.connect(DATABASE) as connection:
        cursor = connection.cursor()

        cursor.execute("""
            SELECT user_id, role, added_at, is_active
            FROM admins
            ORDER BY
                CASE role
                    WHEN 'main_admin' THEN 1
                    WHEN 'deputy_main_admin' THEN 2
                    ELSE 3
                END,
                added_at ASC
        """)

        admins = cursor.fetchall()

    if not admins:
        await message_target.reply_text(
            "No administrators found."
        )
        return

    message = "👥 ADMINISTRATOR LIST\n\n"

    for admin in admins:
        admin_id, role, added_at, is_active = admin

        status = "Active" if is_active else "Inactive"

        message += (
            f"👤 Administrator ID: {admin_id}\n"
            f"Role: {role.replace('_', ' ').title()}\n"
            f"Status: {status}\n"
            f"Added: {added_at}\n"
            f"--------------------------\n"
        )

    record_admin_activity(
        user_id,
        "view_administrators",
        details="Viewed the administrator list."
    )

    await message_target.reply_text(message)


#
# ==================================================
# ADD ADMIN CONVERSATION
# ==================================================

async def add_admin_start(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):
    query = update.callback_query

    if query:
        user_id = query.from_user.id
        message_target = query.message
    else:
        user_id = update.effective_user.id
        message_target = update.effective_message

    if not is_main_admin(user_id):
        if query:
            await query.answer(
                "Only the Main Admin can add administrators.",
                show_alert=True
            )
        else:
            await message_target.reply_text(
                "Only the Main Admin can add administrators."
            )
        return ConversationHandler.END

    if query:
        await query.answer()

    await message_target.reply_text(
        "? ADD REGULAR ADMIN\n\n"
        "Please send the Telegram numeric user ID "
        "of the person you want to add.\n\n"
        "Send /cancel to cancel."
    )

    return ADMIN_WAIT_ADD_ID


async def receive_new_admin_id(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):

    actor_id = update.effective_user.id
    text = update.effective_message.text.strip()

    # Verify Main Admin authorization again.
    if not is_main_admin(actor_id):
        await update.effective_message.reply_text(
            "⛔ Access denied."
        )
        return ConversationHandler.END

    # Validate Telegram numeric ID.
    if not text.isdigit():
        await update.effective_message.reply_text(
            "⚠️ Invalid Telegram ID.\n\n"
            "Please send a numeric Telegram user ID "
            "or /cancel."
        )
        return ADMIN_WAIT_ADD_ID

    new_admin_id = int(text)

    success, message = add_regular_admin(
        actor_id,
        new_admin_id
    )

    if success:
        await update.effective_message.reply_text(
            "✅ " + message
        )
    else:
        await update.effective_message.reply_text(
            "⚠️ " + message
        )

    return ConversationHandler.END


# ==================================================
# ADMIN DASHBOARD
# ==================================================

async def admin_dashboard(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):

    user_id = update.effective_user.id
    role = get_admin(user_id)

    # Verify administrator authorization.
    if not role:
        await update.effective_message.reply_text(
            "? Access denied.\n\n"
            "You are not an authorized administrator."
        )
        return

    # All administrators can view assistance requests.
    if role == "main_admin":
        rows = [
            [
                KeyboardButton("View Requests"),
                KeyboardButton("View Administrators"),
            ],
            [
                KeyboardButton("Add Admin"),
                KeyboardButton("Remove Admin"),
            ],
            [
                KeyboardButton("Appoint Deputy"),
                KeyboardButton("Demote Deputy"),
            ],
            [
                KeyboardButton("Transfer Main Admin"),
                KeyboardButton("Check Transfer Status"),
            ],
        ]

    elif role == "deputy_main_admin":
        connection = sqlite3.connect(DATABASE)
        cursor = connection.cursor()

        cursor.execute("""
            SELECT id
            FROM admin_takeovers
            WHERE deputy_id = ?
              AND status = 'Pending'
            ORDER BY id DESC
            LIMIT 1
        """, (user_id,))

        pending_takeover = cursor.fetchone()
        connection.close()

        if pending_takeover:
            takeover_button = KeyboardButton(
                "Cancel Pending Takeover"
            )
        else:
            takeover_button = KeyboardButton(
                "Request Main Admin Takeover"
            )

        rows = [
            [
                KeyboardButton("View Requests"),
                takeover_button,
            ],
        ]

    else:
        # Regular Admin.
        rows = [
            [KeyboardButton("View Requests")],
        ]

    # Navigation buttons for every administrator role.
    rows.append([
        KeyboardButton("Back"),
        KeyboardButton("Main Menu"),
    ])

    await update.effective_message.reply_text(
        "\u2764\ufe0f LOVE SHARING MOBILIZER\n"
        "ADMIN MANAGEMENT\n\n"
        "Manage assistance requests and administrator "
        "responsibilities using the options below.\n\n"
        f"Your role: {role.replace('_', ' ').title()}\n\n"
        "Select an action:",
        reply_markup=ReplyKeyboardMarkup(
            rows,
            resize_keyboard=True,
            is_persistent=True,
        )
    )



# ==================================================
# SETTINGS AND MAIN MENU
# ==================================================

def main_menu_keyboard():
    return ReplyKeyboardMarkup(
        [
            [
                KeyboardButton("/apply"),
                KeyboardButton("Settings"),
            ],
            [
                KeyboardButton("/help"),
            ],
        ],
        resize_keyboard=True,
        is_persistent=True,
    )


def settings_keyboard(user_id):
    rows = [
        [
            KeyboardButton("Bot Information"),
            KeyboardButton("Request Categories"),
        ],
        [
            KeyboardButton("Notifications"),
            KeyboardButton("Privacy & Rules"),
        ],
        [
            KeyboardButton("Welcome Message"),
            KeyboardButton("About the Fellowship"),
        ],
    ]

    if get_admin(user_id):
        rows.append([
            KeyboardButton("Admin Management"),
        ])

    rows.append([
        KeyboardButton("Back"),
        KeyboardButton("Main Menu"),
    ])

    return ReplyKeyboardMarkup(
        rows,
        resize_keyboard=True,
        is_persistent=True,
    )


def request_categories_keyboard():
    labels = list(ALL_CATEGORIES.values())

    rows = [
        [KeyboardButton(labels[0]), KeyboardButton(labels[1])],
        [KeyboardButton(labels[2]), KeyboardButton(labels[3])],
        [KeyboardButton(labels[4]), KeyboardButton(labels[5])],
        [
            KeyboardButton("Back"),
            KeyboardButton("Main Menu"),
        ],
    ]

    return ReplyKeyboardMarkup(
        rows,
        resize_keyboard=True,
        is_persistent=True,
    )


async def show_main_menu(update, context):
    context.user_data.pop("settings_page", None)

    await update.effective_message.reply_text(
        "LOVE SHARING MOBILIZER\n\n"
        "Welcome! You can submit an assistance request, "
        "or open Settings to learn more about the bot.",
        reply_markup=main_menu_keyboard(),
    )


async def show_settings(update, context):
    context.user_data["settings_page"] = "settings"

    await update.effective_message.reply_text(
        "SETTINGS\n\n"
        "Choose an option below:",
        reply_markup=settings_keyboard(
            update.effective_user.id
        ),
    )


async def show_settings_page(
    update,
    context,
    title,
    body,
):
    context.user_data["settings_page"] = "detail"

    await update.effective_message.reply_text(
        f"{title}\n\n{body}",
        reply_markup=settings_keyboard(
            update.effective_user.id
        ),
    )


async def settings_text_handler(update, context):
    text = update.effective_message.text
    user_id = update.effective_user.id

    if text == "Settings":
        await show_settings(update, context)

    elif text == "Bot Information":
        await show_settings_page(
            update,
            context,
            "BOT INFORMATION",
            "Love Sharing Mobilizer is a chatbot for "
            "submitting assistance requests.\n\n"
            "Requests are handled by authorized human "
            "administrators. The bot does not make "
            "automatic approval decisions.",
        )

    elif text == "Request Categories":
        context.user_data["settings_page"] = "categories"

        await update.effective_message.reply_text(
            "REQUEST CATEGORIES\\n\\n"
            "These are the categories available when "
            "you submit an assistance request.\\n"
            "Choose a category to view it.",
            reply_markup=request_categories_keyboard(),
        )

    elif text in ALL_CATEGORIES.values():
        context.user_data["settings_page"] = "categories"

        await update.effective_message.reply_text(
            f"{text}\\n\\n"
            "This category is available when submitting "
            "an assistance request.",
            reply_markup=request_categories_keyboard(),
        )

    elif text == "Notifications":
        await show_settings_page(
            update,
            context,
            "NOTIFICATIONS",
            "Please check this Telegram conversation "
            "for messages and responses about your "
            "assistance request.",
        )

    elif text == "Privacy & Rules":
        await show_settings_page(
            update,
            context,
            "PRIVACY & RULES",
            "Please provide only information needed "
            "to process your request.\n\n"
            "For material assistance, you must provide "
            "at least a phone number or an address. "
            "You may provide both.\n\n"
            "Do not send passwords or other information "
            "that is not needed for your request.",
        )

    elif text == "Welcome Message":
        await show_settings_page(
            update,
            context,
            "WELCOME MESSAGE",
            "Welcome to Love Sharing Mobilizer!\n\n"
            "We are here to receive your assistance "
            "requests with care and respect.\n\n"
            "Use /apply to submit an assistance request.\n"
            "Use /help to learn how the bot works.\n\n"
            "Please provide only the information needed "
            "to process your request.",
        )

    elif text == "About the Fellowship":
        await show_settings_page(
            update,
            context,
            "ABOUT THE FELLOWSHIP",
            "Love Sharing Mobilizer supports the "
            "fellowship's assistance-request process.\n\n"
            "For fellowship activities, meeting schedules, "
            "or additional information, please contact "
            "your fellowship leadership.",
        )

    elif text == "Admin Management":
        if not get_admin(user_id):
            await update.effective_message.reply_text(
                "Access denied. This section is only "
                "available to authorized administrators.",
                reply_markup=main_menu_keyboard(),
            )
            return

        context.user_data["settings_page"] = "admin"
        await admin_dashboard(update, context)

    elif text == "Back":
        if context.user_data.get("settings_page") in ("detail", "admin", "categories"):
            await show_settings(update, context)
        else:
            await show_main_menu(update, context)

    elif text == "Main Menu":
        await show_main_menu(update, context)


# ==================================================
# 8. START COMMAND
# ==================================================

async def start(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):

    await update.effective_message.reply_text(
        "❤️ Welcome to Love Sharing Mobilizer!\n\n"

        "We are here to receive your assistance "
        "requests with care and respect.\n\n"

        "Use /apply to submit an assistance request.\n"
        "Use /help to learn how the bot works.\n\n"

        "Please provide only the information needed "
        "to process your request.",
        reply_markup=main_menu_keyboard(),
    )


# ==================================================
# 9. HELP COMMAND
# ==================================================

async def help_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):

    await update.effective_message.reply_text(
        "❤️ LOVE SHARING MOBILIZER HELP\n\n"

        "/start - Start the bot\n"
        "/apply - Submit an assistance request\n"
        "/cancel - Cancel your current request\n"
        "/help - Show help information\n\n"

        "You can select multiple assistance categories.\n\n"

        "For material assistance, provide at least "
        "a phone number or an address. You can "
        "provide both.\n\n"

        "For Permanent or Temporary Support, "
        "write an explanation of your situation."
    )


# ==================================================
# 10. APPLY COMMAND
# ==================================================

async def apply(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):

    context.user_data.clear()

    context.user_data["selected_categories"] = set()

    await update.effective_message.reply_text(
        "❤️ LOVE SHARING MOBILIZER\n\n"

        "Choose the assistance categories you need.\n\n"

        "You can select more than one category.\n"
        "Tap a category to select or deselect it.",

        reply_markup=category_keyboard(context)
    )

    return SELECTING_CATEGORIES


# ==================================================
# 11. SELECT OR DESELECT CATEGORY
# ==================================================

async def select_category(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):

    query = update.callback_query

    await query.answer()

    category = query.data.replace("cat:", "", 1)

    selected = context.user_data.setdefault(
        "selected_categories", set()
    )

    if category in selected:

        selected.remove(category)

    elif category in ALL_CATEGORIES:

        selected.add(category)

    await query.edit_message_text(
        "❤️ Choose the assistance categories you need.\n\n"
        "You can select more than one category.\n"
        "Tap a category to select or deselect it.",

        reply_markup=category_keyboard(context)
    )

    return SELECTING_CATEGORIES


# ==================================================
# 12. FINISH CATEGORY SELECTION
# ==================================================

async def finish_selection(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):

    query = update.callback_query

    await query.answer()

    selected = context.user_data.get(
        "selected_categories", set()
    )

    if not selected:

        await query.edit_message_text(
            "⚠️ Please select at least one category.",

            reply_markup=category_keyboard(context)
        )

        return SELECTING_CATEGORIES

    selected_names = "\n".join(
        f"• {ALL_CATEGORIES[key]}"
        for key in ALL_CATEGORIES
        if key in selected
    )

    await query.edit_message_text(
        "Your selected categories:\n\n"
        f"{selected_names}\n\n"
        "Let's continue with your request."
    )

    # Material assistance requires contact information.
    if has_material_request(context):

        keyboard = [
            [
                InlineKeyboardButton(
                    "\U0001F4DE Phone number",
                    callback_data="contact:phone"
                )
            ],
            [
                InlineKeyboardButton(
                    "\U0001F4CD Address",
                    callback_data="contact:address"
                )
            ],
            [
                InlineKeyboardButton(
                    "\U0001F464 Telegram username",
                    callback_data="contact:username"
                )
            ],
            [
                InlineKeyboardButton(
                    "\U0001F4DE + \U0001F4CD Both",
                    callback_data="contact:both"
                )
            ],
        ]

        await query.message.reply_text(
            "\U0001F4CB CONTACT INFORMATION\n\n"
            "To help us arrange material assistance, "
            "choose how you would like to provide your contact information.\n\n"
            "You must provide a phone number, address, or Telegram username. "
            "You may provide both.",
            reply_markup=InlineKeyboardMarkup(keyboard)
        )

        return SELECTING_CONTACT_METHOD

    # Support-only request requires explanation.
    await query.message.reply_text(
        "❤️ Please explain your situation and describe "
        "the support you need.\n\n"

        "Send your explanation in one text message.\n\n"

        "Use /cancel if you want to cancel."
    )

    return WRITING_DESCRIPTION


# ==================================================
# 13. SELECT CONTACT METHOD
# ==================================================

async def select_contact_method(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):

    query = update.callback_query
    method = query.data.replace("contact:", "", 1)

    if method == "username":
        username = query.from_user.username
        print("DEBUG Telegram username:", repr(username))
        print("DEBUG Bot:", context.bot.username)

        if not username:
            await query.answer(
                "No Telegram username is set. Please choose phone or address.",
                show_alert=True
            )
            return SELECTING_CONTACT_METHOD

        await query.answer()

        context.user_data["contact_method"] = method
        context.user_data["telegram_username"] = "@" + username

        await query.edit_message_text(
            "Telegram username received: @" + username
        )

        return await continue_after_contact(update, context)

    await query.answer()
    context.user_data["contact_method"] = method

    if method in ("phone", "both"):

        await query.edit_message_text(
            "📞 Please enter your phone number.\n\n"

            "Include your country code if possible.\n"
            "Example: +2519XXXXXXXX"
        )

        return WRITING_PHONE

    await query.edit_message_text(
        "📍 Please enter your address or location "
        "where mobilizers can reach you."
    )

    return WRITING_ADDRESS


# ==================================================
# 14. RECEIVE PHONE NUMBER
# ==================================================

async def receive_phone(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):

    phone = update.effective_message.text.strip()

    if not re.fullmatch(r"(?:0[79][0-9]{8}|\+251[79][0-9]{8})", phone):

        await update.effective_message.reply_text(
            "⚠️ Please enter a valid phone number "
            "in Ethiopian format. Example: 0912345678 or +251912345678."
        )

        return WRITING_PHONE

    context.user_data["phone"] = phone

    if context.user_data.get("contact_method") == "both":

        await update.effective_message.reply_text(
            "✅ Thank you.\n\n"
            "Now enter your address or location."
        )

        return WRITING_ADDRESS

    return await continue_after_contact(
        update,
        context
    )


# ==================================================
# 15. RECEIVE ADDRESS
# ==================================================

async def receive_address(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):

    address = update.effective_message.text.strip()

    if (
        len(address) < 3
        or len(address) > 1000
        or "@" in address
        or not any(c.isalpha() for c in address)
    ):

        await update.effective_message.reply_text(
            "⚠️ Please enter an address between "
            "3 and 1000 characters. Enter a location, not a username."
        )

        return WRITING_ADDRESS

    context.user_data["address"] = address

    return await continue_after_contact(
        update,
        context
    )


# ==================================================
# 16. CONTINUE AFTER CONTACT INFORMATION
# ==================================================

async def continue_after_contact(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):

    if has_support_request(context):

        await update.effective_message.reply_text(
            "? Thank you for providing your contact "
            "information.\\n\\n"

            "?? Now please explain your situation "
            "and describe the support you need.\\n\\n"

            "Send your explanation in one text message."
        )

        return WRITING_DESCRIPTION

    # Material-only request: no explanation required.
    await submit_application(update, context)

    return ConversationHandler.END


# ==================================================
# 17. RECEIVE SUPPORT EXPLANATION
# ==================================================

async def receive_description(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):

    description = update.effective_message.text.strip()

    if not description:

        await update.effective_message.reply_text(
            "Please write your explanation."
        )

        return WRITING_DESCRIPTION

    if len(description) > 4000:

        await update.effective_message.reply_text(
            "Your explanation is too long. "
            "Please keep it below 4000 characters."
        )

        return WRITING_DESCRIPTION

    await submit_application(
        update,
        context,
        description=description
    )

    return ConversationHandler.END


# ==================================================
# 18. SUBMIT APPLICATION
# ==================================================


async def notify_admins_new_application(
    context,
    application_id,
    case_number,
    selected
):
    category_text = ", ".join(
        ALL_CATEGORIES[key]
        for key in ALL_CATEGORIES
        if key in selected
    )

    with sqlite3.connect(DATABASE) as connection:
        cursor = connection.cursor()
        cursor.execute("""
            SELECT user_id
            FROM admins
            WHERE is_active = 1
        """)
        admins = cursor.fetchall()

    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton(
                "\u270b Claim Responsibility",
                callback_data=f"app:claim:{application_id}"
            )
        ]
    ])

    message = (
        "\U0001f514 NEW ASSISTANCE REQUEST\n\n"
        f"\U0001f4cb Case: {case_number}\n"
        f"\U0001f4e6 Categories: {category_text}\n"
        "\U0001f7e1 Status: Pending\n"
        "\U0001f464 Assigned admin: Unassigned\n\n"
        "Tap the button below to claim responsibility."
    )

    for (admin_id,) in admins:
        try:
            await context.bot.send_message(
                chat_id=admin_id,
                text=message,
                reply_markup=keyboard
            )
        except Exception:
            logger.exception(
                "Could not notify admin %s for case %s",
                admin_id,
                case_number
            )


async def submit_application(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    description="",
):

    selected = context.user_data.get(
        "selected_categories", set()
    )

    case_number, application_id = save_application(
        chat_id=update.effective_user.id,
        categories=selected,
        description=description,
        phone=context.user_data.get("phone"),
        address=context.user_data.get("address"),
        telegram_username=context.user_data.get("telegram_username"),
    )

    await update.effective_message.reply_text(
        "✅ YOUR REQUEST HAS BEEN SUBMITTED!\n\n"

        f"Case number: {case_number}\n"
        "Status: Pending\n\n"

        "Thank you for contacting "
        "Love Sharing Mobilizer. ❤️\n\n"

        "Your request has been recorded."
    )

    try:
        await notify_admins_new_application(
            context,
            application_id,
            case_number,
            selected
        )
    except Exception:
        logger.exception(
            "Admin notification failed for case %s",
            case_number
        )

    context.user_data.clear()


# ==================================================
# 19. CANCEL COMMAND
# ==================================================

async def cancel(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):

    context.user_data.clear()

    await update.effective_message.reply_text(
        "❌ Your current request has been cancelled.\n\n"

        "You can start again anytime using /apply."
    )

    return ConversationHandler.END


# ==================================================
# 20. CANCEL BUTTON
# ==================================================

async def cancel_button(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
):

    query = update.callback_query

    await query.answer()

    context.user_data.clear()

    await query.edit_message_text(
        "❌ Your request has been cancelled.\n\n"
        "Use /apply whenever you want to start again."
    )

    return ConversationHandler.END


# ==================================================
# 21. MAIN FUNCTION
# ==================================================

def main():

    if not BOT_TOKEN:

        raise ValueError(
            "BOT_TOKEN is missing. Please check your .env file."
        )

    initialize_database()

    application = (
        Application.builder()
        .token(BOT_TOKEN)
        .build()
    )

    conversation = ConversationHandler(

        entry_points=[
            CommandHandler("apply", apply),
        ],

        states={

            SELECTING_CATEGORIES: [

                CallbackQueryHandler(
                    select_category,
                    pattern=r"^cat:"
                ),

                CallbackQueryHandler(
                    finish_selection,
                    pattern=r"^finish$"
                ),

                CallbackQueryHandler(
                    cancel_button,
                    pattern=r"^cancel$"
                ),
            ],

            SELECTING_CONTACT_METHOD: [

                CallbackQueryHandler(
                    select_contact_method,
                    pattern=r"^contact:"
                ),
            ],

            WRITING_PHONE: [

                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    receive_phone
                ),
            ],

            WRITING_ADDRESS: [

                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    receive_address
                ),
            ],

            WRITING_DESCRIPTION: [

                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    receive_description
                ),
            ],
        },

        fallbacks=[
            CommandHandler("cancel", cancel),
        ],

        allow_reentry=True,
    )

    application.add_handler(
        CommandHandler("start", start)
    )

    application.add_handler(
        CommandHandler("help", help_command)
    )

    application.add_handler(
        CommandHandler("admin", admin_dashboard)
    )

    # View Requests callback
    application.add_handler(
        CallbackQueryHandler(
            view_requests_callback,
            pattern=r"^admin:(?:view_requests|requests_page:\d+)$"
        )
    )
    application.add_handler(
        MessageHandler(
            filters.Regex(r"^View Requests$"),
            view_requests_callback
        )
    )
    # Approve Application callback
    application.add_handler(
    CallbackQueryHandler(
        approve_application_callback,
        pattern=r"^app:approve:\d+$"
    )
)
        # Claim Application Responsibility callback
    application.add_handler(
        CallbackQueryHandler(
            claim_application_callback,
            pattern=r"^app:claim:\d+$"
        )
    )
        # Accept Application Handover callback
    application.add_handler(
        CallbackQueryHandler(
            accept_application_handover,
            pattern=r"^app:handover_accept:\d+$"
        )
    )

    # Reject Application Handover callback
    application.add_handler(
        CallbackQueryHandler(
            reject_application_handover,
            pattern=r"^app:handover_reject:\d+$"
        )
    )
        # Cancel Application Handover callback
    application.add_handler(
        CallbackQueryHandler(
            cancel_application_handover,
            pattern=r"^app:handover_cancel:\d+$"
        )
    )
        # View Application Action History callback
    application.add_handler(
        CallbackQueryHandler(
            view_application_history_callback,
            pattern=r"^app:history:\d+$"
        )
    )
    application.add_handler(
    CallbackQueryHandler(
        view_admins_callback,
        pattern=r"^admin:view_admins$"
    )
)
    application.add_handler(
        MessageHandler(
            filters.Regex(r"^View Administrators$"),
            view_admins_callback
        )
    )
    application.add_handler(
        CallbackQueryHandler(
            request_main_admin_takeover,
            pattern=r"^admin:takeover$"
        )
    )
    application.add_handler(
        MessageHandler(
            filters.Regex(r"^Request Main Admin Takeover$"),
            request_main_admin_takeover
        )
    )
        # Main Admin Takeover Approval
    application.add_handler(
        CallbackQueryHandler(
            approve_main_admin_takeover,
            pattern=r"^admin:takeover_accept$"
        )
    )

    # Main Admin Takeover Rejection
    application.add_handler(
        CallbackQueryHandler(
            reject_main_admin_takeover,
            pattern=r"^admin:takeover_reject$"
        )
    )
        # Cancel Deputy Main Admin Takeover
    application.add_handler(
        CallbackQueryHandler(
            cancel_main_admin_takeover,
            pattern=r"^admin:takeover_cancel$"
        )
    )
    application.add_handler(
        MessageHandler(
            filters.Regex(r"^Cancel Pending Takeover$"),
            cancel_main_admin_takeover
        )
    )

    # Cancel Main Admin Transfer
    application.add_handler(
        CallbackQueryHandler(
            cancel_main_admin_transfer,
            pattern=r"^admin:transfer_cancel$"
        )
    )
    application.add_handler(
    CallbackQueryHandler(
        check_main_admin_transfer_status,
        pattern=r"^admin:transfer_status$"
    )
)

    application.add_handler(
        MessageHandler(
            filters.Regex(r"^Check Transfer Status$"),
            check_main_admin_transfer_status
        )
    )
    application.add_handler(
        CallbackQueryHandler(
            accept_main_admin_transfer,
            pattern=r"^admin:transfer_accept$"
        )
    )

    application.add_handler(
        CallbackQueryHandler(
            reject_main_admin_transfer,
            pattern=r"^admin:transfer_reject$"
        )
    )
  
   
    # Deputy demotion callbacks
    application.add_handler(
        CallbackQueryHandler(
            demote_deputy_start,
            pattern=r"^admin:demote_deputy$"
        )
    )

    application.add_handler(
        MessageHandler(
            filters.Regex(r"^Demote Deputy$"),
            demote_deputy_start
        )
    )

    application.add_handler(
        CallbackQueryHandler(
            confirm_demote_deputy_callback,
            pattern=r"^admin:demote_deputy_confirm$"
        )
    )

    application.add_handler(
        CallbackQueryHandler(
            cancel_demote_deputy_callback,
            pattern=r"^admin:demote_deputy_cancel$"
        )
    )

    # Administrator ConversationHandler
    admin_conversation = ConversationHandler(

        entry_points=[
            CallbackQueryHandler(
                add_admin_start,
                pattern=r"^admin:add$"
            ),
            MessageHandler(
                filters.Regex(r"^Add Admin$"),
                add_admin_start
            ),
            CallbackQueryHandler(
                remove_admin_start,
                pattern=r"^admin:remove$"
            ),
            MessageHandler(
                filters.Regex(r"^Remove Admin$"),
                remove_admin_start
            ),
            CallbackQueryHandler(
                appoint_deputy_start,
                pattern=r"^admin:appoint_deputy$"
            ),
            MessageHandler(
                filters.Regex(r"^Appoint Deputy$"),
                appoint_deputy_start
            ),
            CallbackQueryHandler(
    reject_application_start,
    pattern=r"^app:reject:\d+$"
),
                        CallbackQueryHandler(
                propose_application_handover,
                pattern=r"^app:handover:\d+$"
            ),
                        CallbackQueryHandler(
                transfer_main_admin_start,
                pattern=r"^admin:transfer$"
            ),
            MessageHandler(
                filters.Regex(r"^Transfer Main Admin$"),
                transfer_main_admin_start
            ),
        ],

        states={

            ADMIN_WAIT_ADD_ID: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    receive_new_admin_id
                ),
            ],

            ADMIN_WAIT_REMOVE_ID: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    receive_remove_admin_id
                ),
            ],

            ADMIN_CONFIRM_REMOVE: [
                CallbackQueryHandler(
                    confirm_remove_admin_callback,
                    pattern=r"^admin:remove_confirm$"
                ),
                CallbackQueryHandler(
                    cancel_remove_admin_callback,
                    pattern=r"^admin:remove_cancel$"
                ),
            ],

            ADMIN_WAIT_DEPUTY_ID: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    receive_deputy_admin_id
                ),
            ],
                        ADMIN_WAIT_TRANSFER_ID: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    receive_transfer_admin_id
                ),
            ],

            ADMIN_CONFIRM_DEPUTY: [
                CallbackQueryHandler(
                    confirm_deputy_admin_callback,
                    pattern=r"^admin:deputy_confirm$"
                ),
                CallbackQueryHandler(
                    cancel_deputy_admin_callback,
                    pattern=r"^admin:deputy_cancel$"
                ),
            ],
                        APP_HANDOVER_SELECT_ADMIN: [
                CallbackQueryHandler(
                    receive_handover_recipient,
                    pattern=r"^app:handover_to:\d+:\d+$"
                ),
            ],

            APP_HANDOVER_ENTER_REASON: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    receive_handover_reason
                ),
            ],
            APP_REJECTION_ENTER_REASON: [
    MessageHandler(
        filters.TEXT & ~filters.COMMAND,
        receive_application_rejection_reason
    ),
],

        },

        fallbacks=[
            CommandHandler("cancel", cancel),
        ],

        allow_reentry=True,
    )

    application.add_handler(admin_conversation)



    # Applicant ConversationHandler
    application.add_handler(conversation)

    # Settings and Main Menu text buttons.
    application.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            settings_text_handler
        )
    )

    logger.info(
        "Love Sharing Mobilizer Bot is running."
    )

    application.run_polling()

# ==================================================
# 22. RUN BOT
# ==================================================

if __name__ == "__main__":
    main()



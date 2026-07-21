"""
Add Admin — ConversationHandler

Flow
----
1. Owner taps [👑 Add Admin] on dashboard  → WAITING_FOR_USER
2. Owner sends @username or user-id         → SELECTING_PERMISSION
3. Owner taps a permission button           → CONFIRM_MORE
4. Owner taps [➕ Add More] or [✅ Done]
   - Add More → SELECTING_PERMISSION (remaining perms shown)
   - Done     → bot promotes the user, conversation ends
"""

from __future__ import annotations

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
)
from telegram.constants import ChatMemberStatus
from telegram.error import TelegramError
from telegram.ext import (
    CallbackQueryHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

import database
from logger import get_logger
from services.admin_manager import promote_admin
from services.permissions import ALL_PERM_KEYS, PERMISSIONS

logger = get_logger(__name__)

# ── Conversation states ───────────────────────────────────────────────
WAITING_FOR_USER, SELECTING_PERMISSION, CONFIRM_MORE = range(3)

# context.user_data keys
_CHAT_ID      = "_add_admin_chat_id"
_TARGET_ID    = "_add_admin_target_id"
_TARGET_NAME  = "_add_admin_target_name"
_SELECTED     = "_add_admin_selected_perms"


# ── Helpers ───────────────────────────────────────────────────────────

def _perm_keyboard(excluded: list[str]) -> InlineKeyboardMarkup:
    """Inline keyboard with permissions not yet selected."""
    available = [k for k in ALL_PERM_KEYS if k not in excluded]
    rows = []
    for key in available:
        rows.append([InlineKeyboardButton(
            f"  {PERMISSIONS[key]}  ",
            callback_data=f"perm:{key}",
        )])
    rows.append([InlineKeyboardButton("🚫 Cancel", callback_data="add_admin_cancel")])
    return InlineKeyboardMarkup(rows)


def _mono_perm_list(excluded: list[str]) -> str:
    available = [PERMISSIONS[k] for k in ALL_PERM_KEYS if k not in excluded]
    return "\n".join(f"• `{p}`" for p in available)


# ── Entry point ───────────────────────────────────────────────────────

async def entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()

    chat_id = int(query.data.split(":")[1])
    context.user_data[_CHAT_ID]     = chat_id
    context.user_data[_TARGET_ID]   = None
    context.user_data[_TARGET_NAME] = None
    context.user_data[_SELECTED]    = []

    try:
        chat = await context.bot.get_chat(chat_id)
        chat_title = chat.title or str(chat_id)
    except Exception:
        chat_title = str(chat_id)

    await query.edit_message_text(
        f"👑 *Add Admin — {chat_title}*\n\n"
        "Please send the *@username* or *user ID* of the person you want to promote.\n\n"
        "_(The user must already be a member of the channel.)_",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🚫 Cancel", callback_data="add_admin_cancel")],
        ]),
    )
    return WAITING_FOR_USER


# ── Step 1: receive user input ────────────────────────────────────────

async def receive_user(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = update.message.text.strip()
    chat_id: int = context.user_data[_CHAT_ID]

    await update.message.delete()

    # ── Resolve the user ─────────────────────────────────────────────
    _cancel_kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("🚫 Cancel", callback_data="add_admin_cancel")],
    ])

    text_stripped = text.strip().lstrip("@")
    is_numeric    = text_stripped.lstrip("-").isdigit()

    try:
        if is_numeric:
            # Plain numeric user ID (e.g. "123456789" or "-100…" for a channel)
            user_id     = int(text_stripped)
            chat_member = await context.bot.get_chat_member(chat_id, user_id)
        else:
            # Username — two-step: resolve to user_id via getChat, then
            # confirm membership via getChatMember.
            username = text_stripped          # already stripped of leading @
            try:
                resolved    = await context.bot.get_chat(f"@{username}")
                user_id     = resolved.id
                chat_member = await context.bot.get_chat_member(chat_id, user_id)
            except TelegramError:
                # getChat can fail for users whose profile the bot hasn't seen
                # yet.  Give the owner a clear, actionable error.
                await context.bot.send_message(
                    update.effective_chat.id,
                    f"❌ Could not resolve <b>@{username}</b>.\n\n"
                    "Telegram does not always let bots look up users by username. "
                    "Please send the person's <b>numeric User ID</b> instead.\n\n"
                    "💡 The user can find their ID by messaging "
                    "<a href=\"https://t.me/userinfobot\">@userinfobot</a>.",
                    parse_mode="HTML",
                    reply_markup=_cancel_kb,
                    disable_web_page_preview=True,
                )
                return WAITING_FOR_USER

    except TelegramError as exc:
        logger.warning("Could not resolve user from input %r: %s", text, exc)
        await context.bot.send_message(
            update.effective_chat.id,
            "❌ Could not find that user. Please check the ID or username and try again.",
            reply_markup=_cancel_kb,
        )
        return WAITING_FOR_USER

    # ── Validate membership ───────────────────────────────────────────
    if chat_member.status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER):
        await context.bot.send_message(
            update.effective_chat.id,
            "⚠️ That user is already an administrator in this channel.",
            reply_markup=_cancel_kb,
        )
        return WAITING_FOR_USER

    if chat_member.status in (ChatMemberStatus.LEFT, ChatMemberStatus.BANNED):
        await context.bot.send_message(
            update.effective_chat.id,
            "⚠️ That user is not a member of the channel.\n"
            "They must join the channel first before being promoted.",
            reply_markup=_cancel_kb,
        )
        return WAITING_FOR_USER

    user = chat_member.user
    display_name = f"@{user.username}" if user.username else user.full_name

    context.user_data[_TARGET_ID]   = user.id
    context.user_data[_TARGET_NAME] = display_name

    perm_list = _mono_perm_list([])

    await context.bot.send_message(
        update.effective_chat.id,
        f"✅ Found: *{display_name}*\n\n"
        "Select the permissions to grant, *one at a time*.\n"
        "Tap a permission below to add it:\n\n"
        f"{perm_list}",
        parse_mode="Markdown",
        reply_markup=_perm_keyboard([]),
    )
    return SELECTING_PERMISSION


# ── Step 2: owner taps a permission ──────────────────────────────────

async def select_permission(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()

    perm_key  = query.data.split(":", 1)[1]
    selected: list = context.user_data.setdefault(_SELECTED, [])

    if perm_key not in selected:
        selected.append(perm_key)

    label = PERMISSIONS[perm_key]
    chosen_labels = [PERMISSIONS[k] for k in selected]
    chosen_str = "\n".join(f"  ✅ `{p}`" for p in chosen_labels)

    await query.edit_message_text(
        f"*Permission added:* `{label}`\n\n"
        f"*Selected so far:*\n{chosen_str}\n\n"
        "Do you want to add another permission?",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("➕ Add More Permissions", callback_data="perm_add_more")],
            [InlineKeyboardButton("✅ Done",                callback_data="perm_done")],
        ]),
    )
    return CONFIRM_MORE


# ── Step 3a: add more ─────────────────────────────────────────────────

async def add_more(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()

    selected: list = context.user_data.get(_SELECTED, [])
    remaining = [k for k in ALL_PERM_KEYS if k not in selected]

    if not remaining:
        await query.edit_message_text(
            "All available permissions have been selected. Tap *Done* to promote.",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("✅ Done", callback_data="perm_done")],
            ]),
        )
        return CONFIRM_MORE

    perm_list = _mono_perm_list(selected)
    await query.edit_message_text(
        f"Select another permission:\n\n{perm_list}",
        parse_mode="Markdown",
        reply_markup=_perm_keyboard(selected),
    )
    return SELECTING_PERMISSION


# ── Step 3b: done — promote ───────────────────────────────────────────

async def finalize(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()

    chat_id      = context.user_data[_CHAT_ID]
    user_id      = context.user_data[_TARGET_ID]
    display_name = context.user_data[_TARGET_NAME]
    selected     = context.user_data.get(_SELECTED, [])

    if not selected:
        await query.edit_message_text(
            "⚠️ No permissions were selected. Please select at least one.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 Go Back", callback_data="perm_add_more")],
                [InlineKeyboardButton("🚫 Cancel",  callback_data="add_admin_cancel")],
            ]),
        )
        return CONFIRM_MORE

    # Perform promotion
    await query.edit_message_text("⏳ Promoting admin…")

    success = await promote_admin(context.bot, chat_id, user_id, selected)

    if success:
        chosen_labels = [PERMISSIONS[k] for k in selected]
        perms_str = "\n".join(f"  ✅ `{p}`" for p in chosen_labels)

        # Save to DB so monitoring knows this was bot-promoted
        await database.add_promoted_admin(chat_id, user_id, display_name, selected)

        try:
            chat = await context.bot.get_chat(chat_id)
            chat_title = chat.title or str(chat_id)
        except Exception:
            chat_title = str(chat_id)

        await query.edit_message_text(
            f"✅ *{display_name}* has been promoted in *{chat_title}*\n\n"
            f"*Granted permissions:*\n{perms_str}\n\n"
            "The bot is now monitoring this admin. "
            "If they accept any join request, they will be immediately demoted.",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("📊 Dashboard", callback_data="dashboard")],
            ]),
        )
    else:
        await query.edit_message_text(
            "❌ Promotion failed. Make sure the bot has the *Add New Admins* permission.",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("📊 Dashboard", callback_data="dashboard")],
            ]),
        )

    _clear(context)
    return ConversationHandler.END


# ── Cancel ────────────────────────────────────────────────────────────

async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    _clear(context)
    await query.edit_message_text(
        "❌ Operation cancelled.",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("📊 Dashboard", callback_data="dashboard")],
        ]),
    )
    return ConversationHandler.END


def _clear(context: ContextTypes.DEFAULT_TYPE) -> None:
    for key in (_CHAT_ID, _TARGET_ID, _TARGET_NAME, _SELECTED):
        context.user_data.pop(key, None)


# ── Build the ConversationHandler ─────────────────────────────────────

def build_add_admin_conv() -> ConversationHandler:
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(entry, pattern=r"^add_admin:-?\d+$"),
        ],
        states={
            WAITING_FOR_USER: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, receive_user),
                CallbackQueryHandler(cancel, pattern="^add_admin_cancel$"),
            ],
            SELECTING_PERMISSION: [
                CallbackQueryHandler(select_permission, pattern=r"^perm:[a-z_]+$"),
                CallbackQueryHandler(cancel, pattern="^add_admin_cancel$"),
            ],
            CONFIRM_MORE: [
                CallbackQueryHandler(add_more,  pattern="^perm_add_more$"),
                CallbackQueryHandler(finalize,  pattern="^perm_done$"),
                CallbackQueryHandler(cancel,    pattern="^add_admin_cancel$"),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(cancel, pattern="^add_admin_cancel$"),
        ],
    )

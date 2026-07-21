"""
/start handler — intro message + "Add Me to Your Channel" button.
"""

from __future__ import annotations

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

import database
from logger import get_logger
from services.permissions import build_add_url

logger = get_logger(__name__)

INTRO = (
    "🤖 *Admin Guard Bot*\n\n"
    "This bot protects your Telegram channel with one iron rule:\n\n"
    "👉 *If any administrator accepts even a single pending join request — "
    "they are immediately demoted.*\n\n"
    "━━━━━━━━━━━━━━━━━━━━\n\n"
    "*How it works*\n"
    "1\\. Add this bot as a full administrator in your channel\n"
    "2\\. Promote admins *through this bot* \\(not manually\\)\n"
    "3\\. The bot monitors all admins 24/7\n"
    "4\\. The moment any admin approves a join request → instant demotion\n\n"
    "━━━━━━━━━━━━━━━━━━━━\n\n"
    "*Before adding the bot, please:*\n"
    "• Remove all existing administrators from your channel\n"
    "• Grant the bot *every* administrator permission when prompted\n\n"
    "*Required permissions include:*\n"
    "`Add New Admins, Invite Users via Link, Ban Users,\n"
    "Unban Users, Delete Messages, Manage Chat,\n"
    "Manage Video Chats, Restrict Members,\n"
    "Change Channel Info, Post Messages,\n"
    "Edit Messages, Pin Messages, Post/Edit/Delete Stories,\n"
    "Anonymous Admin`\n\n"
    "Tap the button below to get started\\."
)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id = update.effective_user.id
    me = await context.bot.get_me()
    add_url = build_add_url(me.username)

    channels = await database.get_channels(user_id)

    buttons = [[InlineKeyboardButton("➕ Add Me to Your Channel", url=add_url)]]
    if channels:
        buttons.append([InlineKeyboardButton("📊 Open Dashboard", callback_data="dashboard")])

    await update.message.reply_text(
        INTRO,
        parse_mode="MarkdownV2",
        reply_markup=InlineKeyboardMarkup(buttons),
    )
    logger.info("Sent /start intro to user %d", user_id)

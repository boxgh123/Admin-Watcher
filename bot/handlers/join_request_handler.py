"""
Join Request Handler
====================
Fires when a user submits a join request for any channel/group where
the bot is an administrator.

Responsibility:
    Record the request in the tracker so that, if an admin later
    approves it, the member-update handler can identify the approval
    and trigger demotion.

The bot does NOT approve or decline the request here — that decision
belongs to the channel admins (and we watch them).
"""

from __future__ import annotations

from telegram import Update
from telegram.ext import ContextTypes

from logger import get_logger
from services.request_tracker import request_tracker

logger = get_logger(__name__)


async def handle_join_request(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Track every incoming join request."""
    req = update.chat_join_request
    if req is None:
        return

    chat_id = req.chat.id
    chat_title = req.chat.title or str(chat_id)
    user_id = req.from_user.id
    user_name = req.from_user.full_name

    request_tracker.add(chat_id, user_id)

    logger.info(
        "Join request tracked — chat: '%s' (%d) | user: '%s' (%d) | "
        "total pending in chat: %d",
        chat_title,
        chat_id,
        user_name,
        user_id,
        request_tracker.pending_count(chat_id),
    )

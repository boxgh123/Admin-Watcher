"""
Background polling monitor — the reliable fallback for join-request detection.

Why this exists
---------------
Telegram channels do NOT reliably deliver chat_member updates to bots.
The update can arrive late, be omitted entirely, or carry an anonymous
channel entity as from_user instead of the actual human admin.

This monitor polls every POLL_INTERVAL seconds.  For every pending join
request stored in the DB it calls getChatMember to see if the user has
become a full member.  If they have, the join request was approved, and
we immediately demote all bot-promoted admins in that channel.

Deduplication with the chat_member update handler
--------------------------------------------------
database.consume_join_request() is an atomic SQL DELETE that returns
True only if the row existed and was just deleted.  Both this monitor
and the update handler call it; whichever fires first gets True and
performs the demotion — the other silently skips.
"""

from __future__ import annotations

import asyncio

from telegram import Bot
from telegram.constants import ChatMemberStatus
from telegram.error import TelegramError

import database
from logger import get_logger
from services.enforcement import demote_all_bot_admins
from services.request_tracker import request_tracker

logger = get_logger(__name__)

POLL_INTERVAL = 8   # seconds between full sweeps


async def run_monitor(bot: Bot) -> None:
    """
    Infinite loop — launch once with asyncio.create_task() from post_init.
    """
    logger.info("Join-request monitor started (polling every %ds).", POLL_INTERVAL)
    while True:
        try:
            await _sweep(bot)
        except Exception as exc:
            logger.error("Monitor sweep error: %s", exc, exc_info=True)
        await asyncio.sleep(POLL_INTERVAL)


async def _sweep(bot: Bot) -> None:
    """Check every persisted pending join request once."""
    pending = await database.get_all_join_requests()
    if not pending:
        return

    for chat_id, user_ids in pending.items():
        for user_id in list(user_ids):
            await _check_one(bot, chat_id, user_id)


async def _check_one(bot: Bot, chat_id: int, user_id: int) -> None:
    try:
        member = await bot.get_chat_member(chat_id, user_id)
    except TelegramError as exc:
        msg = str(exc).lower()
        if any(k in msg for k in ("not found", "user not found", "chat not found", "deactivated")):
            # Stale record — clean up
            request_tracker.consume(chat_id, user_id)
            await database.remove_join_request(chat_id, user_id)
            logger.debug("Removed stale join request: chat=%d user=%d (%s)", chat_id, user_id, exc)
        # Network / rate-limit errors — skip this cycle silently
        return

    if member.status not in (
        ChatMemberStatus.MEMBER,
        ChatMemberStatus.ADMINISTRATOR,
        ChatMemberStatus.OWNER,
    ):
        return  # Still pending — nothing to do yet

    # The user is now a member — their join request was approved.
    # Use DB delete as the atomic claim so only one path triggers demotion.
    was_pending = await database.consume_join_request(chat_id, user_id)
    if not was_pending:
        return  # Already handled by the chat_member update handler

    # Sync the in-memory tracker
    request_tracker.consume(chat_id, user_id)

    logger.warning(
        "MONITOR — join request approved: user %d is now MEMBER in chat %d. "
        "Demoting all bot-promoted admins.",
        user_id, chat_id,
    )

    approved_name = (
        f"@{member.user.username}" if member.user.username
        else member.user.full_name
    )
    await demote_all_bot_admins(
        bot, chat_id,
        triggered_by=f"join request approved for {approved_name} (detected by monitor)",
    )

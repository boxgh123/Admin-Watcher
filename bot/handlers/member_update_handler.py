"""
Chat Member Update Handler — the enforcement core.

Detection logic
---------------
1. New member status must be "member" (joined / approved).
2. The user must have had a tracked pending join request.
   → Together these mean an admin just approved the request.
3. The approver is identified from update.chat_member.from_user.
4. Skip demotion if the approver is the bot itself.
5. Demote immediately via admin_manager.demote_admin().
6. Remove from promoted_admins DB so the record stays clean.
7. Optionally DM the channel owner about the event.
"""

from __future__ import annotations

from telegram import Update
from telegram.constants import ChatMemberStatus
from telegram.ext import ContextTypes

import database
from logger import get_logger
from services.admin_manager import demote_admin
from services.request_tracker import request_tracker

logger = get_logger(__name__)


async def handle_member_update(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    evt = update.chat_member
    if evt is None:
        return

    new_member     = evt.new_chat_member
    affected_user  = new_member.user
    approving_user = evt.from_user
    chat           = evt.chat
    chat_title     = chat.title or str(chat.id)

    # ── 1. Only act on full-member transitions ────────────────────────
    if new_member.status != ChatMemberStatus.MEMBER:
        return

    # ── 2. Was there a tracked pending join request? ──────────────────
    if not request_tracker.consume(chat.id, affected_user.id):
        return  # Direct add by admin — not our concern

    # ── 3. Never demote the bot itself ───────────────────────────────
    if approving_user.id == context.bot.id:
        logger.info(
            "Bot approved a request for '%s' (%d) in '%s' — skipping self-demotion.",
            affected_user.full_name, affected_user.id, chat_title,
        )
        return

    approver_display = (
        f"@{approving_user.username}" if approving_user.username
        else approving_user.full_name
    )

    logger.warning(
        "VIOLATION — Admin '%s' (%d) approved join request for '%s' (%d) "
        "in '%s' (%d). Demoting...",
        approver_display, approving_user.id,
        affected_user.full_name, affected_user.id,
        chat_title, chat.id,
    )

    # ── 4. Demote immediately ─────────────────────────────────────────
    success = await demote_admin(context.bot, chat.id, approving_user.id)

    if success:
        logger.info(
            "DEMOTED — '%s' (%d) in '%s' (%d).",
            approver_display, approving_user.id, chat_title, chat.id,
        )
        # Clean up DB record
        await database.remove_promoted_admin(chat.id, approving_user.id)

        # Notify the channel owner
        owner_id = await database.get_channel_owner(chat.id)
        if owner_id:
            try:
                await context.bot.send_message(
                    owner_id,
                    f"🚨 *Admin demoted automatically*\n\n"
                    f"📢 Channel: *{chat_title}*\n"
                    f"👤 Admin: *{approver_display}*\n\n"
                    f"They accepted a join request from *{affected_user.full_name}* "
                    f"and have been immediately demoted.",
                    parse_mode="Markdown",
                )
            except Exception as exc:
                logger.warning("Could not notify owner %d: %s", owner_id, exc)
    else:
        logger.error(
            "FAILED to demote '%s' (%d) in '%s' (%d). Manual action required.",
            approver_display, approving_user.id, chat_title, chat.id,
        )
        owner_id = await database.get_channel_owner(chat.id)
        if owner_id:
            try:
                await context.bot.send_message(
                    owner_id,
                    f"⚠️ *Demotion failed*\n\n"
                    f"📢 Channel: *{chat_title}*\n"
                    f"👤 Admin: *{approver_display}* accepted a join request "
                    f"but the bot *could not demote them*.\n\n"
                    f"Please check the bot's permissions and demote them manually.",
                    parse_mode="Markdown",
                )
            except Exception as exc:
                logger.warning("Could not notify owner %d: %s", owner_id, exc)

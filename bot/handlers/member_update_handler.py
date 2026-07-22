"""
Chat Member Update Handler — real-time enforcement.

Fires when Telegram delivers a chat_member update showing someone
becoming a full MEMBER of a managed channel.

Decision tree
-------------
1.  Not a managed channel (bot not admin here) → skip.
2.  Approver is the bot itself → clean up any tracker record, skip.
3.  Approver is a bot-promoted admin → demote them immediately.
    This covers BOTH:
      • Join requests tracked by the bot (new, after bot became admin).
      • Pre-existing join requests (submitted before bot was admin) —
        we don't need a tracker record because we identify the approver
        directly from from_user.
4.  Approver is NOT a bot-promoted admin (channel owner, or an anonymous
    channel entity hiding the real approver):
      • If the joining user was in our tracker/DB → demote ALL
        bot-promoted admins (someone approved a tracked request but we
        can't tell which admin did it).
      • Otherwise → ignore (likely a legitimate direct add by the owner).

The polling monitor (services/monitor.py) runs in parallel and is the
primary reliable enforcement path. This handler is the fast path (instant
response when the update is delivered).
"""

from __future__ import annotations

from telegram import Update
from telegram.constants import ChatMemberStatus
from telegram.ext import ContextTypes

import database
from logger import get_logger
from services.admin_manager import demote_admin
from services.enforcement import demote_all_bot_admins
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

    # ── Only act when someone becomes a full member ───────────────────
    if new_member.status != ChatMemberStatus.MEMBER:
        return

    # ── Only act on channels we actually manage ───────────────────────
    owner_id = await database.get_channel_owner(chat.id)
    if owner_id is None:
        return

    approver_display = (
        f"@{approving_user.username}" if approving_user.username
        else approving_user.full_name
    )

    logger.info(
        "chat_member → MEMBER | chat='%s'(%d) | user='%s'(%d) | "
        "approved_by='%s'(%d)",
        chat_title, chat.id,
        affected_user.full_name, affected_user.id,
        approver_display, approving_user.id,
    )

    # ── Case 1: bot approved this itself ─────────────────────────────
    if approving_user.id == context.bot.id:
        request_tracker.consume(chat.id, affected_user.id)
        await database.remove_join_request(chat.id, affected_user.id)
        logger.debug("Bot itself approved user %d in chat %d — skipping.", affected_user.id, chat.id)
        return

    # ── Case 2: approver is a bot-promoted admin ──────────────────────
    # Works for BOTH tracked and pre-existing (untracked) join requests.
    approver_is_bot_admin = await database.is_bot_promoted(chat.id, approving_user.id)

    if approver_is_bot_admin:
        # Clean up tracker / DB if this user was tracked
        request_tracker.consume(chat.id, affected_user.id)
        await database.consume_join_request(chat.id, affected_user.id)

        logger.warning(
            "VIOLATION — bot-promoted admin '%s'(%d) approved '%s'(%d) "
            "in '%s'(%d). Demoting immediately.",
            approver_display, approving_user.id,
            affected_user.full_name, affected_user.id,
            chat_title, chat.id,
        )

        success = await demote_admin(context.bot, chat.id, approving_user.id)

        if success:
            logger.warning(
                "DEMOTED '%s'(%d) in '%s'(%d).",
                approver_display, approving_user.id, chat_title, chat.id,
            )
            await database.remove_promoted_admin(chat.id, approving_user.id)
            msg = (
                f"🚨 <b>Admin demoted automatically</b>\n\n"
                f"📢 Channel: <b>{chat_title}</b>\n"
                f"👤 Admin: <b>{approver_display}</b>\n\n"
                f"They accepted a join request from "
                f"<b>{affected_user.full_name}</b> and were immediately demoted."
            )
        else:
            logger.error(
                "FAILED to demote '%s'(%d) in '%s'(%d).",
                approver_display, approving_user.id, chat_title, chat.id,
            )
            msg = (
                f"⚠️ <b>Demotion failed</b>\n\n"
                f"📢 Channel: <b>{chat_title}</b>\n"
                f"👤 <b>{approver_display}</b> accepted a join request from "
                f"<b>{affected_user.full_name}</b>, but the bot could not demote them.\n\n"
                f"Please demote them manually and verify the bot has "
                f"<b>Add New Admins</b> permission."
            )

        try:
            await context.bot.send_message(owner_id, msg, parse_mode="HTML")
        except Exception as exc:
            logger.warning("Could not DM owner %d: %s", owner_id, exc)
        return

    # ── Case 3: approver is NOT a bot-promoted admin ──────────────────
    # Could be the channel owner or an anonymous channel entity.
    # Only act if the joining user was in our tracker (tracked join request).
    was_tracked = request_tracker.consume(chat.id, affected_user.id)
    if not was_tracked:
        was_tracked = await database.consume_join_request(chat.id, affected_user.id)

    if was_tracked:
        logger.warning(
            "VIOLATION — tracked join request for '%s'(%d) was approved by "
            "unidentifiable actor '%s'(%d) in '%s'(%d). Demoting all bot-admins.",
            affected_user.full_name, affected_user.id,
            approver_display, approving_user.id,
            chat_title, chat.id,
        )
        await demote_all_bot_admins(
            context.bot, chat.id,
            triggered_by=(
                f"{approver_display} approved {affected_user.full_name} "
                f"(approver identity could not be confirmed)"
            ),
        )
    else:
        # Untracked join and approver is not our admin — probably owner
        # adding a trusted person directly. Ignore.
        logger.debug(
            "Untracked member join by non-bot-admin '%s'(%d) in '%s'(%d) — ignored.",
            approver_display, approving_user.id, chat_title, chat.id,
        )

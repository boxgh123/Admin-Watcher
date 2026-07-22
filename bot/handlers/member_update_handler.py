"""
Chat Member Update Handler — real-time enforcement.

Logic
-----
When Telegram delivers a chat_member update where a user becomes MEMBER:

  1. Skip if this is not a monitored channel (bot not admin here).
  2. Skip if from_user is the bot itself.
  3. If from_user is a bot-promoted admin → demote them immediately.
     (Covers both tracked join requests AND pre-existing ones that
      arrived before the bot was an admin — no tracker check needed.)
  4. If from_user is NOT a bot-promoted admin (e.g. the channel owner,
     or an anonymous channel entity that hides the real approver):
       - If the joining user WAS in our request tracker → demote ALL
         bot-promoted admins (someone approved a tracked request but we
         can't tell who).
       - Otherwise → ignore (likely a direct add by the owner).

The polling monitor in services/monitor.py is the reliable fallback for
cases where Telegram never delivers this update at all.
"""

from __future__ import annotations

from telegram import Update
from telegram.constants import ChatMemberStatus
from telegram.ext import ContextTypes

import database
from logger import get_logger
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
        return   # Bot isn't managing this channel

    approver_display = (
        f"@{approving_user.username}" if approving_user.username
        else approving_user.full_name
    )

    logger.debug(
        "MEMBER joined — chat='%s'(%d) user='%s'(%d) approved_by='%s'(%d)",
        chat_title, chat.id,
        affected_user.full_name, affected_user.id,
        approver_display, approving_user.id,
    )

    # ── Skip the bot's own approvals ──────────────────────────────────
    if approving_user.id == context.bot.id:
        # Bot accepted this directly — clean tracker/DB and move on
        request_tracker.consume(chat.id, affected_user.id)
        await database.remove_join_request(chat.id, affected_user.id)
        return

    # ── Check if the approver is a bot-promoted admin ─────────────────
    approver_is_bot_admin = await database.is_bot_promoted(
        chat.id, approving_user.id
    )

    if approver_is_bot_admin:
        # Clean up tracker/DB for this user (whether tracked or not)
        request_tracker.consume(chat.id, affected_user.id)
        await database.consume_join_request(chat.id, affected_user.id)

        logger.warning(
            "VIOLATION — bot-promoted admin '%s'(%d) approved membership "
            "for '%s'(%d) in '%s'(%d). Demoting.",
            approver_display, approving_user.id,
            affected_user.full_name, affected_user.id,
            chat_title, chat.id,
        )

        # Demote just this admin
        from services.admin_manager import demote_admin
        success = await demote_admin(context.bot, chat.id, approving_user.id)
        if success:
            logger.warning(
                "DEMOTED '%s'(%d) in '%s'(%d).",
                approver_display, approving_user.id, chat_title, chat.id,
            )
            await database.remove_promoted_admin(chat.id, approving_user.id)

            try:
                await context.bot.send_message(
                    owner_id,
                    f"🚨 <b>Admin demoted automatically</b>\n\n"
                    f"📢 Channel: <b>{chat_title}</b>\n"
                    f"👤 Admin: <b>{approver_display}</b>\n\n"
                    f"They accepted a membership request from "
                    f"<b>{affected_user.full_name}</b> and were immediately demoted.",
                    parse_mode="HTML",
                )
            except Exception as exc:
                logger.warning("Could not DM owner %d: %s", owner_id, exc)
        else:
            logger.error(
                "FAILED to demote '%s'(%d) in '%s'(%d).",
                approver_display, approving_user.id, chat_title, chat.id,
            )
            try:
                await context.bot.send_message(
                    owner_id,
                    f"⚠️ <b>Demotion failed</b>\n\n"
                    f"📢 Channel: <b>{chat_title}</b>\n"
                    f"👤 <b>{approver_display}</b> accepted a request but "
                    f"the bot could not demote them.\n\n"
                    f"Please demote them manually and check bot permissions.",
                    parse_mode="HTML",
                )
            except Exception as exc:
                logger.warning("Could not DM owner %d: %s", owner_id, exc)
        return

    # ── Approver is not a bot-promoted admin (owner / anonymous) ─────
    # If the joining user had a tracked pending request, someone approved
    # it but we can't identify who — demote all bot-promoted admins.
    was_tracked = request_tracker.consume(chat.id, affected_user.id)
    if not was_tracked:
        # Also check DB (covers post-restart state)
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
                f"(approver identity unconfirmed)"
            ),
        )
    else:
        logger.debug(
            "Untracked member join by non-bot-admin '%s'(%d) in '%s'(%d) — ignoring.",
            approver_display, approving_user.id, chat_title, chat.id,
        )

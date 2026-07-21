"""
Chat Member Update Handler — the enforcement core.

Detection logic
---------------
1. New member status must be "member" (joined / approved).
2. The user must have a tracked pending join request (in-memory OR DB).
   → Together these mean a join request was just approved.
3. Remove the request from both tracker and DB immediately.
4. Identify the approver from update.chat_member.from_user.
5. Skip demotion if the approver is the bot itself.
6. If the approver is a known bot-promoted admin → demote that specific admin.
7. If the approver cannot be identified (e.g. anonymous channel action) →
   demote ALL bot-promoted admins in the channel as a safety measure.
8. Notify the channel owner via DM in every case.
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

    logger.debug(
        "chat_member update: chat='%s' (%d) | user='%s' (%d) → MEMBER | "
        "from_user='%s' (%d)",
        chat_title, chat.id,
        affected_user.full_name, affected_user.id,
        approving_user.username or approving_user.full_name, approving_user.id,
    )

    # ── 2. Was there a tracked pending join request? ──────────────────
    # Check in-memory tracker first; fall back to DB for cases where
    # the bot restarted between the join request arriving and approval.
    was_tracked = request_tracker.consume(chat.id, affected_user.id)

    if not was_tracked:
        # Not in memory — check the DB (covers post-restart scenarios)
        pending = await database.get_all_join_requests()
        if affected_user.id not in pending.get(chat.id, set()):
            logger.debug(
                "No tracked join request for user %d in chat %d — skipping.",
                affected_user.id, chat.id,
            )
            return  # Direct add by admin — not our concern

    # Remove from DB regardless of whether it was in memory
    await database.remove_join_request(chat.id, affected_user.id)

    # ── 3. Never demote the bot itself ───────────────────────────────
    if approving_user.id == context.bot.id:
        logger.info(
            "Bot approved request for '%s' (%d) in '%s' — skipping self-demotion.",
            affected_user.full_name, affected_user.id, chat_title,
        )
        return

    approver_display = (
        f"@{approving_user.username}" if approving_user.username
        else approving_user.full_name
    )

    logger.warning(
        "VIOLATION — '%s' (%d) approved join request for '%s' (%d) in '%s' (%d). "
        "Checking if approver is a bot-promoted admin…",
        approver_display, approving_user.id,
        affected_user.full_name, affected_user.id,
        chat_title, chat.id,
    )

    # ── 4. Try to demote the specific approver ────────────────────────
    approver_is_bot_promoted = await database.is_bot_promoted(
        chat.id, approving_user.id
    )

    if approver_is_bot_promoted:
        await _demote_one(
            context, chat.id, chat_title,
            approving_user.id, approver_display,
            affected_user.full_name,
        )
    else:
        # The approver is either not in our DB (e.g. the owner, an anonymous
        # channel entity, or someone promoted outside the bot).
        # Safety fallback: demote ALL bot-promoted admins in this channel.
        logger.warning(
            "Approver %d is not a bot-promoted admin in chat %d — "
            "demoting ALL bot-promoted admins as safety measure.",
            approving_user.id, chat.id,
        )
        await _demote_all(
            context, chat.id, chat_title,
            approver_display, affected_user.full_name,
        )


# ── Helpers ───────────────────────────────────────────────────────────

async def _demote_one(
    context,
    chat_id: int,
    chat_title: str,
    admin_id: int,
    admin_display: str,
    approved_user_name: str,
) -> None:
    success = await demote_admin(context.bot, chat_id, admin_id)

    if success:
        logger.info("DEMOTED '%s' (%d) in '%s' (%d).", admin_display, admin_id, chat_title, chat_id)
        await database.remove_promoted_admin(chat_id, admin_id)

    owner_id = await database.get_channel_owner(chat_id)
    if not owner_id:
        return

    if success:
        msg = (
            f"🚨 <b>Admin demoted automatically</b>\n\n"
            f"📢 Channel: <b>{chat_title}</b>\n"
            f"👤 Admin: <b>{admin_display}</b>\n\n"
            f"They accepted a join request from <b>{approved_user_name}</b> "
            f"and have been immediately demoted."
        )
    else:
        logger.error("FAILED to demote '%s' (%d) in '%s' (%d).", admin_display, admin_id, chat_title, chat_id)
        msg = (
            f"⚠️ <b>Demotion failed</b>\n\n"
            f"📢 Channel: <b>{chat_title}</b>\n"
            f"👤 Admin: <b>{admin_display}</b> accepted a join request "
            f"but the bot <b>could not demote them</b>.\n\n"
            f"Please check the bot's permissions and demote them manually."
        )

    try:
        await context.bot.send_message(owner_id, msg, parse_mode="HTML")
    except Exception as exc:
        logger.warning("Could not notify owner %d: %s", owner_id, exc)


async def _demote_all(
    context,
    chat_id: int,
    chat_title: str,
    approver_display: str,
    approved_user_name: str,
) -> None:
    """Demote every bot-promoted admin in the channel."""
    admins = await database.get_promoted_admins(chat_id)
    if not admins:
        logger.info("No bot-promoted admins to demote in chat %d.", chat_id)
        return

    demoted: list[str] = []
    failed:  list[str] = []

    for admin in admins:
        admin_id      = admin["user_id"]
        admin_display = admin.get("display_name") or str(admin_id)
        success = await demote_admin(context.bot, chat_id, admin_id)
        if success:
            logger.info("DEMOTED (fallback) '%s' (%d) in '%s' (%d).", admin_display, admin_id, chat_title, chat_id)
            await database.remove_promoted_admin(chat_id, admin_id)
            demoted.append(admin_display)
        else:
            logger.error("FAILED to demote (fallback) '%s' (%d) in '%s' (%d).", admin_display, admin_id, chat_title, chat_id)
            failed.append(admin_display)

    owner_id = await database.get_channel_owner(chat_id)
    if not owner_id:
        return

    demoted_str = ", ".join(demoted) if demoted else "none"
    failed_str  = ", ".join(failed)  if failed  else "none"

    msg = (
        f"🚨 <b>Join request approved — admins demoted</b>\n\n"
        f"📢 Channel: <b>{chat_title}</b>\n"
        f"⚡ Triggered by: <b>{approver_display}</b> approving "
        f"<b>{approved_user_name}</b>\n\n"
        f"✅ Demoted: {demoted_str}\n"
    )
    if failed:
        msg += f"❌ Could not demote: {failed_str} — please remove them manually."

    try:
        await context.bot.send_message(owner_id, msg, parse_mode="HTML")
    except Exception as exc:
        logger.warning("Could not notify owner %d: %s", owner_id, exc)

"""
Chat Member Update Handler
==========================
Fires whenever *any* member's status changes inside a monitored chat.

Detection logic:
    1. The affected user's new status must be "member" (full member).
    2. The affected user must have had a tracked pending join request.
       Both conditions together mean an admin just approved that request.
    3. The approving admin (update.chat_member.from_user) is identified.
    4. We skip demotion only when the approver is the bot itself (to avoid
       self-demotion when the bot is used for legitimate auto-approvals).
    5. Otherwise, demote_admin() strips all the approving admin's privileges.

Why track pending requests at all?
    A plain "user became a member" update could also mean an admin
    manually added someone (bypass of the join-request flow). Tracking
    the request lets us distinguish the two cases accurately.
"""

from __future__ import annotations

from telegram import Update, ChatMemberUpdated
from telegram.constants import ChatMemberStatus
from telegram.ext import ContextTypes

from logger import get_logger
from services.admin_demote import demote_admin
from services.request_tracker import request_tracker

logger = get_logger(__name__)


async def handle_member_update(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Detect join-request approvals and demote the responsible admin."""

    member_update: ChatMemberUpdated | None = update.chat_member
    if member_update is None:
        return

    new_member = member_update.new_chat_member
    affected_user = new_member.user
    approving_user = member_update.from_user
    chat = member_update.chat
    chat_title = chat.title or str(chat.id)

    # ── 1. Only act on transitions to full-member status ──────────────
    if new_member.status != ChatMemberStatus.MEMBER:
        return

    # ── 2. Was there a tracked pending join request for this user? ─────
    was_pending = request_tracker.consume(chat.id, affected_user.id)
    if not was_pending:
        # The user was added directly by an admin, not via a join request.
        # This is outside our watch scope — do nothing.
        return

    # ── 3. Never demote the bot itself ────────────────────────────────
    if approving_user.id == context.bot.id:
        logger.info(
            "Bot approved join request for '%s' (%d) in '%s' — skipping self-demotion.",
            affected_user.full_name,
            affected_user.id,
            chat_title,
        )
        return

    approver_display = (
        f"@{approving_user.username}" if approving_user.username
        else approving_user.full_name
    )

    logger.warning(
        "POLICY VIOLATION — Admin '%s' (%d) approved a join request for "
        "'%s' (%d) in '%s' (%d). Initiating demotion.",
        approver_display,
        approving_user.id,
        affected_user.full_name,
        affected_user.id,
        chat_title,
        chat.id,
    )

    # ── 4. Demote the offending admin immediately ──────────────────────
    success = await demote_admin(context.bot, chat.id, approving_user.id)

    if success:
        logger.info(
            "SUCCESS — Admin '%s' (%d) has been demoted in '%s' (%d).",
            approver_display,
            approving_user.id,
            chat_title,
            chat.id,
        )
    else:
        logger.error(
            "FAILED — Could not demote admin '%s' (%d) in '%s' (%d). "
            "Manual intervention may be required.",
            approver_display,
            approving_user.id,
            chat_title,
            chat.id,
        )

"""
Admin promotion and demotion service.

All promotions go through promote_admin() so the bot is the one
doing the promotion — which means Telegram allows the bot to
demote those same admins later.
"""

from __future__ import annotations

from telegram import Bot
from telegram.error import TelegramError

from logger import get_logger

logger = get_logger(__name__)


async def promote_admin(
    bot: Bot,
    chat_id: int,
    user_id: int,
    permissions: list[str],
) -> bool:
    """
    Grant the given permissions to user_id in chat_id.
    permissions is a list of perm keys (e.g. ["can_invite_users", "can_delete_messages"]).
    """
    kwargs: dict = {}
    is_anon = False

    for perm in permissions:
        if perm == "is_anonymous":
            is_anon = True
        else:
            kwargs[perm] = True

    try:
        await bot.promote_chat_member(
            chat_id=chat_id,
            user_id=user_id,
            is_anonymous=is_anon,
            **kwargs,
        )
        logger.info(
            "Promoted user %d in chat %d | perms: %s",
            user_id, chat_id, permissions,
        )
        return True
    except TelegramError as exc:
        logger.error(
            "Failed to promote user %d in chat %d: %s",
            user_id, chat_id, exc,
        )
        return False


async def demote_admin(bot: Bot, chat_id: int, user_id: int) -> bool:
    """Strip every admin privilege from user_id in chat_id."""
    try:
        await bot.promote_chat_member(
            chat_id=chat_id,
            user_id=user_id,
            is_anonymous=False,
            can_manage_chat=False,
            can_post_messages=False,
            can_edit_messages=False,
            can_delete_messages=False,
            can_manage_video_chats=False,
            can_restrict_members=False,
            can_promote_members=False,
            can_change_info=False,
            can_invite_users=False,
            can_pin_messages=False,
            can_post_stories=False,
            can_edit_stories=False,
            can_delete_stories=False,
        )
        logger.info("Demoted admin %d in chat %d", user_id, chat_id)
        return True
    except TelegramError as exc:
        logger.error("Failed to demote admin %d in chat %d: %s", user_id, chat_id, exc)
        return False

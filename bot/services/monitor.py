"""
Background polling monitor — reliable enforcement fallback.

Why this exists
---------------
Telegram channels do NOT reliably deliver chat_member updates. This
monitor polls every POLL_INTERVAL seconds and is the primary enforcement
path for tracked join requests.

How it works
------------
For every pending join request stored in the DB:
  1. Call getChatMember to check if the user is now a full member.
  2. If yes → atomically claim the record via consume_join_request().
  3. Demote ALL bot-promoted admins in that channel immediately.

Deduplication
-------------
consume_join_request() is an atomic SQL DELETE. Both this monitor and
the chat_member update handler call it; whichever fires first gets True
and performs the demotion — the other silently skips.

Task lifecycle
--------------
The task reference is kept in a module-level set to prevent Python's GC
from silently discarding it between sweeps.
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

POLL_INTERVAL = 5   # seconds between full sweeps

# ── Task registry (prevents GC) ───────────────────────────────────────
_tasks: set[asyncio.Task] = set()


def start(bot: Bot) -> asyncio.Task:
    """
    Create and register the monitor task.  Call once from post_init.
    Returns the Task so the caller can also hold a reference if desired.
    """
    task = asyncio.create_task(_run(bot), name="join-request-monitor")
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return task


# ── Main loop ─────────────────────────────────────────────────────────

async def _run(bot: Bot) -> None:
    logger.info("Join-request monitor started (polling every %ds).", POLL_INTERVAL)
    sweep_n = 0
    while True:
        await asyncio.sleep(POLL_INTERVAL)
        sweep_n += 1
        try:
            hits = await _sweep(bot)
            # Log a heartbeat every 60 s so we can confirm it's alive
            if sweep_n % (60 // POLL_INTERVAL) == 0:
                pending_total = sum(
                    len(v) for v in (await database.get_all_join_requests()).values()
                )
                logger.info(
                    "Monitor heartbeat — sweep #%d | pending tracked requests: %d",
                    sweep_n, pending_total,
                )
            if hits:
                logger.info("Monitor sweep #%d — acted on %d approval(s).", sweep_n, hits)
        except asyncio.CancelledError:
            logger.info("Monitor task cancelled.")
            raise
        except Exception as exc:
            logger.error("Monitor sweep #%d error: %s", sweep_n, exc, exc_info=True)


# ── Sweep ─────────────────────────────────────────────────────────────

async def _sweep(bot: Bot) -> int:
    """
    Check every persisted pending join request.
    Returns the number of approvals detected this sweep.
    """
    pending = await database.get_all_join_requests()
    if not pending:
        return 0

    hits = 0
    for chat_id, user_ids in pending.items():
        for user_id in list(user_ids):
            if await _check_one(bot, chat_id, user_id):
                hits += 1
    return hits


async def _check_one(bot: Bot, chat_id: int, user_id: int) -> bool:
    """
    Check a single tracked user.  Returns True if an approval was detected.
    """
    try:
        member = await bot.get_chat_member(chat_id, user_id)
    except TelegramError as exc:
        err = str(exc).lower()
        # If the user/chat is gone entirely, clean up the stale record.
        if any(k in err for k in ("user not found", "chat not found",
                                   "bot was kicked", "deactivated",
                                   "invalid user", "user_not_participant")):
            request_tracker.consume(chat_id, user_id)
            await database.remove_join_request(chat_id, user_id)
            logger.debug(
                "Removed stale join-request record: chat=%d user=%d (%s)",
                chat_id, user_id, exc,
            )
        # All other errors (network, rate-limit) — skip this cycle.
        return False

    if member.status not in (
        ChatMemberStatus.MEMBER,
        ChatMemberStatus.ADMINISTRATOR,
        ChatMemberStatus.OWNER,
    ):
        return False   # Still pending or left — nothing to do yet

    # User is now a member → their join request was approved.
    # Atomic claim: returns True only if this sweep is the first to notice.
    was_pending = await database.consume_join_request(chat_id, user_id)
    if not was_pending:
        # Already handled by the chat_member update handler.
        request_tracker.consume(chat_id, user_id)   # keep tracker in sync
        return False

    request_tracker.consume(chat_id, user_id)

    approved_name = (
        f"@{member.user.username}" if member.user.username
        else member.user.full_name
    )

    logger.warning(
        "MONITOR — join request approved: '%s' (%d) is now MEMBER in chat %d. "
        "Demoting all bot-promoted admins.",
        approved_name, user_id, chat_id,
    )

    await demote_all_bot_admins(
        bot, chat_id,
        triggered_by=f"join request approved for {approved_name} (detected by polling monitor)",
    )
    return True

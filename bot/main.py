"""
Telegram Admin Guard Bot
========================
Entry point — builds the Application, registers all handlers, and starts
long-polling for updates.

Bot workflow
------------
1. The bot is added as an administrator to a Telegram channel/group.
   Required bot permissions:
     • Invite users via link  (to see / manage join requests)
     • Add admins             (to demote offending admins)

2. When a user submits a join request the bot records it in memory
   (join_request_handler.py).

3. When any chat member's status changes to "member", the bot checks
   whether that user had a pending join request (member_update_handler.py).
   If so, it identifies the admin who approved the request and
   immediately strips all their admin privileges (admin_demote.py).

The bot never approves join requests on its own — it only watches and
acts as an enforcement layer on top of the normal admin workflow.
"""

from __future__ import annotations

from telegram import Update
from telegram.ext import (
    Application,
    ChatJoinRequestHandler,
    ChatMemberHandler,
)

import config  # validates BOT_TOKEN at import time
from handlers.error_handler import handle_error
from handlers.join_request_handler import handle_join_request
from handlers.member_update_handler import handle_member_update
from logger import get_logger

logger = get_logger(__name__)


def build_application() -> Application:
    """Construct and configure the bot Application."""
    app = Application.builder().token(config.BOT_TOKEN).build()

    # ── Handler registration (order matters for overlapping filters) ───

    # Track every new join request so we can detect approvals later.
    app.add_handler(ChatJoinRequestHandler(handle_join_request))

    # Detect member-status changes in channels/groups (not bot's own status).
    # ChatMemberHandler.CHAT_MEMBER fires for other members' updates.
    app.add_handler(
        ChatMemberHandler(handle_member_update, ChatMemberHandler.CHAT_MEMBER)
    )

    # Catch-all error handler — keeps the bot alive on unexpected errors.
    app.add_error_handler(handle_error)

    return app


def main() -> None:
    logger.info("Starting Admin Guard Bot…")

    app = build_application()

    # Request the update types we need explicitly so Telegram filters
    # server-side and reduces unnecessary traffic.
    allowed_updates = [
        Update.CHAT_JOIN_REQUEST,
        Update.CHAT_MEMBER,
    ]

    logger.info("Bot is running. Polling for updates (Ctrl+C to stop).")
    app.run_polling(
        allowed_updates=allowed_updates,
        drop_pending_updates=True,  # ignore stale updates from before startup
    )


if __name__ == "__main__":
    main()

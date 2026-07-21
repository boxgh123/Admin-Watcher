"""
Global Error Handler
====================
Catches any exception raised inside a handler and logs it with a full
traceback, preventing the bot from crashing on unexpected errors.
"""

from __future__ import annotations

import traceback

from telegram import Update
from telegram.ext import ContextTypes

from logger import get_logger

logger = get_logger(__name__)


async def handle_error(
    update: object, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """Log the error and the update that caused it."""
    error = context.error
    if error is None:
        return

    tb_lines = traceback.format_exception(type(error), error, error.__traceback__)
    tb_string = "".join(tb_lines)

    # Log the offending update for traceability
    if isinstance(update, Update):
        logger.error(
            "Unhandled exception for update_id=%s:\n%s",
            update.update_id,
            tb_string,
        )
    else:
        logger.error("Unhandled exception:\n%s", tb_string)

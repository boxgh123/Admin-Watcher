# Telegram Admin Guard Bot

A Python Telegram bot that enforces a strict no-approval policy in channels: any admin who approves even a single join request is immediately demoted.

## Run & Operate

- `cd bot && python main.py` — run the bot (managed by the "Telegram Bot" workflow)
- Required secret: `BOT_TOKEN` — Telegram bot token from @BotFather

## Stack

- Python 3.13, python-telegram-bot 21.6 (async, long-polling)
- No database — pending requests are tracked in-process memory

## Where things live

```
bot/
├── main.py                        # Entry point, Application setup, handler registration
├── config.py                      # Env-var loading (fails loudly if BOT_TOKEN missing)
├── logger.py                      # Centralised logging config
├── requirements.txt               # Python dependencies
├── handlers/
│   ├── join_request_handler.py    # Tracks incoming join requests
│   ├── member_update_handler.py   # Detects approvals → triggers demotion
│   └── error_handler.py          # Global exception logger
└── services/
    ├── request_tracker.py         # Thread-safe in-memory pending-request store
    └── admin_demote.py            # Calls promoteChatMember with all flags=False
```

## Bot Workflow (event flow)

1. **User submits join request** → `chat_join_request` update fires →
   `handle_join_request` stores `(chat_id, user_id)` in `RequestTracker`.

2. **Admin approves the request** → `chat_member` update fires →
   `handle_member_update` checks:
   - New status is `member`? ✓
   - This user had a tracked pending request? ✓
   - Approver is not the bot itself? ✓
   → calls `demote_admin()` immediately.

3. **`demote_admin`** calls `bot.promote_chat_member(...)` with every privilege
   flag set to `False`, stripping all admin rights from the offending user.

## Required Bot Permissions (in the channel)

Add the bot as an admin with at least:
- **Invite users via link** — required to receive `chat_join_request` updates
- **Add admins** (`can_promote_members`) — required to demote other admins

## Architecture decisions

- **In-memory tracking only**: No DB is needed. If the bot restarts, requests submitted before restart won't be tracked — this is an acceptable trade-off for simplicity. Requests submitted after restart are tracked immediately.
- **consume() is atomic**: The `RequestTracker.consume()` method checks and removes in one locked operation to prevent double-demotion on duplicate updates.
- **Skip self-demotion**: The bot checks `approving_user.id == context.bot.id` before demoting, so it won't demote itself if it ever auto-approves a request.
- **All privilege flags explicit**: `promote_chat_member` is called with every known flag set to `False` rather than relying on defaults, ensuring future Telegram API additions don't silently leave privileges intact.

## User preferences

_Populate as you build._

## Gotchas

- The bot must be added **before** a join request is submitted — requests submitted before the bot joined won't be tracked.
- The bot needs `can_promote_members` to demote others. If it lacks this, `demote_admin()` will log an error but not crash.
- Telegram channels do not send `chat_member` updates unless the bot is an admin with the right permissions.

# FormulaOne deployment configuration

The project intentionally does not contain real credentials or private Telegram identifiers. Configure these environment variables in the hosting provider before deployment:

- `BOT_TOKEN`: Telegram bot token (required)
- `ADMIN_ID`: numeric Telegram administrator ID (required)
- `EXTRA_ADMIN_IDS`: optional comma-separated numeric IDs of additional admins (permanent; cannot be removed from the bot)
- `ADMINS_FILE`: optional path of the admins added from the owner's panel (defaults to `admins.json`; keep on persistent storage)
- `CUSTOM_MESSAGES_FILE`: optional path of the admin-edited button messages (defaults to `custom_messages.json`; keep on persistent storage)
- `BASE_URL`: public HTTPS origin used by the Mini App
- `WEBAPP_URL`: optional HTTPS URL of the taraz Mini App; defaults to `BASE_URL/takhmin` (do not point it at `/static/...`)
- `MAIN_GROUP_ID`, `MAIN_GROUP_URL`: required-membership group ID and invite/public URL
- `MAIN_CHANNEL_ID`, `MAIN_CHANNEL_URL`: required-membership channel ID and invite/public URL
- `SUPPORT_URL`: default support link; the owner or any admin can override it from the bot: مدیریت منو و امکانات ← 🛟 لینک پشتیبانی. When neither is set, the bot displays that support is not configured
- `MONTHLY_INTRO_VIDEO_FILE_ID`: Telegram video file_id; when empty, the monthly text is still shown
- `MESSAGES_GROUP_ID`: destination for anonymous messages
- `TARH1_GROUP_ID`, `TARH3_GROUP_ID`, `LOG_GROUP_ID`: admin report destinations
- `BACKUP_GROUP_ID`: optional database backup destination
- `WEBHOOK_URL`: public webhook URL (required by the current deployment entrypoint)
- `CONSULTANTS_FILE`: optional path to the editable consultant JSON file (defaults to `consultants.json`)
- `DB_FILE`: not configurable in this build; database path remains `database.json`

The `free_analysis_enabled` flag defaults to `false`. The former `testmaker_purchase_enabled` flag and its admin button were removed because the source has no test-maker checkout/payment backend; old `bot_settings.json` files that still contain it load normally and the key is dropped on the next save.

## Running in production (gunicorn)

Start the app with gunicorn instead of `python app.py` (a `Procfile` is included; on Render use it as the start command):

    gunicorn wsgi:app --workers 1 --threads 8 --timeout 120 --bind 0.0.0.0:$PORT

The bot is started by `gunicorn.conf.py` (`post_fork` hook) inside the worker, not at import time.

Keep `--workers 1`: the bot runs its own event loop and registers the webhook inside the worker, so more worker processes would start duplicate bot instances. If you ever scale beyond one process, set `WEBHOOK_SECRET` explicitly so every process accepts the same Telegram secret token. `python app.py` remains available only as a local development server.

## Logging and recovery

- `LOG_LEVEL` (optional, default `INFO`) controls the standard `logging` output. Raw Mini App payloads are logged only at `DEBUG`.
- If `bot_settings.json` is unreadable it is copied to `bot_settings.json.bak` (or a timestamped `.bak` if one exists) before the next save rewrites it.
- The consultant list is read only from `consultants.json`; if it is missing or invalid the bot shows a neutral "unavailable" message.

Keep `database.json`, `bot_settings.json`, and `anonymous_messages.json` on persistent storage. Do not deploy on an ephemeral filesystem if records must survive redeployments.

## Membership lock from the admin panel

Admin panel → «مدیریت منو و امکانات» → «🔒 قفل عضویت گروه و کانال» lets the admin:

- turn the group lock and the channel lock on/off independently (both default to on; with both off nobody is asked to join);
- set the group/channel ID and invite URL (send the new value as a message; «بازگشت» cancels);
- reset a field to its environment value with «پیش‌فرض (env)».

Panel values override `MAIN_GROUP_ID`, `MAIN_GROUP_URL`, `MAIN_CHANNEL_ID`, `MAIN_CHANNEL_URL`, which therefore remain the fallback. Everything is stored in `bot_settings.json`, so keep it on persistent storage. The bot must be an administrator of the group/channel to verify membership.

## Admin management

`ADMIN_ID` is the **owner**. Every admin has exactly the same permissions as the owner (including «مدیریت ادمین‌ها», uploading `database.json`, backup/restore); the only difference is that the owner cannot be removed. Admins can add or remove other admins
(by numeric ID or by forwarding a message from the user; a user can get their ID by sending `/myid` to the bot).
Extra admins get the same panel, anonymous-message replies, and membership-lock exemption as the owner. Admins added from the panel are stored in `admins.json`;
use `EXTRA_ADMIN_IDS` for admins that must survive redeploys on an ephemeral filesystem.

## Editing button messages from the bot

Admin panel → «تنظیم پیام دکمه‌ها» lists every button message (welcome, anonymous message, tools, consultation plans,
forms, confirmations, «not available», …). Pick one to see its current text, then ✏️ edit it or ↩️ reset it to the
built-in default. Changes apply immediately and are stored in `custom_messages.json`; messages never edited keep the
text from the code. Variables such as `{plan}`, `{price}` and `{consultants}` are listed on each message's page.
Edited texts are sent as plain text (max 3000 characters). Keep `custom_messages.json` on persistent storage.

## Automatic backup, pinning and restore (owner panel)

Admin panel button «مدیریت بک‌آپ و مقصدها» (reply keyboard, available to every admin). From there an admin can:

- set the **backup group**, the **anonymous-message group**, the **single-session requests group** («گروه طرح تک‌جلسه»: psychology and specialized-analysis sessions) and the **monthly-plan requests group** («گروه طرح ماهانه») from the bot by sending the numeric chat ID (stored in `bot_settings.json`; «پیش‌فرض (env)» clears the panel value). Fallbacks when no panel value is set: `BACKUP_GROUP_ID` / `MESSAGES_GROUP_ID`; monthly requests → `TARH1_GROUP_ID` → `LOG_GROUP_ID` → backup group → owner; single-session requests → `LOG_GROUP_ID` → backup group → owner;
- turn the automatic backup on/off and choose the **interval** (presets from 15 minutes to 24 hours, or any 5–10080 minutes);
- send a backup right now, restore from the last pinned backup, and check the bot's access to both groups.

How it works:

- Every interval the bot sends `database.json` to the backup group (silently), **pins** it, and unpins the previous backup, so the group always has exactly one pinned backup (the bot needs admin rights with «Pin messages»). The existing per-change backup (unpinned) is unchanged.
- An empty database is never sent/pinned, so it cannot replace a good backup.
- **On every start** (before the webhook accepts updates) the bot reads the group's last pinned message and restores `database.json` when the local file is missing, empty or unreadable, or when the pinned backup is newer than the local file and differs from it. A newer local database is never overwritten. Whatever is replaced is kept as `database.json.<timestamp>.bak`, and the owner gets a private message.
- If the restore itself fails (network/permissions), new backups are paused (so a bad local state cannot replace the pinned one) and the owner is notified; «بازیابی از آخرین پین» in the panel resumes them.
- Do not pin other messages in the backup group: restore always reads the most recent pin. Use a dedicated group.
- On a host with an ephemeral disk keep `BACKUP_GROUP_ID` in the environment: `bot_settings.json` (including a group set from the panel) is lost on restart, and the env value is what lets the bot find the pinned backup. Only `database.json` is backed up; `admins.json`, `custom_messages.json` and `bot_settings.json` still need persistent storage or `EXTRA_ADMIN_IDS`.

## Changes in the 2026-12-14 maintenance release

- Webhook updates are put on the bot's own update queue. Each user's updates are processed one at a time, in order (different users still run concurrently). Previously every update ran concurrently, so a form sent twice could be registered twice.
- If the bot cannot start (for example a temporary network error during deploy), it retries with backoff instead of staying down until a manual restart. `/health` reports readiness only; error details are logged, not returned.
- `gunicorn.conf.py` adds a `worker_exit` hook: on deploy or restart, queued updates are processed and the bot is shut down cleanly.
- `WEBHOOK_SECRET`, when set, may contain only `A-Z a-z 0-9 _ -` (Telegram's rule); startup fails with a clear message otherwise. `BASE_URL` must be `https://` for the rank and field-introduction Mini Apps; otherwise those buttons say the tool is not configured.
- About 20 seconds after a database change (batched) the backup is sent **and pinned**, and any pending backup is flushed on shutdown (`graceful_timeout = 60`), so a restart on ephemeral storage restores the latest registrations. With automatic backup turned off, the previous unpinned copy is sent as before. Restore (manual or on start) accepts only a pinned file sent by the bot itself.
- Changing the backup/messages destinations is owner-only. A `database.json` sent without the upload button now asks for confirmation before replacing the database.
- `/takhmin` now serves `static/takhmin.html` (tajrobi and riazi, with a taraz range). The old `templates/` copies were removed.
- Runtime data files are listed in `.gitignore`; keep them on persistent storage or rely on the pinned backup.

## Security notes (2026-12-14)
- Backups are HMAC-signed (key derived from `BOT_TOKEN`, or set `BACKUP_SECRET`). If you rotate the bot token without setting `BACKUP_SECRET`, older pinned backups restore only in restricted mode (no admin list or destination changes).
- Restore, database upload and backup on/off are limited to the owner and admin managers; destination groups and the membership lock are owner-only; the messages group must differ from the backup group.
- Guest (web) access to the exam is off next to the bot (`EXAM_ALLOW_GUEST=1` to enable).

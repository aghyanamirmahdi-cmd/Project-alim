# FormulaOne deployment configuration

The project intentionally does not contain real credentials or private Telegram identifiers. Configure these environment variables in the hosting provider before deployment:

- `BOT_TOKEN`: Telegram bot token (required)
- `ADMIN_ID`: numeric Telegram administrator ID (required)
- `BASE_URL`: public HTTPS origin used by the Mini App
- `WEBAPP_URL`: optional HTTPS URL of the taraz Mini App; defaults to `BASE_URL/takhmin` (do not point it at `/static/...`)
- `MAIN_GROUP_ID`, `MAIN_GROUP_URL`: required-membership group ID and invite/public URL
- `MAIN_CHANNEL_ID`, `MAIN_CHANNEL_URL`: required-membership channel ID and invite/public URL
- `SUPPORT_URL`: support chat or support URL; when empty, the bot displays that support is not configured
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

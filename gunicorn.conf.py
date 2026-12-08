"""Gunicorn config (auto-loaded from the working directory)."""


def post_fork(server, worker):
    # Runs inside the worker, so the bot's event-loop thread lives where /webhook is served.
    from app import init_bot
    init_bot()

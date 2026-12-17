"""Gunicorn config (auto-loaded from the working directory)."""

# Time for worker_exit to finish queued updates and the last pinned backup on deploy/restart.
graceful_timeout = 60


def post_fork(server, worker):
    # Runs inside the worker, so the bot's event-loop thread lives where /webhook is served.
    from app import init_bot
    init_bot()


def worker_exit(server, worker):
    # Process queued updates and close the bot cleanly on deploy/restart.
    from app import shutdown_bot
    shutdown_bot()

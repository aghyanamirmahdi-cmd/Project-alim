"""Gunicorn entry point: `gunicorn wsgi:app --workers 1 --threads 8 --bind 0.0.0.0:$PORT`.

Exactly one worker must run: the bot owns its own event loop and registers the
webhook, so extra worker processes would each start a separate bot instance.
"""
from app import app, init_bot

init_bot()

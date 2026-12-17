"""Gunicorn entry point: `gunicorn wsgi:app --workers 1 --threads 8 --timeout 120 --bind 0.0.0.0:$PORT`.

The bot is NOT started here. gunicorn.conf.py starts it in `post_fork`, i.e. inside
the worker process that actually serves /webhook. Starting it at import time can
run it in the gunicorn master, whose background thread does not exist in the
forked worker, so updates would be accepted (HTTP 200) but never processed.
"""
from app import app  # noqa: F401

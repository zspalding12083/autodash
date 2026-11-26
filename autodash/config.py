"""Defaults, from data/local.json (git-ignored; see sample/local.example.json) and then
environment variables. Command line options override both."""

import json
import os

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.environ.get('AUTODASH_DATA', os.path.join(PROJECT, 'data'))


def _local():
    try:
        with open(os.path.join(DATA, 'local.json'), encoding='utf-8') as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


_L = _local()
# the database is kept on local disk: SQLite over a network mount is slow and unsafe
DB = os.environ.get('AUTODASH_DB', os.path.expanduser(_L.get('db', '~/.local/share/autodash/auto.db')))
RECORDS = os.environ.get('AUTODASH_RECORDS', os.path.expanduser(_L['records'])) if (
    'AUTODASH_RECORDS' in os.environ or 'records' in _L) else None
TITLE = os.environ.get('AUTODASH_TITLE', _L.get('title', 'Auto Records'))
PORT = int(os.environ.get('AUTODASH_PORT', _L.get('port', 9390)))
HOST = os.environ.get('AUTODASH_HOST', _L.get('host', '127.0.0.1'))

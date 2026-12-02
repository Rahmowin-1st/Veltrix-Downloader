"""Send a post again from Telegram's own copy instead of downloading it again.

Every delivered message carries a Bot API ``file_id``. When the same post is
requested again, the bot sends those file_ids, which Telegram delivers in a
second or two without downloading, converting or uploading anything.

Only links whose media cannot change are kept: a YouTube video, an Instagram
post or Reel, a Pinterest Pin and a Snapchat Spotlight. Stories, profiles and
playlists change, so they are always downloaded fresh. The cache lives in
DATA_DIR, which Render Free clears on a restart; a miss only means a normal
download.
"""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import parse_qs, urlparse

LOG = logging.getLogger('veltrix.delivery_cache')
TTL_SECONDS = max(0, int(float(os.getenv('DELIVERY_CACHE_DAYS', '30') or 0) * 86400))
MAX_ENTRIES = 20000
_lock = threading.Lock()

_YOUTUBE_ID = re.compile(r'[A-Za-z0-9_-]{11}')
_INSTAGRAM_POST = re.compile(r'^/(?:[\w.]+/)?(reels?|p|tv)/([A-Za-z0-9_-]+)/?$', re.I)
_PINTEREST_PIN = re.compile(r'^/pin/(?:[^/]+--)?(\d+)/?$', re.I)
_SNAP_SPOTLIGHT = re.compile(r'^/(?:(?:@|%40)[^/]+/)?spotlight/([A-Za-z0-9_-]+)/?$', re.I)


def post_key(url: str, mode: str) -> str | None:
    """A stable key for one post, or None when the link's media can change."""
    try:
        parsed = urlparse(url)
    except ValueError:
        return None
    host = (parsed.hostname or '').lower().removeprefix('www.').removeprefix('m.')
    path = parsed.path
    key = None
    if host in {'youtube.com', 'music.youtube.com'} and path.rstrip('/') == '/watch':
        video = (parse_qs(parsed.query).get('v') or [''])[0]
        key = f'youtube:{video}' if _YOUTUBE_ID.fullmatch(video) else None
    elif host == 'instagram.com' and (match := _INSTAGRAM_POST.fullmatch(path)):
        key = f'instagram:{match[2]}'
    elif re.fullmatch(r'(?:[a-z]{2}\.)?pinterest\.[a-z.]+', host) and (match := _PINTEREST_PIN.fullmatch(path)):
        key = f'pinterest:{match[1]}'
    elif host == 'snapchat.com' and (match := _SNAP_SPOTLIGHT.fullmatch(path)):
        key = f'snapchat:{match[1]}'
    return f'{mode}|{key}' if key else None


def _path() -> Path:
    return Path(os.getenv('DATA_DIR', 'data')) / 'delivery_cache.sqlite3'


@contextmanager
def _connect():
    """One committed transaction; the connection is always closed afterwards."""
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=10)
    try:
        with db:
            db.execute('CREATE TABLE IF NOT EXISTS delivered (key TEXT PRIMARY KEY, saved REAL NOT NULL, '
                       'payload TEXT NOT NULL)')
            yield db
    finally:
        db.close()


def lookup(url: str, mode: str) -> dict | None:
    key = post_key(url, mode)
    if key is None or not TTL_SECONDS:
        return None
    try:
        with _lock, _connect() as db:
            row = db.execute('SELECT saved, payload FROM delivered WHERE key = ?', (key,)).fetchone()
    except (sqlite3.Error, OSError) as exc:
        LOG.info('Delivery cache unavailable: %s', type(exc).__name__)
        return None
    if row is None or time.time() - row[0] > TTL_SECONDS:
        return None
    try:
        payload = json.loads(row[1])
    except ValueError:
        return None
    return payload if valid(payload) else None


def valid(payload) -> bool:
    batches = payload.get('batches') if isinstance(payload, dict) else None
    return bool(batches) and all(
        isinstance(batch, dict) and isinstance(batch.get('items'), list) and batch['items']
        and all(isinstance(item, dict) and isinstance(item.get('file_id'), str) and item['file_id']
                and item.get('kind') in {'image', 'video', 'animation', 'audio', 'document'}
                for item in batch['items'])
        for batch in batches)


def store(url: str, mode: str, payload: dict) -> bool:
    key = post_key(url, mode)
    if key is None or not TTL_SECONDS or not valid(payload):
        return False
    try:
        with _lock, _connect() as db:
            db.execute('INSERT OR REPLACE INTO delivered (key, saved, payload) VALUES (?, ?, ?)',
                       (key, time.time(), json.dumps(payload, ensure_ascii=False)))
            db.execute('DELETE FROM delivered WHERE saved < ?', (time.time() - TTL_SECONDS,))
            db.execute('DELETE FROM delivered WHERE key NOT IN '
                       '(SELECT key FROM delivered ORDER BY saved DESC LIMIT ?)', (MAX_ENTRIES,))
    except (sqlite3.Error, OSError) as exc:
        LOG.info('Delivery not cached: %s', type(exc).__name__)
        return False
    return True


def forget(url: str, mode: str) -> None:
    key = post_key(url, mode)
    if key is None:
        return
    try:
        with _lock, _connect() as db:
            db.execute('DELETE FROM delivered WHERE key = ?', (key,))
    except (sqlite3.Error, OSError):
        pass


def sent_media(message) -> tuple[str, str] | None:
    """(kind, file_id) of the media Telegram stored for a sent message.

    The kind is what Telegram kept (a video it took as a file stays a file),
    so sending the file_id again uses the matching method.
    """
    photos = getattr(message, 'photo', None) or ()
    if photos and getattr(photos[-1], 'file_id', None):
        return 'image', photos[-1].file_id
    for field in ('video', 'animation', 'audio', 'document'):
        item = getattr(message, field, None)
        if item is not None and isinstance(getattr(item, 'file_id', None), str) and item.file_id:
            return field, item.file_id
    return None

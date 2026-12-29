"""One temporary message per Searcharr movie request, in its original chat."""
import asyncio
import logging
import math
import sqlite3
import time
from contextlib import closing, suppress
from pathlib import Path

import requests
from telegram.error import BadRequest, Forbidden, RetryAfter, TelegramError

from bot.utils.database import DBPATH

log = logging.getLogger(__name__)
INTERVAL = 10


def progress_text(title, item):
    if str(item.get('status')).lower() != 'downloading':
        return None
    size, left = item.get('size'), item.get('sizeleft', item.get('sizeLeft'))
    lines = [f'🎬 {title}', '📥 Téléchargement en cours…']
    if isinstance(size, (int, float)) and isinstance(left, (int, float)):
        if size > 0 and left == 0:
            return None
        if math.isfinite(size) and 0 < left <= size:
            percent = min(99, int(100 * (size - left) / size))
            n = percent // 10
            lines.append('▰' * n + '▱' * (10 - n) + f'  {percent} %')
    eta = item.get('timeleft') or item.get('timeLeft')
    if eta and eta != '00:00:00':
        lines.append(f'⏱ Temps restant estimé · {eta}')
    return '\n'.join(lines)


def read_queue(service):
    url = service.api_url.format(endpoint='queue')
    rows = {}
    page = 1
    while True:
        response = requests.get(url, params={'page': page, 'pageSize': 100}, timeout=8)
        response.raise_for_status()
        data = response.json()
        records = data['records']
        for item in records:
            movie = item.get('movieId')
            if movie and (movie not in rows or item.get('status') == 'downloading'):
                rows[movie] = item
        if not records or page * data.get('pageSize', 100) >= data['totalRecords']:
            return rows
        page += 1


class MovieProgress:
    def __init__(self, service):
        self.service = service
        self.path = Path(DBPATH) / 'movie-progress.db'
        self.wake = asyncio.Event()
        self.task = None

    def execute(self, sql, args=()):
        with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
            db.row_factory = sqlite3.Row
            return db.execute(sql, args).fetchall()

    async def start(self, app):
        if not self.service:
            return
        try:
            self.execute('''CREATE TABLE IF NOT EXISTS watches (
                movie INTEGER PRIMARY KEY, chat INTEGER, topic INTEGER, title TEXT,
                expires INTEGER, message INTEGER, last_text TEXT, sent INTEGER)''')
        except sqlite3.Error:
            log.warning('Movie tracking unavailable, continuing without it')
            return
        self.task = asyncio.create_task(self.run(app.bot))

    async def stop(self, app):
        if self.task:
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task

    def watch(self, added, title, message):
        movie = added.get('id') if isinstance(added, dict) else None
        if not self.task or not movie or added.get('hasFile'):
            return
        topic = message.message_thread_id if message.is_topic_message else None
        try:
            self.execute('INSERT OR IGNORE INTO watches(movie,chat,topic,title,expires) VALUES(?,?,?,?,?)',
                         (movie, message.chat_id, topic, title, int(time.time()) + 90 * 86400))
            self.wake.set()
        except sqlite3.Error:
            log.warning('Could not register movie progress')

    async def run(self, bot):
        while True:
            self.wake.clear()
            started = time.monotonic()
            try:
                if not await self.poll(bot):
                    await self.wake.wait()
                    continue
            except RetryAfter as exc:
                delay = exc.retry_after
                await asyncio.sleep(delay.total_seconds() if hasattr(delay, 'total_seconds') else delay)
                continue
            except Exception as exc:
                # Request exceptions can contain the API key.
                log.warning('Movie progress retry: %s', type(exc).__name__)
            try:
                await asyncio.wait_for(self.wake.wait(), max(0.1, INTERVAL - (time.monotonic() - started)))
            except asyncio.TimeoutError:
                pass

    async def poll(self, bot):
        watches = self.execute('SELECT * FROM watches')
        if not watches:
            return False
        # Telegram only permits deletion within 48 hours, even for bots.
        active = []
        for row in watches:
            if row['message'] and time.time() - row['sent'] >= 46 * 3600:
                try:
                    await bot.delete_message(chat_id=row['chat'], message_id=row['message'])
                except (Forbidden, BadRequest):
                    pass
                self.execute('DELETE FROM watches WHERE movie=?', (row['movie'],))
            elif not row['message'] and time.time() >= row['expires']:
                self.execute('DELETE FROM watches WHERE movie=?', (row['movie'],))
            else:
                active.append(row)
        if not active:
            return False
        queue = await asyncio.to_thread(read_queue, self.service)
        for row in active:
            movie = row['movie']
            item = queue.get(movie)
            text = progress_text(row['title'], item) if item else None
            try:
                await self.update(bot, row, item, text)
            except RetryAfter:
                raise
            except (Forbidden, BadRequest) as exc:
                if 'message is not modified' in str(exc).lower():
                    self.execute('UPDATE watches SET last_text=? WHERE movie=?', (text, movie))
                else:
                    self.execute('DELETE FROM watches WHERE movie=?', (movie,))
            except TelegramError:
                log.warning('Telegram unavailable for movie progress')
        return True

    async def update(self, bot, row, item, text):
        movie, chat, mid = row['movie'], row['chat'], row['message']
        if text:
            if text == row['last_text']:
                return
            if mid:
                await bot.edit_message_text(chat_id=chat, message_id=mid, text=text)
            else:
                msg = await bot.send_message(chat_id=chat, message_thread_id=row['topic'],
                                             text=text, disable_notification=True)
                mid = msg.message_id
            self.execute('UPDATE watches SET message=?, last_text=?, sent=? WHERE movie=?',
                         (mid, text, row['sent'] or int(time.time()), movie))
            return
        if mid:
            await bot.delete_message(chat_id=chat, message_id=mid)
            self.execute('UPDATE watches SET message=NULL, last_text=NULL, sent=NULL WHERE movie=?', (movie,))
        finished = item and str(item.get('status')).lower() in ('completed', 'downloading')
        if (mid and not item) or finished or time.time() > row['expires']:
            self.execute('DELETE FROM watches WHERE movie=?', (movie,))

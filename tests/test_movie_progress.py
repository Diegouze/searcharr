"""No live Telegram or Radarr connections."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from bot.services import movie_progress as progress


class ProgressTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.bot = AsyncMock()
        self.bot.send_message.return_value.message_id = 77
        self.worker = progress.MovieProgress(Mock())
        self.worker.path = Path(folder.name) / 'test.db'
        self.worker.run = AsyncMock()
        await self.worker.start(SimpleNamespace(bot=self.bot))
        self.addAsyncCleanup(self.worker.stop, None)
        self.queue = {}
        mock = patch.object(progress, 'read_queue', return_value=self.queue)
        self.read = mock.start()
        self.addCleanup(mock.stop)
        self.item = dict(status='downloading', size=100, sizeleft=65, timeleft='00:03:00')

    def request(self, movie=1, chat=-10):
        msg = SimpleNamespace(chat_id=chat, is_topic_message=True, message_thread_id=9)
        self.worker.watch({'id': movie}, 'Film', msg)

    async def test_only_active_movie_in_its_own_chat(self):
        self.request()
        self.request(2, -20)
        self.queue.update({1: {'status': 'queued'}, 3: self.item})
        await self.worker.poll(self.bot)
        self.bot.send_message.assert_not_awaited()
        self.queue[2] = self.item
        await self.worker.poll(self.bot)
        await self.worker.poll(self.bot)
        self.bot.send_message.assert_awaited_once()
        args = self.bot.send_message.await_args.kwargs
        self.assertEqual((args['chat_id'], args['message_thread_id']), (-20, 9))
        self.assertTrue(args['disable_notification'])
        self.assertIn('35 %', args['text'])
        self.assertIn('00:03:00', args['text'])
        self.bot.edit_message_text.assert_not_awaited()
        self.item['sizeleft'] = 20
        await self.worker.poll(self.bot)
        edit = self.bot.edit_message_text.await_args.kwargs
        self.assertEqual(edit['message_id'], 77)
        self.assertIn('80 %', edit['text'])
        self.item['sizeleft'] = 0
        await self.worker.poll(self.bot)
        self.bot.delete_message.assert_awaited_once_with(chat_id=-20, message_id=77)
        self.bot.send_message.assert_awaited_once()

    async def test_disappearance_after_restart(self):
        self.request()
        self.queue[1] = self.item
        await self.worker.poll(self.bot)
        other = progress.MovieProgress(Mock())
        other.path = self.worker.path
        self.queue.clear()
        await other.poll(self.bot)
        self.bot.delete_message.assert_awaited_once_with(chat_id=-10, message_id=77)
        self.assertFalse(await other.poll(self.bot))

    async def test_queue_failure_preserves_message(self):
        self.request()
        self.queue[1] = self.item
        await self.worker.poll(self.bot)
        self.read.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            await self.worker.poll(self.bot)
        self.bot.delete_message.assert_not_awaited()

    async def test_cleanup_before_telegram_deadline(self):
        self.request()
        self.queue[1] = self.item
        await self.worker.poll(self.bot)
        self.worker.execute('UPDATE watches SET sent=1')
        self.read.side_effect = TimeoutError
        self.assertFalse(await self.worker.poll(self.bot))
        self.bot.delete_message.assert_awaited_once_with(chat_id=-10, message_id=77)

    def test_missing_metadata_and_completed(self):
        self.assertNotIn('%', progress.progress_text('Film', {'status': 'downloading'}))
        self.assertIsNone(progress.progress_text('Film', {'status': 'completed'}))

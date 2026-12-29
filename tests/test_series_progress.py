"""Offline Sonarr progress tests."""
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from bot.services import movie_progress as p


def episode(number, **changes):
    data = dict(seriesId=7, episodeId=number, episode={'seasonNumber': 2},
                downloadId='pack', size=300, sizeleft=150,
                status='downloading', timeleft='00:03:00')
    data.update(changes)
    return data


class SeriesTest(unittest.IsolatedAsyncioTestCase):
    def test_pack_weight_and_eta(self):
        result = p.series_summary([
            episode(1), episode(2), episode(2),
            episode(3, downloadId='other', size=100, sizeleft=50, timeleft='00:12:00'),
            episode(4, status='queued'), episode(5, status='completed')])
        self.assertEqual(result['size'], 400)
        self.assertEqual(result['episodes'], 3)
        self.assertEqual(result['waiting'], 1)
        self.assertEqual(result['timeleft'], '00:12:00')
        self.assertIn('Saison 2', p.progress_text('Test', result, True))

    def test_no_false_progress(self):
        rows = [episode(1, size=None, timeleft=None), episode(2, downloadId='b', episode={'seasonNumber': 3})]
        text = p.progress_text('Test', p.series_summary(rows), True)
        for word in ('%', 'Temps restant', 'Saison'):
            self.assertNotIn(word, text)
        for row in (episode(1, status='paused'), episode(1, sizeleft=0)):
            self.assertIsNone(p.progress_text('Test', p.series_summary([row]), True))

    @patch.object(p.requests, 'get')
    def test_paginated_queue(self, get):
        get.return_value.json.side_effect = [
            dict(records=[row], totalRecords=3, pageSize=1)
            for row in (episode(1), episode(2, seriesId=8), episode(3))]
        queue = p.read_queue(Mock(), True)
        self.assertEqual(queue[7]['episodes'], 2)
        self.assertEqual(queue[8]['episodes'], 1)
        self.assertEqual(queue[7]['size'], 300)

    async def test_one_silent_message_per_series(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(p, 'DBPATH', folder):
            worker = p.MovieProgress(Mock(), series=True)
            self.assertNotEqual(worker.path, p.MovieProgress(Mock()).path)
            worker.run = AsyncMock()
            bot = AsyncMock()
            bot.send_message.return_value.message_id = 91
            app = SimpleNamespace(bot=bot)
            await worker.start(app)
            self.addAsyncCleanup(worker.stop, app)
            worker.watch({'id': 7}, 'Test', SimpleNamespace(chat_id=-5, is_topic_message=False))
            with patch.object(p, 'read_queue') as read:
                read.return_value = {8: p.series_summary([episode(1, seriesId=8)])}
                await worker.poll(bot)
                bot.send_message.assert_not_awaited()
                read.return_value[7] = p.series_summary([episode(1), episode(2)])
                await worker.poll(bot)
                await worker.poll(bot)
                bot.send_message.assert_awaited_once()
                self.assertTrue(bot.send_message.await_args.kwargs['disable_notification'])
                bot.edit_message_text.assert_not_awaited()
                read.return_value[7] = p.series_summary([episode(1), episode(2, downloadId='b', size=100, sizeleft=10)])
                await worker.poll(bot)
                self.assertIn('60 %', bot.edit_message_text.await_args.kwargs['text'])
                read.return_value.clear()
                await worker.poll(bot)
                bot.delete_message.assert_awaited_once_with(chat_id=-5, message_id=91)

import unittest
from unittest.mock import Mock

from api.sonarr import Sonarr
from bot.services.movie_progress import series_summary, progress_text


def season(number, files, total):
    return dict(seasonNumber=number, statistics=dict(episodeFileCount=files, totalEpisodeCount=total))


def lookup(seasons):
    client = Sonarr.__new__(Sonarr)
    client._api_get = Mock(return_value=[dict(tvdbId=7, seasons=seasons)])
    client.get_all_series = Mock(return_value=[dict(
        id=1, tvdbId=7, seasons=seasons, statistics=dict(episodeFileCount=13, totalEpisodeCount=17)
    )])
    return client.lookup_series('Example')[0]


class RegularSeasonsTest(unittest.TestCase):
    def test_downloaded_and_missing_specials_do_not_count(self):
        seasons = [season(1, 7, 7), season(0, 1, 5), season(2, 5, 5)]
        item = lookup(seasons)
        self.assertEqual((item['episodeFileCount'], item['totalEpisodeCount']), (12, 12))
        self.assertEqual(item['seasonCount'], 2)
        self.assertEqual(item['seasons'], seasons)

    def test_missing_regular_episode_still_counts(self):
        item = lookup([season(0, 2, 2), season(1, 11, 12)])
        self.assertEqual((item['episodeFileCount'], item['totalEpisodeCount']), (11, 12))

    def test_incomplete_season_data_avoids_misleading_totals(self):
        item = lookup([season(0, 0, 5), dict(seasonNumber=1)])
        self.assertIsNone(item['totalEpisodeCount'])

    def test_specials_do_not_change_progress(self):
        special = dict(episodeId=1, episode={'seasonNumber': 0}, status='downloading', size=600, sizeleft=1)
        queued = dict(episodeId=2, seasonNumber=0, status='queued')
        regular = dict(episodeId=3, seasonNumber=1, status='downloading', size=100, sizeleft=50)
        self.assertEqual(series_summary([special, queued, regular]), series_summary([regular]))
        self.assertIsNone(progress_text('Test', series_summary([special, queued]), True))

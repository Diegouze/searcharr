"""Offline integration tests for lookup results and Telegram keyboards."""
import json
import sys
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock, patch

from api.radarr import Radarr
from api.sonarr import Sonarr

with patch.dict(sys.modules, settings=ModuleType("settings")):
    from bot.utils.formatting import prepare_response
    from config import language


def buttons(kind, item):
    # Searcharr stores search results as JSON for later navigation.
    result = json.loads(json.dumps(item))
    _, keyboard = prepare_response(kind, result, "test", 1, 3)
    return {
        b.callback_data: b.text
        for row in keyboard.inline_keyboard
        for b in row if b.callback_data
    }


def movie(**fields):
    client = Radarr.__new__(Radarr)
    client._api_get = Mock(return_value=[dict(title="Movie", tmdbId=9, **fields)])
    return client.lookup_movie("Movie")[0]


def series(stats, **fields):
    client = Sonarr.__new__(Sonarr)
    client._api_get = Mock(return_value=[dict(
        title="Series", tvdbId=7, titleSlug="series", seasons=[], genres=["Anime"],
        statistics={"episodeFileCount": 0}, **fields
    )])
    client.get_all_series = Mock(return_value=[
        {"id": 3, "tvdbId": 9, "statistics": {"episodeFileCount": 99}},
        {"id": 8, "tvdbId": 7, "statistics": stats},
    ])
    return client.lookup_series("Series")[0]


class AvailabilityTest(unittest.TestCase):
    def setUp(self):
        for key in ("_lang", "_lang_default"):
            override = patch.object(language, key, None)
            override.start()
            self.addCleanup(override.stop)
        language.load_language("fr-fr")

    def status(self, kind, item):
        keys = buttons(kind, item)
        self.assertIn("test^^^1^^^cancel", keys)
        self.assertIn("test^^^1^^^next", keys)
        self.assertFalse(any("^^^add" in key for key in keys))
        return keys["test^^^1^^^noop"]

    def test_new_movie_can_still_be_added(self):
        keys = buttons("movie", movie(id=0, hasFile=False))
        self.assertIn("test^^^1^^^add", keys)
        self.assertNotIn("test^^^1^^^noop", keys)

    def test_missing_movie(self):
        for data in ({"hasFile": False}, {"hasFile": None, "movieFileId": 0}):
            self.assertEqual(self.status("movie", movie(id=6, **data)), "⏳ Déjà demandé")

    def test_downloaded_movie(self):
        for data in ({"hasFile": True}, {"movieFileId": 2}, {"movieFile": {"id": 2}}):
            self.assertEqual(self.status("movie", movie(id=6, **data)), "✅ Téléchargé")

    def test_unknown_movie_and_old_conversation(self):
        item = movie(id=6, movieFileId=None)
        self.assertEqual(self.status("movie", item), "Déjà dans la liste")
        item.pop("hasFile")
        self.assertEqual(self.status("movie", item), "Déjà dans la liste")

    def test_missing_series_with_zero_lookup_id(self):
        item = series({"episodeFileCount": 0}, id=0)
        self.assertEqual(item["id"], 8)
        self.assertEqual(self.status("series", item), "⏳ Déjà demandée")

    def test_series_progress_uses_library_not_lookup(self):
        for n in [5, 12]:
            item = series({"episodeFileCount": n, "totalEpisodeCount": 12, "episodeCount": 5})
            self.assertEqual(self.status("series", item), f"📺 {n}/12 épisodes téléchargés")

    def test_series_missing_statistics(self):
        self.assertEqual(self.status("series", series(None)), "Déjà dans la liste")

    def test_series_missing_or_inconsistent_total(self):
        for total in (None, 0, 1):
            item = series({"episodeFileCount": 4, "totalEpisodeCount": total})
            self.assertEqual(self.status("series", item), "📺 Épisodes téléchargés · 4")

    def test_new_anime_can_still_be_added(self):
        client = Sonarr.__new__(Sonarr)
        client._api_get = Mock(return_value=[dict(
            title="New", tvdbId=20, titleSlug="new", seasons=[], genres=["Anime"]
        )])
        client.get_all_series = Mock(return_value=[])
        keys = buttons("series", client.lookup_series("New")[0])
        self.assertIn("test^^^1^^^add", keys)
        self.assertIn("test^^^1^^^add^^^st=a", keys)

    def test_invalidate_cache_after_add(self):
        client = Sonarr.__new__(Sonarr)
        client.logger = Mock()
        client._api_post = Mock(return_value={"id": 10})
        client._all_series = {"series": [], "ts": 1}
        client.add_series(series(None), additional_data={"p": "/tv", "q": 1})
        self.assertFalse(client._all_series)

    def test_translations(self):
        for path in (Path(__file__).resolve().parents[1] / "lang").glob("*.yml"):
            with self.subTest(language=path.stem):
                labels = language.load_language(path.stem)
                for name in ("movie_downloaded", "movie_requested", "series_requested",
                             "episode_progress", "episode_count"):
                    label = labels[name + "_button"].format(count=2, total=10)
                    self.assertTrue(label)
                    if name.startswith("episode"):
                        self.assertIn("2", label)
                if path.stem == "en-us":
                    self.assertEqual(self.status("movie", movie(id=2, hasFile=True)),
                                     "✅ Downloaded")

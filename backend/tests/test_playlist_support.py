import unittest
from unittest.mock import MagicMock, patch

from backend import app as tune_fetch


class PlaylistUrlTests(unittest.TestCase):
    def test_playlist_url_is_canonicalized(self):
        url_type, canonical_url = tune_fetch.validate_youtube_url_kind(
            "https://music.youtube.com/playlist?list=PLabc_123"
        )

        self.assertEqual(url_type, "playlist")
        self.assertEqual(
            canonical_url,
            "https://www.youtube.com/playlist?list=PLabc_123",
        )

    def test_watch_url_with_video_id_remains_a_single_video(self):
        url_type, canonical_url = tune_fetch.validate_youtube_url_kind(
            "https://www.youtube.com/watch?v=abcdefghijk&list=PLabc_123"
        )

        self.assertEqual(url_type, "video")
        self.assertEqual(
            canonical_url,
            "https://www.youtube.com/watch?v=abcdefghijk",
        )

    def test_non_youtube_playlist_url_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "Only YouTube URLs"):
            tune_fetch.validate_youtube_playlist_url(
                "https://example.com/playlist?list=PLabc_123"
            )

    def test_invalid_port_is_rejected_as_a_url_error(self):
        with self.assertRaisesRegex(ValueError, "Invalid URL format"):
            tune_fetch.validate_youtube_url(
                "https://youtube.com:bad/watch?v=abcdefghijk"
            )

    def test_playlist_entry_id_becomes_validated_video_url(self):
        self.assertEqual(
            tune_fetch.playlist_entry_url({"id": "abcdefghijk"}),
            "https://www.youtube.com/watch?v=abcdefghijk",
        )
        self.assertIsNone(tune_fetch.playlist_entry_url(None))


class PlaylistLimitTests(unittest.TestCase):
    def test_playlist_extraction_returns_first_batch_and_detects_more(self):
        fake_info = {
            "_type": "playlist",
            "entries": [{"id": f"{i:011d}"} for i in range(101)],
        }
        fake_ydl = MagicMock()
        fake_ydl.__enter__.return_value = fake_ydl
        fake_ydl.extract_info.return_value = fake_info

        with patch.object(
            tune_fetch.yt_dlp, "YoutubeDL", return_value=fake_ydl
        ) as factory:
            info = tune_fetch.fetch_playlist_info(
                "https://www.youtube.com/playlist?list=PLabc_123"
            )

        self.assertEqual(factory.call_args.args[0]["playliststart"], 1)
        self.assertEqual(factory.call_args.args[0]["playlistend"], 101)
        self.assertIn(
            "youtube:tab",
            factory.call_args.args[0]["allowed_extractors"],
        )
        self.assertEqual(len(info["entries"]), 100)
        self.assertEqual(info["entries"][0]["id"], "00000000000")
        self.assertEqual(info["entries"][-1]["id"], "00000000099")
        self.assertTrue(info["has_more_entries"])

    def test_second_playlist_batch_starts_after_first_100_entries(self):
        fake_info = {
            "_type": "playlist",
            "entries": [{"id": f"{i:011d}"} for i in range(100, 201)],
        }
        fake_ydl = MagicMock()
        fake_ydl.__enter__.return_value = fake_ydl
        fake_ydl.extract_info.return_value = fake_info

        with patch.object(
            tune_fetch.yt_dlp, "YoutubeDL", return_value=fake_ydl
        ) as factory:
            info = tune_fetch.fetch_playlist_info(
                "https://www.youtube.com/playlist?list=PLabc_123",
                playlist_start=101,
            )

        self.assertEqual(factory.call_args.args[0]["playliststart"], 101)
        self.assertEqual(factory.call_args.args[0]["playlistend"], 201)
        self.assertEqual(info["entries"][0]["id"], "00000000100")
        self.assertEqual(len(info["entries"]), 100)
        self.assertTrue(info["has_more_entries"])

    def test_playlist_with_exactly_100_entries_has_no_next_batch(self):
        fake_info = {
            "_type": "playlist",
            "entries": [{"id": f"{i:011d}"} for i in range(100)],
        }
        fake_ydl = MagicMock()
        fake_ydl.__enter__.return_value = fake_ydl
        fake_ydl.extract_info.return_value = fake_info

        with patch.object(tune_fetch.yt_dlp, "YoutubeDL", return_value=fake_ydl):
            info = tune_fetch.fetch_playlist_info(
                "https://www.youtube.com/playlist?list=PLabc_123"
            )

        self.assertEqual(len(info["entries"]), 100)
        self.assertFalse(info["has_more_entries"])

    def test_missing_playlist_error_is_explained(self):
        error = tune_fetch.map_ytdlp_error(
            tune_fetch.yt_dlp.utils.DownloadError(
                "YouTube said: The playlist does not exist."
            )
        )

        self.assertIn("playlist could not be found", error)
        self.assertIn("URL is complete", error)


class PlaylistRouteTests(unittest.TestCase):
    def setUp(self):
        tune_fetch.app.config["TESTING"] = True
        self.client = tune_fetch.app.test_client()

    def test_analyze_returns_bounded_playlist_metadata(self):
        with patch.object(
            tune_fetch,
            "fetch_playlist_info",
            return_value={
                "title": "My Playlist",
                "channel": "My Channel",
                "entries": [{"id": "abcdefghijk"}, {"id": "lmnopqrstuv"}],
                "has_more_entries": True,
            },
        ):
            response = self.client.post(
                "/analyze",
                json={"url": "https://www.youtube.com/playlist?list=PLabc_123"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["type"], "playlist")
        self.assertEqual(response.json["entry_count"], 2)
        self.assertEqual(response.json["playlist_batch_size"], 100)
        self.assertTrue(response.json["has_more_entries"])

    def test_analyze_explains_when_youtube_cannot_find_the_playlist(self):
        with patch.object(
            tune_fetch,
            "fetch_playlist_info",
            side_effect=tune_fetch.yt_dlp.utils.DownloadError(
                "YouTube said: The playlist does not exist."
            ),
        ):
            response = self.client.post(
                "/analyze",
                json={"url": "https://www.youtube.com/playlist?list=PLabc_123"},
            )

        self.assertEqual(response.status_code, 422)
        self.assertIn("playlist could not be found", response.json["error"])

    def test_playlist_process_returns_per_track_links_and_skipped_entries(self):
        with (
            patch.object(tune_fetch, "find_ffmpeg", return_value="ffmpeg"),
            patch.object(
                tune_fetch,
                "fetch_playlist_info",
                return_value={
                    "title": "My Playlist",
                    "entries": [
                        {"id": "abcdefghijk", "title": "First"},
                        {"title": "Unavailable"},
                    ],
                    "has_more_entries": False,
                },
            ),
            patch.object(
                tune_fetch,
                "fetch_video_info",
                return_value={"title": "First", "duration": 60, "formats": []},
            ),
            patch.object(
                tune_fetch,
                "process_track",
                return_value={
                    "filename": "First__12345678.mp3",
                    "download_name": "01 - First.mp3",
                    "download_url": "/download/First__12345678.mp3?download=1",
                },
            ),
        ):
            response = self.client.post(
                "/process-playlist",
                json={
                    "url": "https://www.youtube.com/playlist?list=PLabc_123",
                    "format": "mp3",
                    "quality": "320",
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json["tracks"]), 1)
        self.assertIn("download_url", response.json["tracks"][0])
        self.assertEqual(response.json["failed"][0]["title"], "Unavailable")
        self.assertIn("Processed 1 of 2 playlist tracks", response.json["message"])

    def test_playlist_process_continues_through_all_batches(self):
        entries = [
            {"id": f"{index:011d}", "title": f"Track {index + 1}"}
            for index in range(201)
        ]
        playlist_pages = [
            {
                "title": "Long Playlist",
                "entries": entries[:100],
                "has_more_entries": True,
            },
            {
                "title": "Long Playlist",
                "entries": entries[100:200],
                "has_more_entries": True,
            },
            {
                "title": "Long Playlist",
                "entries": entries[200:],
                "has_more_entries": False,
            },
        ]

        def fake_process_track(
            _url, _info, _audio_format, _quality, download_name_prefix=""
        ):
            return {
                "filename": f"{download_name_prefix}track.mp3",
                "download_name": f"{download_name_prefix}track.mp3",
                "download_url": f"/download/{download_name_prefix}track.mp3",
            }

        with (
            patch.object(tune_fetch, "find_ffmpeg", return_value="ffmpeg"),
            patch.object(
                tune_fetch, "fetch_playlist_info", side_effect=playlist_pages
            ) as fetch_playlist,
            patch.object(
                tune_fetch,
                "fetch_video_info",
                return_value={"title": "Track", "duration": 60, "formats": []},
            ) as fetch_video,
            patch.object(
                tune_fetch, "process_track", side_effect=fake_process_track
            ),
        ):
            response = self.client.post(
                "/process-playlist",
                json={
                    "url": "https://www.youtube.com/playlist?list=PLabc_123",
                    "format": "mp3",
                    "quality": "320",
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json["tracks"]), 201)
        self.assertEqual(response.json["tracks"][0]["download_name"], "01 - track.mp3")
        self.assertEqual(
            response.json["tracks"][-1]["download_name"], "201 - track.mp3"
        )
        self.assertIn("Processed 201 of 201 playlist tracks", response.json["message"])
        self.assertEqual(fetch_playlist.call_count, 3)
        self.assertEqual(
            fetch_playlist.call_args_list[1].kwargs["playlist_start"], 101
        )
        self.assertEqual(
            fetch_playlist.call_args_list[2].kwargs["playlist_start"], 201
        )
        self.assertEqual(fetch_video.call_count, 201)

    def test_single_video_process_route_keeps_its_response_shape(self):
        with (
            patch.object(tune_fetch, "find_ffmpeg", return_value="ffmpeg"),
            patch.object(
                tune_fetch,
                "fetch_video_info",
                return_value={"title": "Song", "duration": 60, "formats": []},
            ),
            patch.object(
                tune_fetch,
                "process_track",
                return_value={
                    "filename": "Song__12345678.mp3",
                    "download_name": "Song.mp3",
                    "download_url": "/download/Song__12345678.mp3?download=1",
                },
            ),
        ):
            response = self.client.post(
                "/process",
                json={
                    "url": "https://www.youtube.com/watch?v=abcdefghijk",
                    "format": "mp3",
                    "quality": "320",
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["download_name"], "Song.mp3")
        self.assertEqual(response.json["preview_url"], "/download/Song__12345678.mp3")


if __name__ == "__main__":
    unittest.main()

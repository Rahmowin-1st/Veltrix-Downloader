"""Sites served by yt-dlp and gallery-dl site extractors (TikTok, X, Facebook, …)."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

import bot
import source_auth
import telegram_relay


class PlatformRoutingTests(unittest.TestCase):
    def test_new_sites_are_recognised_with_their_short_links(self):
        cases = {
            'https://www.tiktok.com/@user/video/7300000000000000000': 'tiktok',
            'https://vm.tiktok.com/ZMabcdef/': 'tiktok',
            'https://vt.tiktok.com/ZSabcdef/': 'tiktok',
            'https://x.com/NASA/status/2125641758432284978': 'twitter',
            'https://mobile.twitter.com/a/status/1': 'twitter',
            'https://fb.watch/abc123/': 'facebook',
            'https://www.facebook.com/reel/123': 'facebook',
            'https://bsky.app/profile/bsky.app/post/3n2opitysuc2j': 'bluesky',
            'https://soundcloud.com/artist/track': 'soundcloud',
            'https://clips.twitch.tv/SomeClip': 'twitch',
        }
        for url, platform in cases.items():
            with self.subTest(url=url):
                self.assertEqual(bot.platform_of(url), platform)
        # A look-alike host is not the site.
        self.assertIsNone(bot.platform_of('https://notx.com/a/status/1'))
        self.assertIsNone(bot.platform_of('https://tiktok.com.evil.example/video/1'))
        # Reddit refuses datacenter addresses and Likee's extractor is broken: not offered.
        self.assertIsNone(bot.platform_of('https://www.reddit.com/r/aww/comments/abc/title/'))

    def test_every_new_site_has_single_post_extractors(self):
        from yt_dlp.extractor import gen_extractor_classes

        names = {ie.IE_NAME.lower() for ie in gen_extractor_classes()}
        for platform in bot.EXTRA_PLATFORMS:
            patterns = bot.PLATFORMS[platform]['extractors']
            with self.subTest(platform=platform):
                self.assertTrue(patterns)
                import re
                for pattern in patterns:
                    self.assertTrue(any(re.fullmatch(pattern, name) for name in names), pattern)
                # Profiles and channels are never a single post.
                self.assertFalse(any(re.fullmatch(pattern, name) for pattern in patterns
                                     for name in names if name.endswith((':user', ':channel', ':playlist'))))

    def test_photo_links_go_to_gallery_dl_first(self):
        calls = []
        with patch('bot.download_gallery', side_effect=lambda url, folder: calls.append('gallery') or []), \
                patch('bot.download_ytdlp', side_effect=lambda url, mode, folder: calls.append('ytdlp') or []):
            for url in ('https://www.tiktok.com/@a/photo/7300000000000000001',
                        'https://www.tiktok.com/@a/video/7300000000000000002',
                        'https://x.com/a/status/1',
                        'https://www.facebook.com/reel/123'):
                calls.clear()
                for engine in bot.extra_platform_engines(url, bot.platform_of(url)):
                    engine('folder', 'auto')
                with self.subTest(url=url):
                    expected = {'photo': ['gallery', 'ytdlp'], 'video': ['ytdlp', 'gallery'],
                                'status': ['gallery', 'ytdlp'], 'reel': ['ytdlp']}
                    key = next(word for word in expected if f'/{word}/' in url)
                    self.assertEqual(calls, expected[key])

    def test_ytdlp_only_uses_the_sites_own_single_post_extractors(self):
        seen = {}

        class FakeYDL:
            def __init__(self, params):
                self.params = params

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return None

            def extract_info(self, url, download=True, process=True):
                seen.update(self.params)
                raise RuntimeError('ERROR: [TikTok] 1: No suitable extractor (Youtube) found for URL')

        with tempfile.TemporaryDirectory() as folder, patch('bot.YoutubeDL', FakeYDL), \
                patch.dict(os.environ, {'TIKTOK_COOKIE_FILE': ''}):
            with self.assertRaises(RuntimeError) as caught:
                bot.download_ytdlp('https://www.tiktok.com/@a/video/7300000000000000002', 'auto', folder)
        self.assertEqual(seen['allowed_extractors'], ['tiktok', r'vm\.tiktok'])
        self.assertTrue(seen['noplaylist'])
        self.assertEqual(seen['format_sort'][0], 'vcodec:h264')
        reply = bot.friendly_error('tiktok', caught.exception)
        self.assertIn('no video or photo of its own', reply)

    def test_a_tweet_may_hold_several_videos(self):
        seen = {}

        class FakeYDL:
            def __init__(self, params):
                self.params = params

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return None

            def extract_info(self, url, download=True, process=True):
                seen.update(self.params, download=download)
                raise RuntimeError('boom')

        with tempfile.TemporaryDirectory() as folder, patch('bot.YoutubeDL', FakeYDL):
            with self.assertRaises(RuntimeError):
                bot.download_ytdlp('https://x.com/a/status/1', 'auto', folder)
        self.assertFalse(seen['noplaylist'])
        self.assertTrue(seen['download'])

    def test_live_media_on_a_new_site_is_rejected_by_name(self):
        class FakeYDL:
            params = {}

        raw = {'is_live': True, 'webpage_url': 'https://www.twitch.tv/somechannel'}
        with self.assertRaisesRegex(RuntimeError, 'Twitch live stream has not ended'):
            bot.prepare_youtube_selection(FakeYDL(), raw, 'auto', tempfile.gettempdir())


class GalleryPostTests(unittest.TestCase):
    def test_tiktok_slideshow_keeps_photos_in_order_and_its_music_for_mp3(self):
        meta = {'type': 'image', 'desc': 'Three photos #fyp', 'author': {'nickname': 'Creator Name', 'uniqueId': 'creator'},
                'user': 'creator', 'extension': 'jpg'}
        manifest = [[2, meta],
                    [3, 'https://p16.tiktokcdn.com/1.jpg', dict(meta, num=1)],
                    [3, 'https://p16.tiktokcdn.com/2.jpg', dict(meta, num=2)],
                    [3, 'https://sf16.tiktokcdn.com/music.mp3', dict(meta, type='audio', extension='mp3')]]
        sizes = {'1.jpg': (640, 480), '2.jpg': (480, 640)}

        def fetch(media_url, out, *, referer, timeout=45):
            name = media_url.rsplit('/', 1)[-1]
            if name in sizes:
                Image.new('RGB', sizes[name], 'red').save(out, 'JPEG')
            else:
                out.write_bytes(b'ID3 music')
            return True

        done = subprocess.CompletedProcess([], 0, stdout=json.dumps(manifest), stderr='')
        bot.JOB_META.clear()
        with tempfile.TemporaryDirectory() as folder, patch('bot.subprocess.run', return_value=done), \
                patch('bot._download_direct_file', side_effect=fetch), \
                patch('bot.safe_remote_url', return_value=True):
            files = bot.download_gallery('https://www.tiktok.com/@creator/photo/7300000000000000001', folder)
            sizes_out = []
            for path in files:
                with Image.open(path) as image:
                    sizes_out.append(image.size)
            self.assertEqual(sizes_out, [(640, 480), (480, 640)])
            tracks = sorted((Path(folder) / 'soundtrack').iterdir())
            self.assertEqual([path.suffix for path in tracks], ['.mp3'])
        self.assertEqual(bot.JOB_META.get('title'), 'Three photos')
        self.assertEqual(bot.JOB_META.get('uploader'), 'Creator Name')

    def test_music_alone_is_not_a_photo_post(self):
        manifest = [[3, 'https://sf16.tiktokcdn.com/music.mp3', {'type': 'audio', 'extension': 'mp3'}]]
        done = subprocess.CompletedProcess([], 0, stdout=json.dumps(manifest), stderr='')
        with tempfile.TemporaryDirectory() as folder, patch('bot.subprocess.run', return_value=done):
            self.assertEqual(bot.download_gallery('https://www.tiktok.com/@a/video/1', folder), [])

    def test_gallery_post_meta_reads_each_sites_fields(self):
        self.assertEqual(bot.gallery_post_meta({'content': 'Launch day', 'author': {'name': 'NASA', 'nick': 'NASA'}}),
                         {'title': 'Launch day', 'uploader': 'NASA'})
        self.assertEqual(bot.gallery_post_meta({'title': 'Cat', 'author': 'someone'}),
                         {'title': 'Cat', 'uploader': 'someone'})
        self.assertEqual(bot.gallery_post_meta({'text': 'Hello', 'author': {'handle': 'bsky.app'}}),
                         {'title': 'Hello', 'uploader': 'bsky.app'})


class ErrorTextTests(unittest.TestCase):
    def test_status_digits_inside_a_media_id_are_not_an_http_status(self):
        login = RuntimeError('ERROR: [facebook] 274175099429670: This video is only available for registered '
                             'users. Use --cookies-from-browser or --cookies for the authentication.')
        self.assertIn('requires access', bot.friendly_error('facebook', login))
        self.assertNotIn('rate-limited', bot.friendly_error('youtube', RuntimeError('ERROR: [youtube] a4291bc: boom')))
        self.assertIn('rate-limited', bot.friendly_error('tiktok', RuntimeError('HTTP Error 429: Too Many Requests')))
        self.assertIn('unavailable', bot.friendly_error('vimeo', RuntimeError('HTTP Error 404.')))
        self.assertFalse(bot.http_status('https://cdn.example/404/a.mp4 failed', 404))

    def test_worker_categories_ignore_status_digits_in_ids(self):
        from download_worker import failure_category

        self.assertEqual(failure_category(RuntimeError('[twitch] 12403999: no formats')), 'ExtractionFailed')
        self.assertEqual(failure_category(RuntimeError('HTTP Error 403: Forbidden')), 'SourceBlocked')


class SignInAndRelayTests(unittest.TestCase):
    def test_session_cookies_of_the_new_sites_are_recognised(self):
        def jar(domain, name):
            return f'# Netscape HTTP Cookie File\n.{domain}\tTRUE\t/\tTRUE\t0\t{name}\tsecret\n'.encode()

        self.assertTrue(source_auth.signed_in('TIKTOK', jar('tiktok.com', 'sessionid')))
        self.assertFalse(source_auth.signed_in('TIKTOK', jar('tiktok.com', 'tt_csrf_token')))
        self.assertTrue(source_auth.signed_in('TWITTER', jar('x.com', 'auth_token')))
        self.assertTrue(source_auth.signed_in('FACEBOOK', jar('facebook.com', 'c_user')))

    def test_relay_accepts_every_platform_the_bot_reports(self):
        self.assertLessEqual(set(bot.PLATFORMS), telegram_relay.RELAY_PLATFORMS)

    def test_help_lists_every_site(self):
        self.assertIn('TikTok', bot.platform_names())
        for platform in bot.PLATFORMS:
            self.assertTrue(bot.PLATFORMS[platform]['label'])


if __name__ == '__main__':
    unittest.main()

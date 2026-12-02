"""Regressions found by checking every media type of the four platforms live."""
import gzip
import unittest
from functools import partial
from unittest.mock import patch

import httpx

import bot


class CompressedPageTests(unittest.TestCase):
    def fetch(self, body: bytes, encoding: str) -> httpx.Response:
        def answer(request):
            return httpx.Response(200, headers={'Content-Encoding': encoding, 'Content-Type': 'text/html'},
                                  content=body)

        client = partial(httpx.Client, transport=httpx.MockTransport(answer))
        with patch('bot.httpx.Client', client), patch('bot.safe_remote_url', return_value=True):
            return bot.fetch_public_page('https://www.youtube.com/post/Ugkxexample')

    def test_a_gzip_page_is_decoded_once(self):
        page = '<script>var ytInitialData = {"a": 1};</script>' * 50
        self.assertEqual(self.fetch(gzip.compress(page.encode()), 'gzip').text, page)

    def test_a_brotli_page_is_decoded_once(self):
        import brotli

        page = 'Instagram share page ' * 200
        response = self.fetch(brotli.compress(page.encode()), 'br')
        self.assertEqual(response.text, page)
        self.assertNotIn('content-encoding', response.headers)


class LinkTests(unittest.TestCase):
    def test_every_pinterest_country_site_is_recognised(self):
        for url in ('https://www.pinterest.es/pin/123/', 'https://ru.pinterest.com/pin/1/',
                    'https://www.pinterest.com.mx/pin/1/', 'https://www.pinterest.it/pin/1/',
                    'https://www.pinterest.ru/pin/1/', 'https://pin.it/abc'):
            with self.subTest(url=url):
                self.assertEqual(bot.platform_of(url), 'pinterest')
        self.assertIsNone(bot.platform_of('https://pinterest.evil.example/pin/1'))

    def test_only_the_four_platforms_are_offered(self):
        self.assertEqual(set(bot.PLATFORMS), {'youtube', 'instagram', 'snapchat', 'pinterest'})
        for url in ('https://www.tiktok.com/@a/video/1', 'https://x.com/a/status/1'):
            self.assertIsNone(bot.platform_of(url))


class CommunityImageTests(unittest.TestCase):
    def test_the_uploaded_original_is_tried_before_the_largest_listed_size(self):
        from source_metadata import youtube_photo_entries

        base = 'https://yt3.ggpht.com/QMXvI5O9UUwCcBF'
        attachment = {'backstageImageRenderer': {'image': {'thumbnails': [
            {'url': f'{base}=s288-rw-nd-v1', 'width': 288, 'height': 192},
            {'url': f'{base}=s640-rw-nd-v1', 'width': 640, 'height': 427}]}}}
        urls = [fmt['url'] for fmt in youtube_photo_entries(attachment)[0]['formats']]
        self.assertEqual(urls, [f'{base}=s0', f'{base}=s640-rw-nd-v1', f'{base}=s288-rw-nd-v1'])


class PlayerCacheTests(unittest.TestCase):
    def test_youtube_challenge_work_is_kept_between_jobs(self):
        from yt_dlp.extractor.youtube.jsc._builtin.ejs import EJSBaseJCP

        self.assertTrue(bot.PLAYER_CACHE)
        self.assertTrue(EJSBaseJCP._ENABLE_PREPROCESSED_PLAYER_CACHE)
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(bot.base_ydl_opts(folder)['cachedir'], str(bot.DATA_DIR / 'ytdlp-cache'))


class ErrorTextTests(unittest.TestCase):
    def test_status_digits_inside_a_media_id_are_not_an_http_status(self):
        self.assertNotIn('rate-limited', bot.friendly_error('youtube', RuntimeError('ERROR: [youtube] a4291bc: boom')))
        self.assertNotIn('unavailable', bot.friendly_error('instagram', RuntimeError('[Instagram] DgL404x: boom')))
        self.assertIn('rate-limited', bot.friendly_error('instagram', RuntimeError('HTTP Error 429: Too Many Requests')))
        self.assertIn('unavailable', bot.friendly_error('pinterest', RuntimeError('HTTP Error 404.')))
        self.assertFalse(bot.http_status('https://cdn.example/404/a.mp4 failed', 404))

    def test_instagram_stories_without_a_sign_in_say_so(self):
        import os
        error = RuntimeError('ERROR: [instagram:story] 18032893448824228: Unable to download webpage: '
                             'HTTP Error 429: Too Many Requests')
        with patch.dict(os.environ, {'INSTAGRAM_COOKIE_FILE': ''}):
            reply = bot.friendly_error('instagram', error)
        self.assertIn('stories and highlights open only with the bot’s Instagram sign-in', reply)
        self.assertNotIn('rate-limited', reply)

    def test_worker_categories_ignore_status_digits_in_ids(self):
        from download_worker import failure_category

        self.assertEqual(failure_category(RuntimeError('[pinterest] 664281013778109217: no media')),
                         'ExtractionFailed')
        self.assertEqual(failure_category(RuntimeError('HTTP Error 403: Forbidden')), 'SourceBlocked')


if __name__ == '__main__':
    unittest.main()

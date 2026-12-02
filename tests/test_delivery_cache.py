"""A post delivered once is sent again by Telegram file_id, without downloading."""
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from telegram.error import BadRequest

import bot
import delivery_cache

URL = 'https://www.youtube.com/watch?v=jNQXAC9IVRw'


class PostKeyTests(unittest.TestCase):
    def test_only_posts_whose_media_cannot_change_are_kept(self):
        cases = {
            URL: 'auto|youtube:jNQXAC9IVRw',
            'https://music.youtube.com/watch?v=jNQXAC9IVRw&si=x': 'auto|youtube:jNQXAC9IVRw',
            'https://www.instagram.com/natgeo/reel/DfAWxdIFmVB/?igsh=abc': 'auto|instagram:DfAWxdIFmVB',
            'https://www.instagram.com/p/DeuOR-CjKE9/': 'auto|instagram:DeuOR-CjKE9',
            'https://pt.pinterest.com/pin/352688214591805615/': 'auto|pinterest:352688214591805615',
            'https://www.pinterest.com/pin/recipe-ideas--5911043260453436/': 'auto|pinterest:5911043260453436',
            'https://www.snapchat.com/@nasa/spotlight/W7_EDlXWTBiXAEEniNoMPwAAYe': 'auto|snapchat:W7_EDlXWTBiXAEEniNoMPwAAYe',
        }
        for url, key in cases.items():
            with self.subTest(url=url):
                self.assertEqual(delivery_cache.post_key(url, 'auto'), key)
        for url in ('https://www.snapchat.com/@nasa',  # today's story changes
                    'https://www.instagram.com/stories/highlights/18032893448824228/',
                    'https://www.youtube.com/playlist?list=PL123',
                    'https://www.youtube.com/post/Ugkxexample',
                    'https://pin.it/abc'):
            with self.subTest(url=url):
                self.assertIsNone(delivery_cache.post_key(url, 'auto'))
        self.assertNotEqual(delivery_cache.post_key(URL, 'auto'), delivery_cache.post_key(URL, 'mp3_320'))

    def test_saved_posts_expire_and_can_be_forgotten(self):
        entry = {'batches': [{'label': 'x', 'items': [{'kind': 'video', 'file_id': 'V'}]}]}
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'DATA_DIR': folder}):
            self.assertTrue(delivery_cache.store(URL, 'auto', entry))
            self.assertEqual(delivery_cache.lookup(URL, 'auto'), entry)
            self.assertIsNone(delivery_cache.lookup(URL, 'mp3_320'))
            with patch('delivery_cache.time.time', return_value=delivery_cache.time.time() + 31 * 86400):
                self.assertIsNone(delivery_cache.lookup(URL, 'auto'))
            delivery_cache.forget(URL, 'auto')
            self.assertIsNone(delivery_cache.lookup(URL, 'auto'))
            self.assertFalse(delivery_cache.store(URL, 'auto', {'batches': [{'items': [{'kind': 'video'}]}]}))


class SentBatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_file_ids_of_an_album_are_kept_and_sent_back_in_one_group(self):
        progress = {}
        batch = [bot.PreparedMedia('image', Path('a.jpg')),
                 bot.PreparedMedia('video', Path('b.mp4'), meta={'width': 720, 'height': 1280, 'duration': 9.6,
                                                                  'thumb': Path('t.jpg')})]
        result = [SimpleNamespace(photo=[SimpleNamespace(file_id='small'), SimpleNamespace(file_id='P')]),
                  SimpleNamespace(photo=(), video=SimpleNamespace(file_id='V'))]
        bot.remember_sent_batch(progress, result, batch, 'Caption')
        self.assertEqual(progress['cache_batches'], [{'label': 'Caption', 'items': [
            {'kind': 'image', 'file_id': 'P', 'fields': {}},
            {'kind': 'video', 'file_id': 'V', 'fields': {'width': 720, 'height': 1280, 'duration': 10}}]}])

        groups = []
        msg = SimpleNamespace(reply_media_group=AsyncMock(side_effect=lambda media: groups.append(media) or [1, 2]))
        sent = await bot.send_cached_delivery(msg, {'batches': progress['cache_batches'], 'kinds': ['image', 'video'],
                                                    'video_sizes': [[720, 1280]], 'bytes': 99}, progress)
        self.assertEqual(sent, 2)
        self.assertEqual([item.media for item in groups[0]], ['P', 'V'])
        self.assertEqual(groups[0][0].caption, 'Caption')
        self.assertEqual(progress['video_sizes'], {(720, 1280)})

    def test_an_album_telegram_kept_as_a_gif_is_not_saved(self):
        progress = {}
        batch = [bot.PreparedMedia('video', Path('a.mp4')), bot.PreparedMedia('video', Path('b.mp4'))]
        result = [SimpleNamespace(photo=(), video=None, animation=SimpleNamespace(file_id='G')),
                  SimpleNamespace(photo=(), video=SimpleNamespace(file_id='V'))]
        bot.remember_sent_batch(progress, result, batch, '')
        self.assertTrue(progress['cache_incomplete'])
        self.assertNotIn('cache_batches', progress)


class RunJobCacheTests(unittest.IsolatedAsyncioTestCase):
    def fixtures(self, folder):
        status = SimpleNamespace(photo=None, video=None, audio=None, document=None, animation=None,
                                 edit_text=AsyncMock(), delete=AsyncMock())
        video = SimpleNamespace(photo=(), video=SimpleNamespace(file_id='V1'), edit_reply_markup=AsyncMock())
        msg = SimpleNamespace(chat_id=1, reply_video=AsyncMock(return_value=video), reply_text=AsyncMock())
        context = SimpleNamespace(bot=SimpleNamespace(send_chat_action=AsyncMock()))
        clip = Path(folder) / 'clip.mp4'
        clip.write_bytes(b'fixture')
        return status, msg, context, clip

    async def test_the_second_request_is_sent_from_the_saved_copy(self):
        async def deliver(msg, files, caption, tmp, progress, **kwargs):
            result = await msg.reply_video(video='upload', caption=caption)
            progress.update(last_message=result, sent=1, delivered_kinds=['video'],
                            video_sizes={(1280, 720)}, delivered_bytes=170_000_000)
            bot.remember_sent_batch(progress, result, [bot.PreparedMedia(
                'video', Path('x.mp4'), meta={'width': 1280, 'height': 720, 'duration': 6881})], caption)
            return 1

        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'DATA_DIR': folder}):
            status, msg, context, clip = self.fixtures(folder)
            with patch('bot.download_in_worker', new_callable=AsyncMock, return_value=[clip]) as download, \
                    patch('bot.send_album', side_effect=deliver), patch('bot.classify', return_value='video'), \
                    patch('bot.has_audio', return_value=True), patch('bot.audio_sources', return_value=[]), \
                    patch('bot.create_action', return_value='a' * 20), \
                    patch('bot._job_locks', {}), patch('bot._global_sem', None):
                await bot.run_job(msg, context, 1, URL, 'auto', status)
                self.assertEqual(download.await_count, 1)
                msg.reply_video.reset_mock()
                again = SimpleNamespace(**{**vars(status), 'edit_text': AsyncMock()})
                await bot.run_job(msg, context, 2, URL, 'auto', again)
                self.assertEqual(download.await_count, 1)  # nothing downloaded the second time
            msg.reply_video.assert_awaited_once()
            self.assertEqual(msg.reply_video.call_args.kwargs['video'], 'V1')
            self.assertEqual(msg.reply_video.call_args.kwargs['width'], 1280)
            receipt = again.edit_text.call_args.args[0]
            self.assertIn('Media delivered', receipt)
            self.assertIn('instant', receipt)
            self.assertIsNotNone(msg.reply_video.return_value.edit_reply_markup.call_args)  # MP3 button

    async def test_a_refused_saved_copy_is_forgotten_and_downloaded_again(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'DATA_DIR': folder}):
            status, msg, context, clip = self.fixtures(folder)
            delivery_cache.store(URL, 'auto', {'batches': [{'label': '', 'items': [
                {'kind': 'video', 'file_id': 'stale', 'fields': {}}]}]})
            msg.reply_video = AsyncMock(side_effect=BadRequest('Wrong file identifier specified'))

            async def deliver(msg, files, caption, tmp, progress, **kwargs):
                progress.update(sent=1, delivered_kinds=['video'])
                return 1

            with patch('bot.download_in_worker', new_callable=AsyncMock, return_value=[clip]) as download, \
                    patch('bot.send_album', side_effect=deliver), patch('bot.classify', return_value='video'), \
                    patch('bot.has_audio', return_value=True), patch('bot.audio_sources', return_value=[]), \
                    patch('bot.create_action', return_value='a' * 20), \
                    patch('bot._job_locks', {}), patch('bot._global_sem', None):
                await bot.run_job(msg, context, 1, URL, 'auto', status)
            self.assertEqual(download.await_count, 1)
            self.assertIsNone(delivery_cache.lookup(URL, 'auto'))
            self.assertIn('Media delivered', status.edit_text.call_args.args[0])


if __name__ == '__main__':
    unittest.main()

"""Best renditions, CDN failover and parallel item downloads for Instagram, Snapchat and Pinterest."""
import random
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

import bot
from source_metadata import IncompletePost, pinterest_entries


class PinterestRenditionTests(unittest.TestCase):
    def test_equal_listed_sizes_are_ranked_by_pinterest_quality_key(self):
        # Real Pin 1084663891475263837: every variant listed as 640x1138, but
        # V_EXP7 is 2.2 Mbps, V_EXP4 really 540x960 and HLS mobile 360x640.
        listed = {key: {'url': f'https://v1.pinimg.com/videos/{key}.mp4', 'width': 640, 'height': 1138}
                  for key in ('V_EXP5', 'V_EXP4', 'V_EXP7', 'V_HLSV3_MOBILE', 'V_EXP3', 'V_EXP6')}
        entry = pinterest_entries({'id': '1', 'videos': {'video_list': listed}})[0]
        self.assertEqual([fmt['url'].rsplit('/', 1)[1] for fmt in entry['formats']],
                         ['V_EXP7.mp4', 'V_EXP6.mp4', 'V_EXP5.mp4', 'V_EXP4.mp4', 'V_EXP3.mp4', 'V_HLSV3_MOBILE.mp4'])

    def test_a_larger_listed_size_still_comes_first(self):
        listed = {'V_720P': {'url': 'https://v1.pinimg.com/videos/a.mp4', 'width': 720, 'height': 1280},
                  'V_HLSV4': {'url': 'https://v1.pinimg.com/videos/b.m3u8', 'width': 1080, 'height': 1920}}
        entry = pinterest_entries({'id': '1', 'videos': {'video_list': listed}})[0]
        self.assertEqual(entry['formats'][0]['url'], 'https://v1.pinimg.com/videos/b.m3u8')


class InstagramCdnTests(unittest.TestCase):
    def setUp(self):
        bot._failed_cdn_hosts.clear()

    def test_an_unreachable_edge_moves_to_the_main_host_and_is_remembered(self):
        edge = 'https://instagram.ftas2-2.fna.fbcdn.net/v/t51/1.jpg?stp=x&oh=sig&oe=1'
        main = 'https://scontent.cdninstagram.com/v/t51/1.jpg?stp=x&oh=sig&oe=1'
        checked = []

        def safe(url):
            checked.append(url)
            return 'ftas2-2' not in url

        with patch('bot.safe_remote_url', side_effect=safe):
            self.assertEqual(bot.usable_media_url(edge), main)
            checked.clear()
            self.assertEqual(bot.usable_media_url(edge.replace('1.jpg', '2.jpg')), main.replace('1.jpg', '2.jpg'))
        self.assertTrue(all('ftas2-2' not in url for url in checked))  # no second slow lookup

    def test_other_hosts_are_not_rewritten(self):
        with patch('bot.safe_remote_url', return_value=True):
            self.assertEqual(bot.usable_media_url('https://v1.pinimg.com/a.mp4'), 'https://v1.pinimg.com/a.mp4')
            main = 'https://scontent.cdninstagram.com/v/1.jpg'
            self.assertEqual(bot.usable_media_url(main), main)
        with patch('bot.safe_remote_url', return_value=False):
            self.assertIsNone(bot.usable_media_url('https://v1.pinimg.com/a.mp4'))

    def test_a_failing_download_is_retried_on_the_main_host(self):
        tried = []

        def download(url, out, **kwargs):
            tried.append(url.split('/')[2])
            if 'fbcdn' in url:
                raise RuntimeError('connect timeout')
            out.write_bytes(b'x')
            return True

        with tempfile.TemporaryDirectory() as folder, patch('transfer.download', side_effect=download):
            ok = bot._download_direct_file('https://instagram.fra5-1.fna.fbcdn.net/v/1.jpg?oh=s',
                                           Path(folder) / 'a.jpg', referer='https://www.instagram.com/')
        self.assertTrue(ok)
        self.assertEqual(tried, ['instagram.fra5-1.fna.fbcdn.net', 'scontent.cdninstagram.com'])


class ParallelItemTests(unittest.TestCase):
    def entries(self, count):
        return [{'kind': 'image', 'formats': [{'url': f'https://cdn.example/{index}.jpg'}]}
                for index in range(count)]

    def test_items_download_at_the_same_time_and_keep_source_order(self):
        sizes = {f'{index}.jpg': (100 + index, 50) for index in range(6)}
        running, peak = [0], [0]

        def fetch(url, out, *, referer, timeout=45):
            running[0] += 1
            peak[0] = max(peak[0], running[0])
            time.sleep(random.uniform(0.05, 0.2))
            Image.new('RGB', sizes[url.rsplit('/', 1)[1]], 'blue').save(out, 'JPEG')
            running[0] -= 1
            return True

        with tempfile.TemporaryDirectory() as folder, patch('bot._download_direct_file', side_effect=fetch), \
                patch('bot.safe_remote_url', return_value=True):
            files = bot.download_source_entries(self.entries(6), Path(folder) / 'post', 'https://www.instagram.com/')
            widths = []
            for path in files:
                with Image.open(path) as image:
                    widths.append(image.size[0])
        self.assertEqual(widths, [100, 101, 102, 103, 104, 105])
        self.assertGreater(peak[0], 1)

    def test_the_first_missing_item_in_source_order_is_reported(self):
        def fetch(url, out, *, referer, timeout=45):
            if url.endswith(('/1.jpg', '/3.jpg')):
                return False
            Image.new('RGB', (10, 10)).save(out, 'JPEG')
            return True

        with tempfile.TemporaryDirectory() as folder, patch('bot._download_direct_file', side_effect=fetch), \
                patch('bot.safe_remote_url', return_value=True):
            with self.assertRaisesRegex(IncompletePost, 'item 2/4 unavailable'):
                bot.download_source_entries(self.entries(4), Path(folder) / 'post', 'https://www.instagram.com/')


if __name__ == '__main__':
    unittest.main()

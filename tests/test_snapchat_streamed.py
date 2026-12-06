"""Snapchat profile and highlight pages streamed as Next.js server components (December 2026)."""
import json
import unittest
from unittest.mock import patch

import httpx

import bot
from source_metadata import snapchat_stream_entries, snapchat_stream_stories


def snap(index, kind='video'):
    return {'kind': kind, 'id': f'snap-{index}', 'src': f'https://cf-st.sc-cdn.net/d/{index}.1322?mo=x',
            'posterSrc': f'https://cf-st.sc-cdn.net/d/{index}.410'}


def streamed(*records):
    """A page whose records arrive through self.__next_f.push, like snapchat.com."""
    stream = ''.join(f'{index:x}:{json.dumps(record)}\n' for index, record in enumerate(records, 1))
    half = len(stream) // 2  # a record may be split across script tags
    return ''.join(f'<script>self.__next_f.push({json.dumps([1, part])})</script>'
                   for part in (stream[:half], stream[half:]))


def highlight_tile(ident, title, items):
    # The playback node also appears on its own, without the tile naming it.
    return {'tile': {'id': ident, 'title': title},
            'playback': {'kind': 'story', 'title': title,
                         'sequence': {'items': items, 'endedPolicy': 'advance', 'startIndex': 0}}}


PROFILE = streamed({'content': {'all': {'panel': [
    {'items': []},
    {'items': [highlight_tile('moon-joy', 'Moon Joy', [snap(1), snap(2), snap(3)]),
               highlight_tile('capsule', 'Full Capsule', [snap(4)]),
               highlight_tile('wallpapers', 'Wallpapers', [snap(5, 'image'), snap(6, 'image')])]},
]}}})
HIGHLIGHT = streamed(['$', '$L1e', None, {
    'sequence': {'items': [snap(7), snap(8)], 'endedPolicy': 'advance', 'startIndex': 0},
    'label': 'Highlight', 'surface': 'highlight_page', 'storyId': 'moon-joy'}])


class StreamedStoryTests(unittest.TestCase):
    def test_highlights_are_read_once_each_in_page_order(self):
        stories = snapchat_stream_stories(PROFILE)
        self.assertEqual([(story['id'], len(story['items'])) for story in stories],
                         [('moon-joy', 3), ('capsule', 1), ('wallpapers', 2)])

    def test_a_profile_link_gives_its_first_highlight_when_no_story_is_live(self):
        self.assertEqual([entry['url'] for entry in snapchat_stream_entries(PROFILE, '')],
                         [snap(index)['src'] for index in (1, 2, 3)])

    def test_a_highlight_or_snap_link_gives_exactly_that(self):
        self.assertEqual(snapchat_stream_entries(PROFILE, 'wallpapers'),
                         [{'url': snap(5)['src'], 'kind': 'image'}, {'url': snap(6)['src'], 'kind': 'image'}])
        self.assertEqual(snapchat_stream_entries(HIGHLIGHT, 'moon-joy'),
                         [{'url': snap(7)['src'], 'kind': 'video'}, {'url': snap(8)['src'], 'kind': 'video'}])
        self.assertEqual(snapchat_stream_entries(PROFILE, 'snap-4'), [{'url': snap(4)['src'], 'kind': 'video'}])
        self.assertEqual(snapchat_stream_entries(PROFILE, 'missing'), [])

    def test_an_unknown_item_kind_is_not_sent_as_an_incomplete_story(self):
        page = streamed({'sequence': {'items': [snap(1), {'kind': 'lens', 'id': 'x', 'src': 'https://x'}]},
                         'storyId': 'odd'})
        with self.assertRaisesRegex(RuntimeError, 'Incomplete story'):
            snapchat_stream_entries(page, 'odd')

    def test_bot_reads_streamed_profiles_and_explains_an_empty_one(self):
        url = 'https://www.snapchat.com/@nasa'
        response = httpx.Response(200, text=PROFILE, request=httpx.Request('GET', url))
        with patch('bot.fetch_public_page', return_value=response), patch('bot._metadata_cache', {}):
            info = bot.extract_snapchat_public(url)
        self.assertEqual(len(info['entries']), 3)

        empty = httpx.Response(200, text=streamed({'content': {}}), request=httpx.Request('GET', url))
        with patch('bot.fetch_public_page', return_value=empty), patch('bot._metadata_cache', {}):
            with self.assertRaises(bot.PublicMediaUnavailable) as caught:
                bot.extract_snapchat_public(url)
        self.assertIn('no public story or highlight', bot.friendly_error('snapchat', caught.exception))


if __name__ == '__main__':
    unittest.main()

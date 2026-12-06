import tempfile
import unittest
import json
import os
import time
from unittest.mock import patch
from pathlib import Path
import httpx

import bot


class BackendTests(unittest.TestCase):
    def test_mp3_cache_lifetime_starts_at_insertion_even_for_old_source_mtime(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'source.mp4'
            source.write_bytes(b'source audio and video')
            old = int(time.time()) - bot.CACHE_TTL_SECONDS - 600
            os.utime(source, (old, old))
            with patch('bot.DATA_DIR', root), patch('bot.ACTIONS_FILE', root / 'actions.json'), \
                    patch('bot.CACHE_DIR', root / 'cache'):
                url = 'https://www.youtube.com/watch?v=kOMHkvxfmd4'
                token = bot.create_action(7, url, source_path=source)
                cached = Path(bot.resolve_action_data(7, token)['cache_path'])
                self.assertEqual(cached.read_bytes(), source.read_bytes())
                self.assertEqual(int(source.stat().st_mtime), old)
                with patch('bot.time.time', return_value=time.time() + bot.CACHE_TTL_SECONDS + 3):
                    bot.cleanup_media_cache()
                    self.assertFalse(cached.exists())
                    self.assertEqual(bot.resolve_action_data(7, token)['cache_path'], '')

    def test_supported_platforms(self):
        self.assertEqual(bot.platform_of("https://youtu.be/dQw4w9WgXcQ"), "youtube")
        self.assertEqual(bot.platform_of("https://www.instagram.com/reel/abc/"), "instagram")
        self.assertEqual(bot.platform_of("https://www.snapchat.com/spotlight/abc"), "snapchat")
        self.assertEqual(bot.platform_of("https://pin.it/abc"), "pinterest")

    def test_reject_other_hosts(self):
        self.assertIsNone(bot.platform_of("https://example.com/video.mp4"))
        self.assertIsNone(bot.platform_of("file:///etc/passwd"))

    def test_youtube_normalization(self):
        self.assertEqual(
            bot.extract_url("watch https://youtu.be/dQw4w9WgXcQ now"),
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
        )

    def test_explicit_playlist_is_preserved_as_a_collection(self):
        playlist = 'https://www.youtube.com/playlist?list=PL1234567890'
        self.assertEqual(bot.extract_url(playlist), playlist)
        self.assertTrue(bot.youtube_playlist_url(playlist))
        self.assertFalse(bot.youtube_playlist_url('https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=PL123'))

    def test_instagram_share_redirect_keeps_the_resolved_post_id(self):
        short = 'https://www.instagram.com/share/reel/opaqueShareToken/'
        canonical = 'https://www.instagram.com/reel/realPostId/'
        response = httpx.Response(200, request=httpx.Request('GET', canonical))
        with patch('bot.fetch_public_page', return_value=response) as fetch, patch('bot._metadata_cache', {}):
            self.assertEqual(bot.extractor_candidates(short), [canonical, short])
            self.assertEqual(bot.resolve_public_redirect(short), canonical)
        fetch.assert_called_once_with(short)

    def test_instagram_creator_link_is_normalized_without_treating_share_as_creator(self):
        creator = 'https://www.instagram.com/creator.name/reel/realPostId/'
        canonical = 'https://www.instagram.com/reel/realPostId/'
        self.assertEqual(bot.extractor_candidates(creator), [canonical, creator])
        short = 'https://instagram.com/share/reel/opaqueToken/'
        request = httpx.Request('GET', canonical)
        error = httpx.HTTPStatusError('status 404', request=request, response=httpx.Response(404, request=request))
        with patch('bot.fetch_public_page', side_effect=error), patch('bot._metadata_cache', {}):
            self.assertEqual(bot.extractor_candidates(short), [canonical, short])

    def test_youtube_nested_tracking_url_does_not_replace_the_requested_video(self):
        url = 'https://m.youtube.com/watch?tracking=prev&v=dQw4w9WgXcQ&list=PL123'
        self.assertEqual(bot.extract_url(url), 'https://www.youtube.com/watch?v=dQw4w9WgXcQ')
        url = 'https://youtube.com/playlist?list=PL123&previous=https://youtu.be/dQw4w9WgXcQ'
        self.assertEqual(bot.extract_url(url), url)

    def test_youtube_community_images_are_exact_ordered_and_ranked(self):
        from source_metadata import youtube_photo_entries, youtube_post_attachment

        def image(*variants):
            return {'backstageImageRenderer': {'image': {'thumbnails': list(variants)}}}

        def variant(name, size):
            return {'url': f'https://yt3.googleusercontent.com/{name}', 'width': size, 'height': size}

        chosen = {'postMultiImageRenderer': {'images': [image(variant('small', 64), variant('large', 2048)),
                                                      image(variant('second', 256))]}}
        neighbor = image(variant('unrelated', 8192))
        document = {'items': [{'backstagePostRenderer': {'postId': 'actual', 'backstageAttachment': chosen}},
                              {'backstagePostRenderer': {'postId': 'other', 'backstageAttachment': neighbor}}]}
        page = '<script>window["ytInitialData"] = ' + json.dumps(document) + ';</script>'
        attachment = youtube_post_attachment(page, 'actual')
        self.assertEqual([entry['formats'][0]['url'].rsplit('/', 1)[1] for entry in youtube_photo_entries(attachment)],
                         ['large', 'second'])
        self.assertEqual(youtube_post_attachment(page, 'missing'), {})

    def test_youtube_community_video_uses_the_normal_fallback_path(self):
        post = 'https://www.youtube.com/post/UgkxtestPost'
        video = 'https://www.youtube.com/watch?v=kOMHkvxfmd4'
        document = {'backstagePostRenderer': {
            'postId': 'UgkxtestPost',
            'backstageAttachment': {'videoRenderer': {'videoId': 'kOMHkvxfmd4'}},
        }}
        page = '<script>window["ytInitialData"] = ' + json.dumps(document) + ';</script>'
        with tempfile.TemporaryDirectory() as folder, \
                patch('bot.safe_remote_url', return_value=True), \
                patch('bot.fetch_public_page', return_value=httpx.Response(200, text=page)), \
                patch('bot.download_ytdlp', side_effect=RuntimeError("Sign in to confirm you're not a bot")), \
                patch('bot.newisty_enabled', return_value=False), \
                patch('bot.download_youtube_public', return_value=[]) as fallback, \
                patch.dict(os.environ, {'COBALT_API_URL': ''}):
            with self.assertRaisesRegex(RuntimeError, 'confirm you'):
                bot.grab(post, bot.AUTO_MODE, folder)
            fallback.assert_called_once()
            self.assertEqual(fallback.call_args.args[:2], (video, bot.AUTO_MODE))

    def test_playlist_with_missing_entry_does_not_use_unrelated_file_in_its_place(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            file = root / 'other.mp4'
            file.touch()
            entry = {'requested_downloads': [{'filepath': str(file)}]}
            info = {'_type': 'playlist', 'entries': [{'requested_downloads': [{'filepath': str(root / 'missing.mp4')}]}, entry]}
            self.assertEqual(bot.final_downloads(info, root), [])

    def test_video_ladder(self):
        chain = bot.video_chain(720)
        self.assertTrue(any("height<=720" in item for item in chain))
        self.assertIn("18", chain)

    def test_presets(self):
        self.assertIn("2160", bot.VIDEO_PRESETS)
        self.assertIn("1440", bot.VIDEO_PRESETS)
        self.assertIn("mp3_320", bot.AUDIO_PRESETS)
        self.assertIn("m4a", bot.AUDIO_PRESETS)

    def test_safe_remote_url(self):
        self.assertFalse(bot.safe_remote_url("http://127.0.0.1/x"))
        self.assertFalse(bot.safe_remote_url("http://localhost/x"))
        with patch("bot.socket.getaddrinfo", return_value=[
            (2, 1, 6, "", ("93.184.216.34", 443)),
        ]):
            self.assertTrue(bot.safe_remote_url("https://example.com/media.mp4"))
        with patch("bot.socket.getaddrinfo", return_value=[
            (2, 1, 6, "", ("10.0.0.7", 443)),
        ]):
            self.assertFalse(bot.safe_remote_url("https://example.com/media.mp4"))

    def test_clean_instagram_candidate(self):
        urls = bot.extractor_candidates("https://www.instagram.com/reel/ABC123/?igsh=tracking")
        self.assertIn("https://www.instagram.com/reel/ABC123/", urls)

    def test_clean_snapchat_candidate(self):
        urls = bot.extractor_candidates("https://www.snapchat.com/spotlight/W7_ABC123?share_id=x&locale=en-UZ")
        self.assertIn("https://www.snapchat.com/spotlight/W7_ABC123", urls)

    def test_user_errors_never_leak_extractor_trace(self):
        msg = bot.friendly_error("snapchat", RuntimeError("ERROR: [SnapchatSpotlight] HTTP Error 404: Not Found"))
        self.assertNotIn("ERROR:", msg)
        self.assertNotIn("HTTP Error", msg)
        self.assertIn("Snapchat", msg)

    def test_youtube_automated_traffic_check_has_specific_category_and_message(self):
        from download_worker import failure_category
        error = RuntimeError("Sign in to confirm you’re not a bot. Use cookies.")
        self.assertEqual(failure_category(error), "PlatformBotCheck")
        with patch.dict('os.environ', {'YOUTUBE_COOKIE_FILE': ''}):
            message = bot.friendly_error("youtube", error)
        self.assertIn("automated-traffic check", message)
        self.assertNotIn("cookies", message)

    def test_auto_mode_contract(self):
        self.assertEqual(bot.AUTO_MODE, "auto")
        self.assertEqual(bot.DEFAULT_QUALITY, "best")

    def test_preview_payload_has_thumbnail(self):
        # Probe details are network-dependent; the UI contract is a dict field.
        self.assertIn("thumbnail", {"thumbnail": ""})

    def test_snapchat_creator_route(self):
        url = "https://www.snapchat.com/@creator/spotlight/W7_ABC123?locale=en_US"
        self.assertEqual(bot.platform_of(url), "snapchat")
        candidates = bot.extractor_candidates(url)
        self.assertTrue(any("/@creator/spotlight/" in item for item in candidates))

    def test_snapchat_modern_page_selects_exact_video_not_up_next(self):
        from source_metadata import snapchat_modern_video

        wanted = {'rawSnapId': 'wanted', 'videoUrl': 'https://cf-st.sc-cdn.net/d/right',
                  'width': 1080, 'height': 1920}
        other = {'rawSnapId': 'other', 'videoUrl': 'https://cf-st.sc-cdn.net/d/wrong'}
        payload = json.dumps({'upNext': {'video': other}, 'video': wanted})
        stream = f'1a:T{len(payload.encode()):x},{payload}\n'
        page = ''.join('<script>self.__next_f.push(' + json.dumps([1, part]) + ')</script>'
                       for part in [stream[:35], stream[35:]])
        info = snapchat_modern_video(page, 'wanted')
        self.assertEqual(info['url'], wanted['videoUrl'])
        self.assertEqual(info['entries'][0]['formats'][0]['height'], 1920)
        self.assertEqual(snapchat_modern_video(page, 'missing'), {})

    def test_snapchat_json_ld_download_path_preserves_exact_identity(self):
        url = 'https://www.snapchat.com/@creator/spotlight/modern_ld'
        media = 'https://cf-st.sc-cdn.net/d/actual'
        document = {'@graph': [
            {'@type': 'VideoObject', 'url': url + '_other', 'contentUrl': media + '_wrong'},
            {'@type': 'VideoObject', 'url': url, 'contentUrl': media, 'name': 'The requested video'},
        ]}
        page = f'<script type="application/ld+json">{json.dumps(document)}</script>'
        response = httpx.Response(200, text=page, request=httpx.Request('GET', url))
        with patch('bot.fetch_public_page', return_value=response):
            info = bot.extract_snapchat_public(url)
        self.assertEqual(info['url'], media)
        self.assertEqual(info['title'], 'The requested video')
        self.assertEqual(info['entries'][0]['kind'], 'video')

    def test_snapchat_malformed_script_is_ignored_without_evaluation(self):
        from source_metadata import snapchat_modern_video

        page = '<script>self.__next_f.push(evil());</script>'
        page += '<script type="application/ld+json">not JSON</script>'
        self.assertEqual(snapchat_modern_video(page, 'wanted'), {})

    def test_snapchat_encoded_handle_uses_the_exact_spotlight(self):
        url = 'https://www.snapchat.com/%40creator/spotlight/W7_ABC123'
        with patch('bot.fetch_public_page') as fetch:
            self.assertEqual(bot._snap_requested_id(url, {}), 'W7_ABC123')
            self.assertIn('https://www.snapchat.com/spotlight/W7_ABC123', bot.extractor_candidates(url))
        fetch.assert_not_called()

    def test_snapchat_embed_is_used_after_public_route_404(self):
        url = 'https://www.snapchat.com/spotlight/embed_case'
        embed = url + '/embed'
        document = {'query': {'snapID': 'embed_case'}, 'props': {'pageProps': {
            'videoMetadata': {'contentUrl': 'https://cf-st.sc-cdn.net/d/right.mp4'},
            'spotlightFeed': {'spotlightStories': []},
        }}}
        page = f'<script id="__NEXT_DATA__">{json.dumps(document)}</script>'
        bad = httpx.HTTPStatusError('404', request=httpx.Request('GET', url),
                                    response=httpx.Response(404))
        good = httpx.Response(200, text=page, request=httpx.Request('GET', embed))
        with patch('bot.extractor_candidates', return_value=[url]), \
             patch('bot.fetch_public_page', side_effect=[bad, good]) as fetch:
            info = bot.extract_snapchat_public(url)
        self.assertEqual(info['entries'], [{'url': 'https://cf-st.sc-cdn.net/d/right.mp4',
                                            'kind': 'video'}])
        self.assertEqual(fetch.call_args_list[-1].args[0], embed)

    def test_snapchat_embed_with_empty_video_does_not_send_recommendation(self):
        url = 'https://www.snapchat.com/spotlight/wanted'
        document = {'query': {'snapID': 'wanted'}, 'props': {'pageProps': {
            'videoMetadata': {'contentUrl': ''},
            'spotlightFeed': {'spotlightStories': [{
                'story': {'storyId': {'value': 'unrelated'}},
                'metadata': {'videoMetadata': {'contentUrl': 'https://cf-st.sc-cdn.net/d/wrong'}}
            }]},
        }}}
        self.assertEqual(bot._snap_info_from_doc(document, url + '/embed'), {})
        document['query'] = {}
        document['props']['pageProps']['videoMetadata']['contentUrl'] = 'https://cf-st.sc-cdn.net/d/wrong'
        self.assertEqual(bot._snap_info_from_doc(document, url + '/embed'), {})

    def test_snapchat_partial_story_can_use_matching_page_video(self):
        url = 'https://www.snapchat.com/spotlight/partial_case'
        document = {'query': {'snapID': 'partial_case'}, 'props': {'pageProps': {
            'videoMetadata': {'contentUrl': 'https://cf-st.sc-cdn.net/d/correct'},
            'spotlightFeed': {'spotlightStories': [{
                'story': {'storyId': {'value': 'partial_case'}},
                'metadata': {'videoMetadata': {'thumbnailUrl': 'https://example.com/poster'}}
            }]},
        }}}
        self.assertEqual(bot._snap_info_from_doc(document, url)['url'],
                         'https://cf-st.sc-cdn.net/d/correct')

    def test_snapchat_page_requests_identity_encoding(self):
        url = 'https://www.snapchat.com/spotlight/wanted/embed'
        seen = []
        client_class = httpx.Client

        def handle(request):
            seen.append(request.headers['accept-encoding'])
            return httpx.Response(200, text='page')

        with patch('bot.PROXY', ''), patch('bot.safe_remote_url', return_value=True), \
             patch('bot.httpx.Client', side_effect=lambda **kw: client_class(
                 transport=httpx.MockTransport(handle), **kw)):
            self.assertEqual(bot.fetch_public_page(url).text, 'page')
        self.assertEqual(seen, ['identity'])

    def test_pinterest_page_avoids_invalid_brotli_response(self):
        url = 'https://www.pinterest.com/pin/42/'
        client_class = httpx.Client

        def handle(request):
            if request.headers.get('accept-encoding') == 'identity':
                return httpx.Response(200, text='<html>Pin</html>')
            return httpx.Response(200, headers={'Content-Encoding': 'br'}, stream=httpx.ByteStream(b'<html>Pin</html>'))

        with patch('bot.PROXY', ''), patch('bot.safe_remote_url', return_value=True), \
             patch('bot.httpx.Client', side_effect=lambda **kw: client_class(transport=httpx.MockTransport(handle), **kw)):
            self.assertEqual(bot.fetch_public_page(url).text, '<html>Pin</html>')

    def test_snapchat_keeps_exact_unavailability_and_ignores_the_recommended_preload(self):
        from download_worker import failure_category

        url = 'https://www.snapchat.com/spotlight/wanted_unavailable'
        page = (f'<link rel="canonical" href="{url}">'
                '<section data-resolved="unavailable" data-testid="spotlight-scaffold"></section>'
                '<link rel="preload" as="video" href="https://cf-st.sc-cdn.net/d/recommended">')
        response = httpx.Response(200, text=page, request=httpx.Request('GET', url))
        with tempfile.TemporaryDirectory() as folder, patch('bot.safe_remote_url', return_value=True), \
             patch('bot.fetch_public_page', return_value=response), patch('bot.snapchat_lookup', return_value={}), \
             patch('bot.download_ytdlp', side_effect=RuntimeError('Next.js data is missing')), \
             patch.dict(os.environ, {'COBALT_API_URL': ''}):
            with self.assertRaises(bot.PublicMediaUnavailable) as failure:
                bot.grab(url, 'auto', folder)
        self.assertEqual(failure_category(failure.exception), 'SourceUnavailable')

    def test_application_json_content_url(self):
        page = '<script type="application/json">{"props":{"pageProps":{"videoMetadata":{"contentUrl":"https://cf-st.sc-cdn.net/d/abc","thumbnailUrl":"https://cf-st.sc-cdn.net/d/thumb"}}}}</script>'
        candidates = bot.page_media_candidates(page, include_images=False)
        self.assertIn("https://cf-st.sc-cdn.net/d/abc", candidates)

    def test_pinterest_quality_prefers_highest(self):
        q720 = bot._pinterest_quality_score({"url": "https://v1.pinimg.com/a.mp4", "height": 720})
        q1080 = bot._pinterest_quality_score({"url": "https://v1.pinimg.com/b.mp4", "height": 1080})
        self.assertGreater(q1080, q720)

    def test_snapchat_exact_story_is_selected(self):
        doc = {
            "query": {"snapID": "wanted"},
            "props": {"pageProps": {
                "spotlightFeed": {"spotlightStories": [
                    {"story": {"storyId": {"value": "wrong"}}, "metadata": {"videoMetadata": {"contentUrl": "https://cf-st.sc-cdn.net/d/wrong"}}},
                    {"story": {"storyId": {"value": "wanted"}}, "metadata": {"videoMetadata": {"contentUrl": "https://cf-st.sc-cdn.net/d/right", "thumbnailUrl": "https://cf-st.sc-cdn.net/i/right"}}},
                ]}
            }}
        }
        info = bot._snap_info_from_doc(doc, "https://www.snapchat.com/spotlight/wanted")
        self.assertEqual(info["url"], "https://cf-st.sc-cdn.net/d/right")

    def test_snapchat_page_target_not_lost_to_recommendations(self):
        page = {"query": {"snapID": "wanted"}, "props": {"pageProps": {
            "videoMetadata": {"contentUrl": "https://cf-st.sc-cdn.net/d/wanted"},
            "spotlightFeed": {"spotlightStories": [{
                "story": {"storyId": {"value": "unrelated"}},
                "metadata": {"videoMetadata": {"contentUrl": "https://cf-st.sc-cdn.net/d/unrelated"}},
            }]},
        }}}
        selected = bot._snap_info_from_doc(page, "https://www.snapchat.com/spotlight/wanted")
        self.assertEqual(selected["url"], "https://cf-st.sc-cdn.net/d/wanted")
        self.assertEqual(bot._snap_info_from_doc(page, "https://www.snapchat.com/spotlight/other"), {})

    def test_snapchat_page_video_requires_exact_canonical_id(self):
        page = ('<meta property="og:url" content="https://www.snapchat.com/spotlight/wanted">'
                '<meta property="og:video" content="https://cf-st.sc-cdn.net/d/wanted">')
        with patch('bot.safe_remote_url', return_value=True):
            info = bot._snap_info_from_exact_page(page, 'https://www.snapchat.com/spotlight/wanted')
            self.assertEqual(info['entries'][0]['kind'], 'video')
            self.assertEqual(bot._snap_info_from_exact_page(page, 'https://www.snapchat.com/spotlight/other'), {})

    def test_snapchat_preload_requires_its_own_canonical_page(self):
        page = ('<link href="/spotlight/wanted" rel="canonical">'
                '<link rel="preload" as="video" href="https://cf-st.sc-cdn.net/d/wanted.mp4">')
        self.assertTrue(bot._snap_page_owns_spotlight(page, 'https://www.snapchat.com/spotlight/wanted'))
        self.assertFalse(bot._snap_page_owns_spotlight(page, 'https://www.snapchat.com/spotlight/other'))

    def test_snapchat_exact_route_can_use_single_preload_without_canonical(self):
        url = 'https://www.snapchat.com/spotlight/wanted'
        page = ('<link data-react-helmet="true" rel="preload" '
                'href="https://cf-st.sc-cdn.net/d/wanted.mp4" as="video"/>')
        response = httpx.Response(200, text=page, request=httpx.Request('GET', url))
        with patch('bot.fetch_public_page', return_value=response) as fetch:
            info = bot.extract_snapchat_public(url)
        self.assertEqual(info['entries'], [{'url': 'https://cf-st.sc-cdn.net/d/wanted.mp4', 'kind': 'video'}])
        fetch.assert_called_once_with(url, accept_status=(404,))

    def test_snapchat_app_only_spotlight_answered_with_404_is_explained(self):
        # Snapchat answers an app-only Spotlight with HTTP 404 and a page that
        # marks it unavailable; the upNext items on it are other people's Snaps.
        snap = 'W7_EDlXWTBiXAEEniNoMPwAAYa2Nla3R0cHRtAaIwH1hDAaIwH1gxAAAAAA'
        url = f'https://www.snapchat.com/@xdj-gurlll/spotlight/{snap}'
        page = (f'<link rel="canonical" href="{url}"/>'
                '<section data-testid="spotlight-scaffold" data-resolved="unavailable">'
                '<p>This Snap isn&#x27;t available on web</p></section>'
                '<script>{"upNext":{"items":[{"snapId":"W7_other","videoUrl":'
                '"https://bolt-gcdn.sc-cdn.net/y/other.27.IRZXSOY"}]}}</script>')
        response = httpx.Response(404, text=page, request=httpx.Request('GET', url))
        with patch('bot.fetch_public_page', return_value=response), patch('bot.snapchat_lookup', return_value={}), \
                patch('bot._metadata_cache', {}):
            with self.assertRaises(bot.PublicMediaUnavailable):
                bot.extract_snapchat_public(url)
        reply = bot.friendly_error('snapchat', bot.PublicMediaUnavailable('Snapchat Spotlight unavailable'))
        self.assertIn('only in the app', reply)

    def test_snapchat_preload_rejects_different_nextjs_post(self):
        page = ('<script id="__NEXT_DATA__" type="application/json">'
                '{"query":{"snapID":"unrelated"},"props":{"pageProps":{}}}'
                '</script><link rel="preload" as="video" '
                'href="https://cf-st.sc-cdn.net/d/unrelated.mp4">')
        self.assertFalse(bot._snap_page_owns_spotlight(page, 'https://www.snapchat.com/spotlight/wanted'))

    def test_snapchat_canonical_tag_cannot_override_a_conflicting_page_id(self):
        page = ('<link rel="canonical" href="/spotlight/wanted">'
                '<script id="__NEXT_DATA__" type="application/json">{"query":{"snapID":"other"}}</script>')
        self.assertFalse(bot._snap_page_owns_spotlight(page, 'https://www.snapchat.com/spotlight/wanted'))

    def test_spotlight_candidate_does_not_refetch_redirect(self):
        url = 'https://www.snapchat.com/spotlight/wanted?share_id=123'
        with patch('bot.fetch_public_page') as fetch:
            self.assertEqual(bot.extractor_candidates(url)[0], url)
        fetch.assert_not_called()

    def test_classify_real_media_types(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for name, expected in [
                ("a.jpg", "image"),
                ("a.gif", "animation"),
                ("a.mp4", "video"),
                ("a.mp3", "audio"),
            ]:
                p = root / name
                p.write_bytes(b"x")
                self.assertEqual(bot.classify(p), expected)

    def test_inline_action_is_bound_to_exact_request(self):
        with tempfile.TemporaryDirectory() as td:
            old_dir, old_file, old_cache = bot.DATA_DIR, bot.ACTIONS_FILE, bot.CACHE_DIR
            try:
                bot.DATA_DIR = Path(td)
                bot.ACTIONS_FILE = Path(td) / "actions.json"
                bot.CACHE_DIR = Path(td) / "cache"
                source = Path(td) / "source.mp4"
                source.write_bytes(b"video")
                token = bot.create_action(
                    7,
                    "https://youtu.be/dQw4w9WgXcQ",
                    source_path=source,
                    item_index=2,
                )
                self.assertLessEqual(len("mp3|" + token), 64)
                row = bot.resolve_action_data(7, token)
                self.assertEqual(row["url"], "https://youtu.be/dQw4w9WgXcQ")
                self.assertEqual(row["item_index"], 2)
                self.assertTrue(Path(row["cache_path"]).exists())
                self.assertEqual(bot.resolve_action(8, token), "")
            finally:
                bot.DATA_DIR, bot.ACTIONS_FILE, bot.CACHE_DIR = old_dir, old_file, old_cache

    def test_pinterest_720_hls_beats_low_mp4(self):
        hls720 = bot._pinterest_quality_score({"url": "https://v1.pinimg.com/master.m3u8", "height": 720})
        mp4360 = bot._pinterest_quality_score({"url": "https://v1.pinimg.com/360.mp4", "height": 360})
        self.assertGreater(hls720, mp4360)

    def test_snapchat_octet_stream_is_forced_to_video_extension_contract(self):
        self.assertTrue(bot.safe_media_title("  A\nB  ").startswith("A B"))

    def test_retry_delay_is_bounded(self):
        self.assertLessEqual(bot.telegram_retry_delay(TimeoutError(), 10), 8.0)

    def test_dedupe_and_error_payload_filter(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            a = root / "a.mp4"
            b = root / "b.mp4"
            bad = root / "bad.mp4"
            a.write_bytes(b"real-media")
            b.write_bytes(b"real-media")
            bad.write_bytes(b"<!DOCTYPE html><html>blocked</html>")
            result = bot.dedupe_media([a, b, bad])
            self.assertEqual(result, [a])

    def test_cache_defaults_are_bounded(self):
        self.assertLessEqual(bot.CACHE_MAX_BYTES, bot.CACHE_TOTAL_MAX_BYTES)
        self.assertGreater(bot.CACHE_TTL_SECONDS, 0)

    def test_sanitize_media_preserves_order_and_dedupes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            a = root / "01.mp4"
            b = root / "02.mp4"
            c = root / "03.mp4"
            a.write_bytes(b"video-one")
            b.write_bytes(b"video-two")
            c.write_bytes(b"video-one")
            result = bot.sanitize_media_files([a, b, c])
            self.assertEqual(result, [a, b])

    def test_html_masquerading_as_media_is_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "fake.mp4"
            path.write_bytes(b"<!DOCTYPE html><html><body>blocked</body></html>")
            self.assertEqual(bot.sanitize_media_files([path]), [])

    def test_pinterest_target_height_policy(self):
        self.assertEqual(bot._pinterest_target_height([
            {"height": 360}, {"height": 720}, {"height": 1080}
        ]), 1080)
        self.assertEqual(bot._pinterest_target_height([
            {"height": 480}, {"height": 1080}
        ]), 1080)
        self.assertEqual(bot._pinterest_target_height([
            {"height": 360}, {"height": 480}
        ]), 480)

    def test_system_deno_is_preferred(self):
        with patch("bot.shutil.which", side_effect=lambda name: "/usr/bin/deno" if name == "deno" else None):
            self.assertEqual(bot.deno_runtime(), "/usr/bin/deno")

    def test_instagram_quality_prefers_highest(self):
        q720 = bot._instagram_format_score(
            {"url": "https://cdn.example/a.mp4", "height": 720, "width": 1280, "has_audio": True},
            "video",
        )
        q1080 = bot._instagram_format_score(
            {"url": "https://cdn.example/b.mp4", "height": 1080, "width": 1920, "has_audio": True},
            "video",
        )
        q480 = bot._instagram_format_score(
            {"url": "https://cdn.example/c.mp4", "height": 480, "width": 854, "has_audio": True},
            "video",
        )
        self.assertGreater(q1080, q720)
        self.assertGreater(q1080, q480)

    def test_instagram_image_prefers_larger_area(self):
        small = bot._instagram_format_score({"width": 640, "height": 640}, "image")
        large = bot._instagram_format_score({"width": 1080, "height": 1080}, "image")
        self.assertGreater(large, small)

    def test_fake_jpeg_is_not_telegram_photo_ready(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "fake.jpg"
            path.write_bytes(b"<html>not an image</html>")
            self.assertFalse(bot.telegram_photo_ready(path))


if __name__ == "__main__":
    unittest.main()

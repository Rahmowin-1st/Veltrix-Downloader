"""Exact-post metadata adapters. Never search recommendations or poster URLs."""
from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from fractions import Fraction
from urllib.parse import unquote, urlparse, urlunparse


class IncompletePost(RuntimeError):
    """A known post is incomplete. Another extractor must recover every slot."""

    def __init__(self, message: str, expected_kinds: tuple[str, ...]):
        super().__init__(message)
        self.expected_kinds = expected_kinds


class PublicMediaUnavailable(RuntimeError):
    """The exact post's public page explicitly marked the media unavailable."""


class MediaTooLong(RuntimeError):
    """The media is longer than the bot's configured maximum duration."""


def media_quality(fmt: dict) -> tuple[float, float, float]:
    def number(value):
        try:
            return max(0, float(value or 0))
        except (ValueError, TypeError):
            return 0

    width, height = number(fmt.get('width')), number(fmt.get('height'))
    return width * height or max(width, height), number(fmt.get('fps')), number(fmt.get('bitrate') or fmt.get('tbr'))


def youtube_post_attachment(page: str, post_id: str) -> dict:
    """Read the one Community post that owns the requested ID."""
    for match in re.finditer(r'(?:\bytInitialData\b\s*=|\[\s*["\']ytInitialData["\']\s*\]\s*=)\s*(?=\{)', page):
        try:
            document, _ = json.JSONDecoder().raw_decode(page, match.end())
        except ValueError:
            continue
        for node in dictionaries(document):
            for name in ('backstagePostRenderer', 'postRenderer'):
                post = node.get(name)
                if isinstance(post, dict) and post.get('postId') == post_id:
                    attachment = post.get('backstageAttachment') or post.get('attachment')
                    if isinstance(attachment, dict) and attachment:
                        return attachment
    return {}


def youtube_photo_entries(attachment: dict) -> list[dict]:
    """Use attached images only, with each post or poll image in source order."""
    if 'backstageImageRenderer' in attachment:
        images = [attachment['backstageImageRenderer'].get('image') or {}]
    elif 'postMultiImageRenderer' in attachment:
        images = [(row.get('backstageImageRenderer') or {}).get('image') or {}
                  for row in attachment['postMultiImageRenderer'].get('images', [])]
    else:
        poll = attachment.get('pollRenderer') or attachment.get('imagePollRenderer') or {}
        images = [row['image'] for row in poll.get('choices', []) if row.get('image')]

    entries = []
    for image in images:
        formats = []
        for row in image.get('thumbnails', []):
            if not isinstance(row, dict) or not isinstance(row.get('url'), str):
                continue
            parsed = urlparse(row['url'])
            host = parsed.hostname or ''
            if parsed.scheme == 'https' and (host.endswith('.googleusercontent.com') or host in {'i.ytimg.com', 'yt3.ggpht.com'}):
                formats.append(row)
        formats.sort(key=media_quality, reverse=True)
        # The listed sizes stop at 640 px, re-encoded as WebP. "=s0" asks
        # Google's image server for the uploaded original in full size.
        if formats and re.search(r'=s\d+[\w-]*$', formats[0]['url']) and 'ytimg' not in formats[0]['url']:
            formats.insert(0, {'url': re.sub(r'=s\d+[\w-]*$', '=s0', formats[0]['url'])})
        entries.append({'kind': 'image', 'formats': formats})
    return entries


def dictionaries(document):
    """Walk JSON containers without descending through scalar values."""
    pending = [document]
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            yield node
            pending.extend(node.values())
        elif isinstance(node, list):
            pending.extend(node)


def snapchat_page_documents(page: str) -> list:
    """JSON-LD blocks and streamed Next.js (React Server Components) records of a page."""
    decoder = json.JSONDecoder()
    documents, chunks = [], []
    for script in re.finditer(r'<script\b([^>]*)>(.*?)</script\s*>', page, re.I | re.S):
        body = script[2].strip()
        if re.search(r'\btype\s*=\s*["\']application/ld\+json["\']', script[1], re.I):
            try:
                documents.append(json.loads(body))
            except ValueError:
                pass
        for marker in re.finditer(r'\bself\.__next_f\.push\(\s*', body):
            try:
                chunk, _ = decoder.raw_decode(body, marker.end())
            except ValueError:
                continue
            if isinstance(chunk, list) and len(chunk) == 2 and chunk[0] == 1 and isinstance(chunk[1], str):
                chunks.append(chunk[1])
    # A record can span several script tags. Text records prefix JSON with
    # T<byte length>, while model records start directly with the JSON value.
    stream = ''.join(chunks)
    for marker in re.finditer(r'(?:^|\n)[0-9a-f]+:(?:T[0-9a-f]+,)?(?=[{\[])', stream):
        try:
            document, _ = decoder.raw_decode(stream, marker.end())
            documents.append(document)
        except ValueError:
            continue
    return documents


def snapchat_modern_video(page: str, requested_id: str) -> dict:
    """Read the requested Spotlight from JSON-LD or streamed Next.js data."""
    documents = snapchat_page_documents(page)
    formats, title = [], ''
    for document in documents:
        for item in dictionaries(document):
            if item.get('rawSnapId') == requested_id:
                url = item.get('videoUrl')
            elif item.get('@type') == 'VideoObject':
                identity = item.get('url')
                parsed = urlparse(identity) if isinstance(identity, str) else None
                if (parsed is None or parsed.hostname not in {'snapchat.com', 'www.snapchat.com'}
                        or not re.fullmatch(r'/(?:@[^/]+/)?spotlight/' + re.escape(requested_id) + r'/?', parsed.path)):
                    continue
                url = item.get('contentUrl')
            else:
                continue
            if not isinstance(url, str) or not url.startswith('https://'):
                continue
            if any(fmt['url'] == url for fmt in formats):
                continue
            formats.append({'url': url, 'width': item.get('width'), 'height': item.get('height')})
            title = title or str(item.get('caption') or item.get('name') or '')
    if not formats:
        return {}
    formats.sort(key=media_quality, reverse=True)
    return {'id': requested_id, 'url': formats[0]['url'], 'title': title,
            'entries': [{'kind': 'video', 'formats': formats}]}


def _snap_sequence(node) -> list | None:
    sequence = node.get('sequence') if isinstance(node, dict) else None
    items = sequence.get('items') if isinstance(sequence, dict) else None
    if isinstance(items, list) and items and all(isinstance(item, dict) and 'src' in item for item in items):
        return items
    return None


def snapchat_stream_stories(page: str) -> list[dict]:
    """Stories and highlights of a streamed Snapchat profile or highlight page, in page order.

    Since December 2026 these pages carry no __NEXT_DATA__. A profile lists its
    highlights as {tile: {id, title}, playback: {kind, sequence: {items}}}; a
    highlight page as {sequence: {items}, label, storyId}. Each item is
    {kind: video|image, id, src}.
    """
    def in_page_order(node):
        # dictionaries() walks a stack (last child first); a profile's first
        # highlight must stay first.
        pending = [node]
        while pending:
            current = pending.pop()
            if isinstance(current, dict):
                yield current
                pending.extend(reversed(list(current.values())))
            elif isinstance(current, list):
                pending.extend(reversed(current))

    stories, seen = [], set()
    for document in snapchat_page_documents(page):
        for node in in_page_order(document):
            items = _snap_sequence(node)
            if items is not None:
                ident, label = node.get('storyId'), str(node.get('label') or node.get('surface') or '')
            elif isinstance(node.get('playback'), dict) and (items := _snap_sequence(node['playback'])) is not None:
                tile = node.get('tile') if isinstance(node.get('tile'), dict) else {}
                ident, label = tile.get('id'), str(tile.get('title') or node['playback'].get('title') or '')
            else:
                continue
            # A highlight's playback node is reached again on its own, without
            # the tile that names it: the same items are one story.
            key = tuple(item.get('id') or item.get('src') for item in items)
            if key in seen:
                continue
            seen.add(key)
            stories.append({'id': ident if isinstance(ident, str) else None, 'label': label, 'items': items})
    return stories


def snapchat_stream_entries(page: str, requested: str) -> list[dict]:
    """The requested story, highlight or single snap of a streamed page as media entries.

    requested is the last part of the link: empty or "story"/"highlights" for
    a profile (its current story, otherwise its first highlight), a highlight
    ID, or a snap ID.
    """
    stories = snapchat_stream_stories(page)
    if requested in {'', 'story', 'stories', 'highlights'}:
        current = [story for story in stories if 'highlight' not in story['label'].lower()
                   and story['id'] is None]
        chosen = (current or stories)[:1]
        items = chosen[0]['items'] if chosen else []
    else:
        items = next((story['items'] for story in stories if story['id'] == requested), [])
        if not items:
            items = [item for story in stories for item in story['items'] if item.get('id') == requested][:1]
    entries = []
    for item in items:
        kind, url = item.get('kind'), item.get('src')
        if kind not in {'video', 'image'} or not isinstance(url, str) or not url.startswith('https://'):
            raise RuntimeError('Incomplete story metadata')
        entries.append({'url': url, 'kind': kind})
    return entries


def instagram_dash_formats(item: dict, media_type: str) -> list[dict]:
    """Read full-object representations from this item's DASH metadata only.

    SegmentBase byte ranges describe a complete object. SegmentTemplate/List
    need a segmented downloader and must never be mistaken for a complete file.
    """
    dash_info = item.get('dash_info') if isinstance(item.get('dash_info'), dict) else {}
    manifests = [item.get('video_dash_manifest'), dash_info.get('video_dash_manifest')]
    candidates = []
    for manifest in manifests:
        if (not isinstance(manifest, str) or len(manifest) > 2 * 1024 * 1024
                or '<!DOCTYPE' in manifest.upper() or '<!ENTITY' in manifest.upper()):
            continue
        try:
            root = ET.fromstring(manifest)
        except ET.ParseError:
            continue
        pending = [(root, {})]
        while pending:
            node, inherited = pending.pop()
            fields = {**inherited, **node.attrib}
            children = list(node)
            tags = [child.tag.rsplit('}', 1)[-1] for child in children]
            if {'SegmentTemplate', 'SegmentList', 'ContentProtection'}.intersection(tags):
                continue
            kind = fields.get('contentType') or fields.get('mimeType', '').split('/')[0]
            if node.tag.rsplit('}', 1)[-1] == 'Representation' and kind == media_type:
                try:
                    fps = float(Fraction(fields.get('frameRate') or '0'))
                except (ValueError, ZeroDivisionError):
                    fps = 0
                for child, tag in zip(children, tags):
                    url = (child.text or '').strip()
                    if tag == 'BaseURL' and url.startswith('https://'):
                        candidates.append({'url': url, 'width': fields.get('width'), 'height': fields.get('height'),
                                           'fps': fps, 'bitrate': fields.get('bandwidth')})
            pending.extend((child, fields) for child in reversed(children))
    unique = {}
    for row in sorted(candidates, key=media_quality, reverse=True):
        unique.setdefault(row['url'], row)
    return list(unique.values())


def instagram_dash_audio_urls(item: dict) -> list[str]:
    return [row['url'] for row in instagram_dash_formats(item, 'audio')]


def instagram_audio_urls(item: dict, *, include_children: bool = True, include_dash: bool = True) -> list[str]:
    urls = instagram_dash_audio_urls(item) if include_dash else []
    # These fields belong to the selected post, not related posts or album art.
    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key in {"progressive_download_url", "audio_src", "audio_url"}:
                    if isinstance(value, str) and value.startswith("https://"):
                        urls.append(value)
                elif isinstance(value, (dict, list)):
                    walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
    for key in ("music_metadata", "clips_metadata", "music_info", "audio", "audio_info"):
        walk(item.get(key))
    # Carousel children may own the music metadata even when the parent does
    # not. Do not walk the whole response: it may include recommended posts.
    for child in (item.get("carousel_media") or []) if include_children else []:
        if isinstance(child, dict):
            urls.extend(instagram_audio_urls(child))
    for edge in ((item.get("edge_sidecar_to_children") or {}).get("edges") or []) if include_children else []:
        child = edge.get("node") if isinstance(edge, dict) else None
        if isinstance(child, dict):
            urls.extend(instagram_audio_urls(child))
    return list(dict.fromkeys(urls))


def pinterest_post_audio_urls(pin: dict) -> list[str]:
    """Read only music attached to this pin, never related-pin metadata."""
    urls = []

    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key in {"audio_url", "audio_src", "progressive_download_url"}:
                    if isinstance(value, str) and value.startswith("https://"):
                        urls.append(value)
                elif key == "url" and isinstance(value, str) and value.startswith("https://"):
                    # Music objects often contain artwork URLs too.
                    path = value.split("?", 1)[0].lower()
                    if path.endswith((".m4a", ".mp3", ".aac", ".ogg", ".opus", ".wav")):
                        urls.append(value)
                elif isinstance(value, (dict, list)):
                    walk(value)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    # Only a post-wide soundtrack can safely be applied to every silent slot.
    for key in ("audio", "music", "music_metadata", "soundtrack", "sound"):
        value = pin.get(key)
        if isinstance(value, str) and value.startswith("https://"):
            urls.append(value)
        else:
            walk(value)
    return list(dict.fromkeys(urls))


def instagram_extractor(downloader):
    """Extend the pinned parth parser without changing its network behavior."""
    from parth_dl.extractors import MediaExtractor

    def with_api_video(child):
        if not child.get('video_versions'):
            if formats := instagram_dash_formats(child, 'video'):
                return {**child, 'video_versions': formats}
        return child

    def with_graphql_video(child):
        if not child.get('video_url'):
            if formats := instagram_dash_formats(child, 'video'):
                best = formats[0]
                return {**child, 'is_video': True, 'video_url': best['url'],
                        'dimensions': {'width': best['width'], 'height': best['height']}}
        return child

    class CompleteMediaExtractor(MediaExtractor):
        def _parse_media_item(self, item):
            children = item.get('carousel_media') or []
            prepared = ({**item, 'carousel_media': [with_api_video(child) for child in children]}
                        if children else with_api_video(item))
            result = super()._parse_media_item(prepared)
            expected = max(int(item.get("carousel_media_count") or 0), len(item.get("carousel_media") or [item]))
            if len(result.get("entries") or []) != expected:
                raise RuntimeError("Incomplete Instagram carousel metadata")
            result["audio_urls"] = instagram_audio_urls(item, include_children=False, include_dash=False)
            for entry, child in zip(result['entries'], children or [item]):
                if entry['kind'] == 'image' and child.get('media_type') == 2:
                    raise RuntimeError('Incomplete Instagram video metadata')
                entry['audio_urls'] = (instagram_audio_urls(child, include_children=False) if children
                                       else instagram_dash_audio_urls(child))
                if entry['kind'] == 'video':
                    entry['formats'].extend(instagram_dash_formats(child, 'video'))
            return result

        def _parse_graphql_media(self, item):
            sidecar = item.get("edge_sidecar_to_children") or {}
            edges = sidecar.get('edges') or []
            prepared = with_graphql_video(item)
            if edges:
                prepared = {**item, 'edge_sidecar_to_children': {
                    **sidecar, 'edges': [{**edge, 'node': with_graphql_video(edge.get('node') or {})}
                                         for edge in edges]}}
            result = super()._parse_graphql_media(prepared)
            expected = max(int(sidecar.get("count") or 0), len(sidecar.get("edges") or [item]))
            if len(result.get("entries") or []) != expected:
                raise RuntimeError("Incomplete Instagram carousel metadata")
            result["audio_urls"] = instagram_audio_urls(item, include_children=False, include_dash=False)
            for entry, child in zip(result['entries'], [edge.get('node') or {} for edge in edges] or [item]):
                entry['audio_urls'] = (instagram_audio_urls(child, include_children=False) if edges
                                       else instagram_dash_audio_urls(child))
                if entry['kind'] == 'video':
                    entry['formats'].extend(instagram_dash_formats(child, 'video'))
                elif entry['kind'] == 'image':
                    entry['formats'].extend({'url': row['src'], 'width': row.get('config_width'),
                                             'height': row.get('config_height')}
                                            for row in (child.get('display_resources') or [])
                                            if isinstance(row, dict) and row.get('src'))
            return result

    # Preserve the existing extractor's rate limiter and request configuration.
    downloader.media_extractor.__class__ = CompleteMediaExtractor
    return downloader


# Pinterest video variants from best to worst when their listed sizes are equal.
PINTEREST_VIDEO_RANK = {'V_720P': 9, 'V_EXP7': 8, 'V_EXP6': 7, 'V_EXP5': 6, 'V_EXP4': 5, 'V_EXP3': 4,
                        'V_HLSV4': 3, 'V_HLSV3_WEB': 2, 'V_HLSV3_MOBILE': 1}


def pinterest_entries(pin: dict) -> list[dict]:
    """Build the complete ordered list from one pin, with video taking priority."""
    def media(node):
        video = node.get("videos") or node.get("video")
        if video:
            variants = [(key, v) for key, v in (video.get('video_list') or {}).items()
                        if isinstance(v, dict) and v.get("url")]
            if not variants:
                raise RuntimeError("Incomplete Pinterest video metadata; poster rejected")
            # Pinterest often lists every variant with the same width and
            # height; the key tells them apart (V_EXP7 2.2 Mbps 640x1138,
            # V_EXP4 really 540x960, HLS mobile 360x640).
            variants.sort(key=lambda kv: (media_quality(kv[1]), PINTEREST_VIDEO_RANK.get(kv[0], 0)), reverse=True)
            formats = [v for _, v in variants]
            return {'kind': 'video', 'formats': formats,
                    'audio_urls': pinterest_post_audio_urls(node) if node is not pin else []}
        if node.get("is_video") or node.get("type") == "story_pin_video_block":
            raise RuntimeError("Incomplete Pinterest video metadata; poster rejected")
        images = node.get("images") or (node.get("image") or {}).get("images") or {}
        if node.get("audio") and (node.get("type") == "story_pin_music_block" or
                                  not images and not node.get("image_signature")):
            audio = node["audio"]
            audio_url = audio.get('audio_url') or audio.get('url') if isinstance(audio, dict) else audio
            return {'kind': 'audio', 'formats': [{'url': audio_url}]}
        original = [v for key, v in images.items() if key in {'orig', 'original', 'originals'}
                    and isinstance(v, dict) and v.get('url')]
        formats = sorted([v for v in images.values() if isinstance(v, dict) and v.get('url')],
                         key=media_quality, reverse=True)
        if not original:
            sig = node.get("image_signature")
            if isinstance(sig, str) and re.fullmatch(r'[a-fA-F0-9]{6,128}', sig):
                base = f"https://i.pinimg.com/originals/{sig[:2]}/{sig[2:4]}/{sig[4:6]}/{sig}"
                original = [{'url': base + ext} for ext in ('.jpg', '.png', '.webp', '.gif')]
            elif formats:
                best = urlparse(formats[0]['url'])
                if best.hostname == 'i.pinimg.com' and re.match(r'^/\d+x(?:\d+)?/', best.path):
                    path = re.sub(r'^/\d+x(?:\d+)?/', '/originals/', best.path)
                    original = [{'url': urlunparse(best._replace(path=path))}]
        if not (formats or original):
            raise RuntimeError("Incomplete Pinterest image metadata")
        return {'kind': 'image', 'formats': list({v['url']: v for v in original + formats}.values())}

    post_music = [{"kind": "audio", "scope": "post", "formats": [{"url": url}]}
                  for url in pinterest_post_audio_urls(pin)]
    if pin.get("story_pin_data"):
        result = []
        for page in pin["story_pin_data"].get("pages") or []:
            for block in page.get("blocks") or []:
                kind = block.get("type", "")
                if kind in {"story_pin_paragraph_block", "story_pin_product_sticker_block", "story_pin_static_sticker_block"}:
                    continue
                result.append(media({"image_signature": page.get("image_signature"), **block}))
        if not result:
            raise RuntimeError("Incomplete Pinterest story metadata")
        used = {fmt.get("url") for entry in result if entry["kind"] == "audio"
                for fmt in entry["formats"]}
        return result + [entry for entry in post_music if entry["formats"][0]["url"] not in used]
    if pin.get("carousel_data"):
        slots = pin["carousel_data"].get("carousel_slots") or []
        if not slots:
            raise RuntimeError("Incomplete Pinterest carousel metadata")
        return [media(slot) for slot in slots] + post_music
    item = media(pin)
    primary_urls = {fmt.get('url') for fmt in item['formats']}
    return [item] + [entry for entry in post_music if entry['formats'][0]['url'] not in primary_urls]


def find_pinterest_pin(document, pin_id: str) -> dict:
    candidates = [node for node in dictionaries(document) if str(node.get('id')) == pin_id and
                  any(node.get(k) for k in ('images', 'videos', 'carousel_data', 'story_pin_data', 'audio'))]
    return max(candidates, key=lambda p: (bool(p.get("story_pin_data") or p.get("carousel_data")),
                                         bool(p.get("videos")), len(p)), default={})


def pinterest_relay_pin(page: str, pin_id: str) -> dict:
    """Adapt the exact Pin query embedded in the current public web page."""
    def media(node):
        video = node.get('videos') or node.get('video')
        return {'images': {key.removeprefix('images_'): value for key, value in node.items()
                           if key.startswith('images_') and isinstance(value, dict)},
                'videos': {'video_list': video.get('videoList')} if video else None,
                'image_signature': node.get('imageSignature')}

    def story_detail(story):
        return sum(len(block) for page in (story.get('pages') or []) for block in (page.get('blocks') or []))

    block_types = {'StoryPinImageBlock': 'story_pin_image_block',
                   'StoryPinVideoBlock': 'story_pin_video_block',
                   'StoryPinMusicBlock': 'story_pin_music_block',
                   'StoryPinParagraphBlock': 'story_pin_paragraph_block',
                   'StoryPinProductStickerBlock': 'story_pin_product_sticker_block',
                   'StoryPinStaticStickerBlock': 'story_pin_static_sticker_block'}
    decoder = json.JSONDecoder()
    comma = re.compile(r'\s*,\s*')
    exact = {}
    missing = False
    for match in re.finditer(r'\bwindow\.__PWS_RELAY_REGISTER_COMPLETED_REQUEST__\(\s*', page):
        try:
            query, end = decoder.raw_decode(page, match.end())
            separator = comma.match(page, end)
            if not isinstance(query, str) or not separator:
                continue
            response, _ = decoder.raw_decode(page, separator.end())
            result = response['data']['v3GetPinQueryv2']
            if result.get('__typename') == 'PinNotFound':
                variables = json.loads(unquote(query))['variables']
                missing |= str(variables.get('pinId')) == pin_id
                continue
            pin = result['data']
        except (ValueError, TypeError, KeyError, AttributeError):
            continue
        if (not isinstance(pin, dict) or str(pin.get('entityId')) != pin_id
                or pin.get('__typename') != 'Pin'):
            continue
        if pin.get('isViewerRestricted') or pin.get('carouselData'):
            # Relay carousel slots can contain covers without their media types.
            return {}
        for key, value in pin.items():
            if value is not None and (key != 'storyPinData' or story_detail(value) >= story_detail(exact.get(key) or {})):
                exact[key] = value

    if not exact:
        if missing:
            raise PublicMediaUnavailable('Pinterest Pin not found on the public page')
        return {}
    result = {'id': pin_id, **media(exact), 'is_video': bool(exact.get('videoStatus'))}
    if story := exact.get('storyPinData'):
        pages = []
        for page_data in story.get('pages') or []:
            blocks = []
            for block in page_data.get('blocks') or []:
                kind = block_types.get(block.get('__typename'))
                if not kind:
                    raise RuntimeError('Incomplete Pinterest story block metadata')
                audio = block.get('audio') or block.get('audioUrl')
                if kind == 'story_pin_music_block' and not audio:
                    raise RuntimeError('Incomplete Pinterest story music metadata')
                blocks.append({'type': kind, **media(block), 'audio': audio})
            pages.append({'blocks': blocks})
        result['story_pin_data'] = {'pages': pages}
    return result

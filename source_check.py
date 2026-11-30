#!/usr/bin/env python3
"""Check public links through the bot's real download path, without Telegram.

    python source_check.py <link> [<link> ...]   check these links
    python source_check.py --samples [platform]  check the sample links below
    python source_check.py --mode mp3_320 <link> check the MP3 route

Each link runs ``bot.grab()`` in a temporary folder and prints one JSON line:
platform, item kinds, resolution, audio codec and duration. Media is deleted
afterwards. GitHub Actions runs this from a datacenter address like Render's
(see .github/workflows/source-check.yml). There, YouTube needs the owner's
sign-in or a provider key, as on Render.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault('DATA_DIR', str(Path(tempfile.gettempdir()) / 'veltrix-source-check'))

import bot  # noqa: E402

# One public sample per media type. Replace a sample when its post is removed.
SAMPLES = {
    'youtube': {
        'video': 'https://www.youtube.com/watch?v=jNQXAC9IVRw',
        'short link': 'https://youtu.be/jNQXAC9IVRw',
        'Shorts': 'https://www.youtube.com/shorts/k5Z7sFwFF7Q',
        'Music': 'https://music.youtube.com/watch?v=jNQXAC9IVRw',
        'community photo': 'https://www.youtube.com/post/Ugkxvw3nKUJFYnzgAx5YBGKZ5wuaHdkelGlO',
        'community video': 'https://www.youtube.com/post/Ugkxaa9mMRFnJPNtrqaSf8v2JaTPaHV55AU4',
    },
    'instagram': {
        'reel': 'https://www.instagram.com/natgeo/reel/DfAWxdIFmVB/',
        'reel 2': 'https://www.instagram.com/instagram/reel/DgLBIFYxY4O/',
        'photo post': 'https://www.instagram.com/natgeo/p/DeuOR-CjKE9/',
        'carousel': 'https://www.instagram.com/natgeo/p/Df147tCiAyB/',
        'carousel 2': 'https://www.instagram.com/natgeo/p/DgUglK5jGli/',
        'mixed carousel': 'https://www.instagram.com/instagram/p/Df-N5-km8V4/',
        'mixed carousel 2': 'https://www.instagram.com/instagram/p/Df75lxnmIrF/',
        'large photo': 'https://www.instagram.com/instagram/p/Df5WFYiJXmA/',
        'highlight': 'https://www.instagram.com/stories/highlights/18032893448824228/',
    },
    'snapchat': {
        'Spotlight': 'https://www.snapchat.com/@nasa/spotlight/W7_EDlXWTBiXAEEniNoMPwAAYeG9xcGd0ZWd3AZ14BVv0AZ14BQkrAAAAAQ',
        'Spotlight 2': 'https://www.snapchat.com/@tu_181/spotlight/W7_EDlXWTBiXAEEniNoMPwAAYZXlxbm9ldnBpAaEMwkblAaEMwj27AAAAAw',
        'profile story or highlight': 'https://www.snapchat.com/@nasa',
        'highlight': 'https://www.snapchat.com/@nasa/highlight/ddf02468-ae16-4fc6-b1bc-bde7e1e22218',
    },
    'pinterest': {
        'video Pin': 'https://www.pinterest.com/pin/664281013778109217/',
        'video Pin 2': 'https://www.pinterest.com/pin/1084663891475263837/',
        'image Pin with title': 'https://www.pinterest.com/pin/recipe-ideas--5911043260453436/',
        'country site': 'https://pt.pinterest.com/pin/352688214591805615/',
        'carousel guide': 'https://www.pinterest.com/pin/pinterest-carousel-pins-what-they-are-how-to-create-them--58969076359537575/',
        'Idea Pin': 'https://www.pinterest.com/pin/how-to-create-pinterest-idea-pins-for-beginners--88594317660688618/',
    },
}
PER_LINK_SECONDS = int(os.getenv('SOURCE_CHECK_SECONDS', '300'))


def describe(path: Path) -> dict:
    row = {'kind': bot.classify(path), 'bytes': path.stat().st_size}
    try:
        raw = subprocess.run(['ffprobe', '-v', 'error', '-show_entries',
                              'stream=codec_type,codec_name,width,height:format=duration',
                              '-of', 'json', str(path)], capture_output=True, text=True, timeout=60).stdout
        data = json.loads(raw or '{}')
    except (OSError, ValueError, subprocess.SubprocessError):
        return row
    streams = data.get('streams', [])
    video = next((s for s in streams if s.get('codec_type') == 'video'), None)
    if video:
        row['video'] = f"{video.get('codec_name')} {video.get('width')}x{video.get('height')}"
    row['audio'] = next((s.get('codec_name') for s in streams if s.get('codec_type') == 'audio'), None)
    try:
        row['seconds'] = round(float(data.get('format', {}).get('duration')), 1)
    except (TypeError, ValueError):
        pass
    return row


class LinkTimeout(Exception):
    pass


def _alarm(*_):
    raise LinkTimeout(f'no result within {PER_LINK_SECONDS} s')


def check(url: str, mode: str = bot.AUTO_MODE) -> dict:
    folder = tempfile.mkdtemp(prefix='source-check-')
    started = time.monotonic()
    row: dict = {'url': url, 'platform': bot.platform_of(url)}
    if hasattr(signal, 'SIGALRM'):
        signal.signal(signal.SIGALRM, _alarm)
        signal.alarm(PER_LINK_SECONDS)
    try:
        bot.JOB_META.clear()
        files = bot.grab(url, mode, folder)
        row['ok'] = bool(files)
        row['items'] = [describe(path) for path in files]
        tracks = sorted((Path(folder) / 'soundtrack').glob('*')) if (Path(folder) / 'soundtrack').is_dir() else []
        if tracks:
            row['soundtrack'] = len(tracks)
        row['title'] = (bot.JOB_META.get('title') or '')[:80]
    except Exception as exc:  # noqa: BLE001 - every failure is a result here
        row['ok'] = False
        row['error'] = f'{type(exc).__name__}: {str(exc)[:240]}'
        row['reply'] = bot.friendly_error(row['platform'] or '', exc)
    finally:
        if hasattr(signal, 'SIGALRM'):
            signal.alarm(0)
        shutil.rmtree(folder, ignore_errors=True)
    row['elapsed'] = round(time.monotonic() - started, 1)
    return row


def table_line(label: str, row: dict) -> str:
    platform = bot.PLATFORMS.get(row.get('platform') or '', {}).get('label', '?')
    if row.get('ok'):
        items = row['items']
        kinds = ', '.join(f"{item.get('kind')} {item.get('video') or ''}".strip() for item in items[:4])
        sound = sum(1 for item in items if item.get('audio'))
        detail = f"{len(items)} item(s): {kinds}{' …' if len(items) > 4 else ''}; audio in {sound}"
        return f'| {platform} | {label} | ✅ | {detail} |'
    return f"| {platform} | {label} | ❌ | {row.get('reply', '')} ({row.get('error', '')[:90]}) |"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('links', nargs='*')
    parser.add_argument('--samples', nargs='?', const='all', help='check the sample links of one or every platform')
    parser.add_argument('--mode', default=bot.AUTO_MODE, help='auto, original or mp3_320')
    args = parser.parse_args()
    checks = []
    if args.samples:
        for platform, samples in SAMPLES.items():
            if args.samples in {'all', platform}:
                checks += list(samples.items())
    checks += [(link, bot.extract_url(link) or link) for link in args.links]
    lines = ['| Platform | Media | Result | Detail |', '| --- | --- | --- | --- |']
    failed = 0
    for label, url in checks:
        row = check(url, args.mode)
        print(json.dumps(row, ensure_ascii=False), flush=True)
        failed += not row['ok']
        lines.append(table_line(label, row))
    report = '\n'.join(lines)
    print(report)
    if os.getenv('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as handle:
            handle.write(f'## Source check ({args.mode})\n\n' + report + '\n')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())

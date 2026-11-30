#!/usr/bin/env python3
"""Check public links through the bot's real download path, without Telegram.

    python source_check.py <link> [<link> ...]   check these links
    python source_check.py --samples [platform]  check every platform with
                                                 sample links from yt-dlp's tests

Each link runs ``bot.grab()`` in a temporary folder and prints one JSON line:
platform, item kinds, resolution, audio codec and duration. Media is deleted
afterwards. ``--samples`` tries up to three sample links per platform and
passes a platform when one of them downloads. GitHub Actions runs this from a
datacenter address like Render's (see .github/workflows/source-check.yml).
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

# Photo posts and sites whose yt-dlp tests do not cover the case.
EXTRA_SAMPLES = {
    'twitter': ['https://x.com/NASA/status/2125641758432284978'],
    'bluesky': ['https://bsky.app/profile/bsky.app/post/3n2opitysuc2j',
                'https://bsky.app/profile/bsky.app/post/3n2m24be4e223'],
}
PER_LINK_SECONDS = int(os.getenv('SOURCE_CHECK_SECONDS', '240'))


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


def sample_links(platform: str, limit: int = 3) -> list[str]:
    """Links from the yt-dlp tests of the platform's allowed extractors."""
    import re
    from yt_dlp.extractor import gen_extractor_classes

    patterns = [re.compile(name, re.I) for name in bot.PLATFORMS[platform].get('extractors', ())]
    links = list(EXTRA_SAMPLES.get(platform, ()))
    for ie in gen_extractor_classes():
        if not any(pattern.fullmatch(ie.IE_NAME.lower()) for pattern in patterns):
            continue
        for test in getattr(ie, '_TESTS', None) or []:
            url = test.get('url')
            if (url and not test.get('only_matching') and not test.get('skip')
                    and bot.platform_of(url) == platform and url not in links):
                links.append(url)
    return links[:limit + len(EXTRA_SAMPLES.get(platform, ()))]


def summary_line(platform: str, rows: list[dict]) -> str:
    good = next((row for row in rows if row.get('ok')), None)
    if good:
        item = good['items'][0]
        detail = ', '.join(filter(None, [item.get('kind'), item.get('video'), item.get('audio') and f"audio {item['audio']}"]))
        return f"| {bot.PLATFORMS[platform]['label']} | ✅ | {len(good['items'])} item(s): {detail} |"
    reason = rows[-1].get('error', 'no sample links') if rows else 'no sample links'
    return f"| {bot.PLATFORMS[platform]['label']} | ❌ | {reason[:120]} |"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('links', nargs='*')
    parser.add_argument('--samples', nargs='?', const='all', help='check sample links of one or every platform')
    parser.add_argument('--mode', default=bot.AUTO_MODE, help='auto, original or mp3_320')
    args = parser.parse_args()
    lines = []
    failed = 0
    if args.samples:
        platforms = list(bot.EXTRA_PLATFORMS) if args.samples == 'all' else [args.samples]
        lines += ['| Platform | Result | Detail |', '| --- | --- | --- |']
        for platform in platforms:
            rows = []
            for url in sample_links(platform):
                row = check(url, args.mode)
                print(json.dumps(row, ensure_ascii=False), flush=True)
                rows.append(row)
                if row['ok']:
                    break
            failed += not any(row.get('ok') for row in rows)
            lines.append(summary_line(platform, rows))
    for url in args.links:
        row = check(bot.extract_url(url) or url, args.mode)
        print(json.dumps(row, ensure_ascii=False), flush=True)
        failed += not row['ok']
        lines.append(f"- {'✅' if row['ok'] else '❌'} {row['platform']}: "
                     + (', '.join(item.get('video') or item['kind'] for item in row.get('items', []))
                        or row.get('reply', '')))
    report = '\n'.join(lines)
    print(report)
    if os.getenv('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as handle:
            handle.write('## Source check\n\n' + report + '\n')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())

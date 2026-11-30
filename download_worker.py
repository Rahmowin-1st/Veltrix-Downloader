"""One isolated download. Parent owns its lifetime, output directory and deadline."""
import json
import os
import sys
import re
from pathlib import Path

import bot


def failure_category(exc: Exception) -> str:
    if isinstance(exc, bot.VidFetchQuotaExceeded):
        return 'ProviderQuotaExceeded'
    if isinstance(exc, bot.MediaTooLong):
        return 'MediaTooLong'
    message = str(exc).lower()
    if 'live stream has not ended' in message:
        return 'LiveStream'
    if "confirm you’re not a bot" in message or "confirm you're not a bot" in message:
        return 'PlatformBotCheck'
    if bot.http_status(message, 429) or any(word in message for word in ('rate limit', 'rate-limited', 'too many requests')):
        return 'RateLimited'
    if any(word in message for word in ('login', 'sign in', 'private', 'cookies')):
        return 'AccessRequired'
    if bot.http_status(message, 403) or any(word in message for word in ('forbidden', 'blocked')):
        return 'SourceBlocked'
    if bot.http_status(message, 404) or any(word in message for word in ('not found', 'expired', 'unavailable')):
        return 'SourceUnavailable'
    if any(word in message for word in ('incomplete', 'truncated')):
        return 'IncompleteSource'
    if any(word in message for word in ('timed out', 'timeout', 'deadline')):
        return 'SourceTimeout'
    return 'ExtractionFailed'


def main():
    root = Path(sys.argv[1]).resolve()
    os.environ["VELTRIX_JOB_ROOT"] = str(root)
    request = json.loads((root / "request.json").read_text())
    try:
        paths = bot.grab(request["url"], request["mode"], str(root), request.get("meta"))
        payload = {"files": [str(p.resolve()) for p in paths],
                   "meta": {key: value for key, value in bot.JOB_META.items()
                            if key in {"title", "uploader", "duration"}}}
    except Exception as exc:
        detail = re.sub(r"https?://\S+", "[url]", str(exc))
        detail = re.sub(r"\d{5,}:[\w-]+", "[token]", detail)
        # Only fixed provider messages are added by the downloader as notes.
        notes = [str(line)[:170] for line in getattr(exc, "__notes__", [])
                 if str(line).startswith(("VidFetch ", "Newisty ", "Public download service ", "Public YouTube player ",
                                         "YouTube JS challenge: "))]
        payload = {"error": bot.friendly_error(bot.platform_of(request["url"]) or "", exc),
                   "category": failure_category(exc),
                   "diagnostic": f"{type(exc).__name__}: {detail[:600]}" + (f" | {'; '.join(notes)}" if notes else "")}
    (root / "result.json").write_text(json.dumps(payload))


if __name__ == "__main__":
    main()

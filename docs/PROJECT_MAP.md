# Project map

Veltrix Downloader turns a public media link into Telegram media or an MP3. It validates the selected post, keeps carousel order and delivers photos as photos and videos as playable videos with sound, using the best compatible streams the source exposes. Long videos (up to four hours) arrive as numbered playable parts, or as files of up to 2 GB when MTProto uploads are configured.

## Where it lives

| Location | What you find there |
| --- | --- |
| [GitHub `main`](https://github.com/Rahmowin-1st/Veltrix-Downloader) | Source code, deployment config, tests and documentation |
| [@VeltrixDownloaderBot](https://t.me/VeltrixDownloaderBot) | The user-facing Telegram bot |
| [Render service](https://dashboard.render.com/web/srv-dah9pd1t0dsc73f6a20g) | Production service `veltrix-downloader`, Free plan, Frankfurt. Authorized operators can view Deploys, Logs and Environment |
| [Render host](https://veltrix-downloader.onrender.com) | Service address. Telegram calls `/telegram` with its secret header |
| `~/Veltrix-Downloader` | Suggested checkout on another computer or in Termux |

Production starts `python render_free.py` with `TERMUX_PRIMARY=0`. The Render service receives Telegram updates, downloads source media and uploads the resulting files. Termux is an optional alternative runtime.

## How a download flows

```mermaid
flowchart LR
    TG[Telegram] --> APP[Render webhook]
    APP --> QUEUE[Job queue]
    QUEUE --> WORKER[Download worker]
    WORKER --> SOURCE[Media platform]
    SOURCE --> WORKER
    WORKER -->|Validated files| APP
    APP -->|Media and MP3 action| TG
```

## Where to edit

| Area | Files | Responsibility |
| --- | --- | --- |
| Telegram bot | [`bot.py`](../bot.py) | Link routing, commands (`/mp3`, `/original`, `/status`), callbacks, download orchestration, progress status and Telegram delivery. Read `dispatch_job`, `run_job`, `send_album` or `grab` for the corresponding stage |
| Isolated extraction | [`download_worker.py`](../download_worker.py), [`source_metadata.py`](../source_metadata.py), [`transfer.py`](../transfer.py), [`gallery-dl.conf`](../gallery-dl.conf) | Worker result and error categories, exact-post parsing and bounded CDN transfers |
| YouTube and providers | [`vidfetch_provider.py`](../vidfetch_provider.py), [`newisty_provider.py`](../newisty_provider.py), [`youtube_public.py`](../youtube_public.py), [`cobalt_provider.py`](../cobalt_provider.py) | Provider integrations and public player fallback. `grab()` in `bot.py` defines the actual fallback order |
| Media processing | [`media_io.py`](../media_io.py), [`media_process.py`](../media_process.py) | ffprobe validation, extension repair, audio muxing, keyframe-planned splitting, CPU-aware playback preparation, thumbnails, MP3 bitrate choice and subprocess limits |
| Repeat deliveries | [`delivery_cache.py`](../delivery_cache.py) | File_ids of delivered posts, sent again instantly for the same post |
| State and upload | [`runtime_jobs.py`](../runtime_jobs.py), [`telegram_network.py`](../telegram_network.py), [`telegram_relay.py`](../telegram_relay.py), [`telegram_mtproto.py`](../telegram_mtproto.py) | SQLite queue and recovery, Telegram timeouts, optional Termux relay and optional 2 GB MTProto uploads (sent by Bot API file_id) |
| Render and secrets | [`render_free.py`](../render_free.py), [`render.yaml`](../render.yaml), [`source_auth.py`](../source_auth.py), [`.env.example`](../.env.example) | Cloud entry point, declared service, owner-authorized source sessions (sign-in state, per-job cookie copies) and config reference |
| Extractor updates | [`refresh_extractors.py`](../refresh_extractors.py), [Refresh extractors](../.github/workflows/refresh-extractors.yml) | Nightly check that raises the yt-dlp and gallery-dl minimum versions after a stable release, tests them and commits to `main` |
| Diagnostics | [`diagnose.py`](../diagnose.py), [`source_diagnostics.py`](../source_diagnostics.py), [`source_check.py`](../source_check.py), [Source check](../.github/workflows/source-check.yml) | Device checks, time-bounded public-source probes on Render, and sample checks of every media type through the real download path from any machine or a GitHub datacenter runner |
| Optional Termux mode | [`termux_setup.sh`](../termux_setup.sh), [`termux_start.sh`](../termux_start.sh), [`termux_supervisor.sh`](../termux_supervisor.sh), [`termux_process.sh`](../termux_process.sh) | Phone install, start and process supervision |
| Verification | [`tests/`](../tests/), [Backend Gates](../.github/workflows/backend-gates.yml) | Unit and regression tests, dependency checks and CI on Python 3.12 and 3.13 |
| Documentation | [`README.md`](../README.md), [`CLAUDE.md`](../CLAUDE.md), [`RENDER.md`](../RENDER.md), [`docs/OPERATIONS.md`](OPERATIONS.md) | Project entry point, continuation notes and runtime guide |

## Runtime files

| Path | Contents |
| --- | --- |
| `data/jobs.sqlite3` | Default local job journal. The `DATA_DIR` setting can change its parent |
| `data/actions.json` and `data/cache/` | Default callback state and short-lived media cache |
| Temporary job directory | Source files, worker metadata and intermediate media for the active request |
| Render Logs or Termux `logs/termux.log` | Logs for the corresponding runtime |

Render Free uses a temporary filesystem. Jobs or cached files can be lost when the instance restarts. The owner manages credentials in Render Environment or a local `.env`. Keep the active Telegram receiver on one runtime per bot token.

## Version and evidence

**v10.9.0** keeps the bot awake while idle during 03-19 UTC (08:00-24:00 Tashkent). On Render Free every sleep cost about 50 s on the next message and threw away the saved copies (instant repeats) and the YouTube player cache: from 2 to 6 December 2026 no repeat request was ever served from a saved copy. December usage before the change: 31 of 750 free instance hours and 771 MB of 5 GB bandwidth in six days. **v10.8.1** answers app-only Snapchat Spotlights (HTTP 404 with "This Snap isn't available on web") with the app-only reply instead of "returned 404"; such Snaps cannot be downloaded from the web.

**v10.8.0** makes Instagram, Snapchat and Pinterest posts faster and more complete. Items of a carousel, story or Idea Pin download four at a time in source order (`SOURCE_ITEM_WORKERS`): a 9-video Snapchat highlight 14.8 s → 7.4 s, an 8-video Idea Pin 38.9 s → 14.5 s. When an Instagram CDN edge stops resolving or answering, the same signed path is fetched from `scontent.cdninstagram.com` and the edge is skipped for ten minutes: an 11-item mixed carousel that failed after 306 s on 4 December 2026 arrived in 17 s. Pinterest lists every video variant with the same size; they are now ranked by their key, so V_EXP7 (640×1138, 2.2 Mbps) is taken instead of V_EXP5 (1.2 Mbps) or V_EXP4 (really 540×960). On Render, v10.7.0 delivered the 162 MB YouTube video as one file in 2 min 8 s (upload 52.6 s, peer `InputPeerUser`).

**v10.7.0** makes long videos arrive as one file and repeat requests instant. On 2 December 2026 a 1:54:41 YouTube video (162 MB, 1078×720) took 3 min 37 s and arrived in four parts: download 58 s, MTProto upload 56 s, then Telegram refused `inputPeerEmpty` with `PEER_ID_INVALID` and the bot sent the file again as four 49 MB parts (92 s). The upload is now stored for the receiving chat, its parts go up eight at a time, and a post delivered once is sent again by file_id. YouTube jobs reuse the challenge solver's parsed player (3.3 s → 1.1 s per solve on a laptop; Render's 0.1 CPU spent about 25 s before each download). Unit tests cover the peer order (an upload is never repeated for another peer), the parallel parts and their fallback, the saved-copy replay, its refusal and the posts that are never saved. Not yet verified on Render: which peer Telegram accepts and the real upload speed; the next long video shows both in the log.

**v10.6.0** keeps the bot to YouTube, Instagram, Snapchat and Pinterest (the other sites added in v10.5.0 were removed at the owner's request) and fixes what a live check of every media type found:

- Public pages were decoded twice when the site compressed them, so YouTube Community posts and Instagram share links failed with "brotli: decoder failed". Snapchat and Pinterest had avoided this only by requesting uncompressed pages.
- Community post images now start from the uploaded original (`=s0`) instead of the 640 px WebP preview.
- Links on Pinterest country sites other than eight (for example `pinterest.es`, `pinterest.ru`, `pinterest.com.mx`) were answered as an unsupported site.
- Digits inside a media ID were read as an HTTP status, so an ID containing 429, 403 or 404 gave a wrong reply.
- An Instagram story or highlight without the bot's Instagram sign-in was reported as a rate limit.

Verified on 30 November 2026 with `source_check.py --samples`, both from a GitHub datacenter runner and from a residential address: Instagram reels 720×1280 with AAC, photos up to 3072×4096, carousels and mixed photo/video carousels of 7–11 items in order. A 26-video Instagram highlight downloaded from the residential address, but the datacenter runner got HTTP 429: on Render, Instagram stories and highlights need the owner's Instagram sign-in (`instagram_cookies.txt`), and without it the reply now says so instead of "rate-limited". Also verified: Snapchat Spotlights 540×960 with AAC, a profile story/highlight and a highlight link (9 videos with AAC); Pinterest video Pins 1080×1920 with AAC, image Pins, a `pt.pinterest.com` Pin and a 8-video Idea Pin; YouTube Community photo and video posts. YouTube videos, Shorts (1080×1920) and Music links downloaded with AAC from the residential address; the datacenter runner meets YouTube's bot check without the owner's sign-in, which only Render has. The MP3 route returned audio for all four platforms. Telegram delivery on Render and YouTube with the owner's sign-in (v10.4.0) still need a real message to the bot.

**v10.4.0** fixes YouTube on Render Free after the owner sign-in was added. On 28 November 2026 the owner's Shorts link failed in production with "couldn't download this media right now". In a cloud container, the same link and the same cookies downloaded at 1080×1920 60 fps with AAC audio. Deno peaked at 275–295 MB, the worker at about 100 MB and the bot at about 90 MB, which together exceed 512 MB. When Deno fails, yt-dlp reports only "Requested format is not available", which matches the production reply. With the launcher's V8 flag Deno peaked at 211–231 MB, with the same result. 329 tests pass on Python 3.12 and 3.13. Confirmation on Render is pending.

**v10.3.0** extends the owner sign-in route to Instagram and Pinterest: the startup log reports each platform's sign-in state, signed-in jobs on one platform start at least `ACCOUNT_SPACING_SECONDS` apart across workers, and access errors say whether the bot has that platform's sign-in. 322 tests pass on Python 3.12 and 3.13. Not verified live: no owner accounts are available in the test container.

**v10.2.0** turns a video or audio file sent to the bot into MP3 and points app-only Snapchat Spotlights to that route. Verified on 24 November 2026 in a cloud container: six current public Spotlights (540×960, AAC audio, about 2 s each) and a public story (two videos and a 1242×2208 photo) downloaded; the Spotlight `…AAAAAw` from @akbarshoh.2004 still shows "This Snap isn't available on web"; the new file-to-MP3 handler has unit tests with real ffmpeg output.

**v10.1.0** makes YouTube's owner sign-in route dependable on Render and keeps the extractors current. It was verified on 24 November 2026 in a cloud container:

| Check | Verified result |
| --- | --- |
| Automated suite | 306 tests passed on Python 3.12 and 3.13 with yt-dlp 2026.11.23 and gallery-dl 1.32.21 |
| Cookie isolation | Each yt-dlp and gallery-dl run gets a private 0600 copy; refreshed cookies replace the shared copy atomically (new inode) and never when a cookie was lost; Render Secret Files stay untouched |
| Sign-in state | Startup logs `youtube=missing`, `signed-out` or `signed-in` from cookie names only; bot-check messages follow that state and never ask users for cookies |
| Extractor refresh | `refresh_extractors.py` against live PyPI raised `yt-dlp` 2026.10.26 → 2026.11.23 (YouTube STS workaround, `web` removed from default clients) and `gallery-dl` 1.32.20 → 1.32.21 |
| YouTube with cookies | Not verified live: no owner cookies here, and this container's IP is itself blocked by Google ("unusual traffic") |

**v10.0.0** changes the default delivery to native photos and playable videos, adds long-video support, live progress, `/mp3`, adaptive MP3 bitrates and optional 2 GB uploads. It was verified on 23 November 2026 in a cloud container, not yet on Render:

| Check | Verified result |
| --- | --- |
| Automated suite | 283 tests passed on Python 3.13 locally; CI runs 3.12 and 3.13 |
| Instagram (live worker + real delivery preparation) | `/reel/` and `/p/` videos sent as 720×1280 fast-start H.264/AAC MP4 with width, height, duration and thumbnail; post music muxed into a silent reel |
| Snapchat (live) | Spotlight 540×960 with audio; a public story became one album of 3 videos (480×852, audio) and 1 photo (1242×2208); files now carry `.mp4`/`.jpg` instead of `.IRZXSOY` |
| Pinterest (live) | Image Pin sent as a 1000×1500 photo with its title |
| MP3 (live) | Instagram reel and Snapchat Spotlight audio delivered as MP3 with title and creator |
| Long video (synthetic, 49 MB limit) | 12 min / 210 MB → 5 playable parts of ~46 MB; 3 h / 388 MB → 9 parts totalling 10,800 s; its MP3 → 192 kbps in 6 parts |
| YouTube from a datacenter IP | yt-dlp hits YouTube's bot check; the user now gets that exact reason with no futile retry. On Render the VidFetch route serves YouTube (verified on v9.17.1) |

The previous production release is **v9.17.2**, commit [`15812ab`](https://github.com/Rahmowin-1st/Veltrix-Downloader/commit/15812ab595ed7b8b6205c0bc5016a5e1e617716c), Render deployment `dep-dc1qoi97kd5s73e9f380`. On that release the `/reel/` carousel returned all four 1440×1920 images, Pinterest videos kept audio at 576×1024 and 720×1280, a public Snapchat Spotlight downloaded at 480×880 with audio, and a `youtu.be` sample returned 1920×804 with audio via VidFetch.

Platform rows describe live source-worker probes with Telegram replaced by a recorder. Use an authorized test chat to verify the actual Telegram upload, album order, part playback and the MP3 callback after deployment.

See the [operations guide](OPERATIONS.md) for commands, limits and diagnosis. The [release audit](RELEASE_AUDIT.md) records older releases.

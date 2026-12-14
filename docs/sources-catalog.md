# Download sources catalog

A source-planning catalog organized **by what the user must provide** — not by engine. An entry is not proof that a given engine is installed, enabled, or currently able to download that source. Check the running Core engine inventory and perform a real authorized file-delivery test before marking support as verified. The engine that handles a source is named in its entry, but the categories below are about the user's side of the bargain: nothing, an optional account, cookies, an account, a premium account, or a connected identity.

## How to read this catalog

- **One entry per source.** If a source works for free and an account merely unlocks more, it appears once, in the "account adds more" category, with the additions in parentheses after its name — never as two entries in two categories.
- **Cookies** live in the cookie vault (user settings → Advanced), once per site, and are reused by every engine. "Cookies required" means the source will not download without them.
- **"To verify at integration"** marks entries whose engine support or exact requirements are not certain yet. A merged candidate is not a generally released engine: pyLoad and cobalt have isolated candidate builds, Telegram has a guarded candidate, and musicdl is not bundled pending distribution permission and URL-only acceptance. Check the actual running engine inventory. Nothing in this catalog claims a source works until its engine integration has verified it.
- **Background services:** sources served by pyLoad or cobalt additionally need that service enabled by an administrator (opt-in, "Enable with caution" in Advanced settings).
- Adult-only sources are not catalogued.

---

## 1. Free — nothing to provide

- [Dailymotion](https://www.dailymotion.com/) — yt-dlp. Public videos.
- [Twitch](https://www.twitch.tv/) — yt-dlp (VODs), Streamlink (live). Past broadcasts and live streams.
- [Kick](https://kick.com/) — Streamlink. Live streams (plugin support to verify at integration).
- [SoundCloud](https://soundcloud.com/) — yt-dlp. Public tracks (Go+ catalogue excluded).
- [Bandcamp](https://bandcamp.com/) — yt-dlp. Freely streamable tracks and albums.
- [Internet Archive](https://archive.org/) — yt-dlp / direct download. Video, audio, books and files from the archive's collections.
- [Reddit](https://www.reddit.com/) — yt-dlp / gallery-dl. Public posts with video or image galleries.
- [Imgur](https://imgur.com/) — gallery-dl. Public images and albums.
- [DeviantArt](https://www.deviantart.com/) — gallery-dl. Public works and galleries.
- [Flickr](https://www.flickr.com/) — gallery-dl. Public photos.
- [Danbooru](https://danbooru.donmai.us/) — gallery-dl. Image-board posts and pools.
- [Gelbooru](https://gelbooru.com/) — gallery-dl. Image-board posts.
- [Wikimedia Commons](https://commons.wikimedia.org/) — gallery-dl. Freely licensed media files. *(Currently failing on the QA rig — tracked in #136; to verify at integration.)*
- [SVT Play](https://www.svtplay.se/) — svtplay-dl. Swedish public-service programmes (region rules of the service apply).
- [UR Play](https://urplay.se/) — svtplay-dl. Swedish educational programmes (to verify at integration).
- [TV4 Play](https://www.tv4play.se/) — svtplay-dl. Free tier programmes (to verify at integration).
- [DR TV](https://www.dr.dk/drtv) — svtplay-dl. Danish public-service programmes (to verify at integration).
- [NRK TV](https://tv.nrk.no/) — svtplay-dl. Norwegian public-service programmes (to verify at integration).
- [Yle Areena](https://areena.yle.fi/) — svtplay-dl. Finnish public-service programmes (to verify at integration).
- [Youku](https://www.youku.com/) — you-get. Public videos (to verify at integration).
- [AcFun](https://www.acfun.cn/) — you-get. Public videos (to verify at integration).
- [Swedish Parliament (Riksdagen)](https://www.riksdagen.se/sv/webb-tv/) — svtplay-dl. One short public parliamentary clip passed the actual Core → disposable Nextcloud WebDAV, restart and re-delivery test ([run 49162606968](https://github.com/Neup123/Media-Downloader-server/actions/runs/49162606968)). Source reuse terms: [Swedish Parliament](https://www.riksdagen.se/en/about-the-website/share-information/). This does not certify every SVT Play provider or production deployment.
- **get-sauce** — the pinned v1.10.0 [extractor map](https://github.com/gan-of-culture/get-sauce/blob/v1.10.0/extractors/extractors.go) has no dedicated MangaDex handler. Its [universal extractor](https://github.com/gan-of-culture/get-sauce/blob/v1.10.0/extractors/universal/universal.go) successfully delivered a public-domain Wikimedia JPEG through Core and disposable Nextcloud, with restart, signature check and repeated WebDAV SHA-256 readback ([run 49164231816](https://github.com/Neup123/Media-Downloader-server/actions/runs/49164231816)). Do not describe MangaDex chapter downloads or dedicated site extractors as verified. Automatic P2 upgrades remain disabled.
- **Direct file links (any host)** — aria2 / generic. Any plain file URL: documents (PDF), archives (ZIP), disc images (ISO), direct media files.
- **Torrent and magnet links** — aria2. `.torrent` files and magnet links; seeding is disabled in the server configuration, so the instance never uploads.
- **Raw stream manifests (any host)** — N_m3u8DL-RE. A direct `.m3u8` (HLS) or `.mpd` (DASH) URL, downloaded and merged into one file.
- **Live streams (200+ services)** — Streamlink. Any live service covered by a Streamlink plugin, beyond the named entries above; per-service support to verify at integration.

## 2. Free — an account adds more

The account's cookies are provided once through the cookie vault; the additions are in parentheses.

- [YouTube](https://www.youtube.com/) (account adds: age-restricted and members-only videos, and reliable downloads past bot walls on server IPs) — yt-dlp; the optional guarded cobalt fallback can translate compatible owner-scoped YouTube cookie exports ([candidate limits](cobalt-tunnel.md)), but external provider acceptance remains open.
- [Facebook](https://www.facebook.com/) (account adds: friends-only and otherwise non-public videos) — yt-dlp, cobalt fallback. Public videos are free.
- [X (Twitter)](https://x.com/) (account adds: sensitive / age-gated media; some content now requires a login — to verify at integration) — yt-dlp, cobalt fallback.
- [TikTok](https://www.tiktok.com/) (account adds: age- or region-restricted posts; downloads are watermark-free either way) — yt-dlp, cobalt fallback.
- [Instagram](https://www.instagram.com/) (an authorized account may be needed for provider access) — yt-dlp; optional guarded cobalt candidate for one post, including an ordered carousel of photo/video items through local tunnels. All items must be delivered or the job fails. Compatible encrypted, owner-scoped or provisioned Instagram cookie exports can be translated only inside an exclusive isolated process; no thumbnails or optional audio. Synthetic native-runtime acceptance passed; real provider access and production availability remain unverified. See [candidate limits](cobalt-tunnel.md).
- [Vimeo](https://vimeo.com/) (account adds: private videos shared with the account) — yt-dlp. Public videos are free.
- [Nico Nico Douga](https://www.nicovideo.jp/) (account adds: members-only videos and higher quality) — yt-dlp / you-get.
- [Pixiv](https://www.pixiv.net/) (account adds: restricted works and full-size original files) — gallery-dl.
- [Crunchyroll](https://www.crunchyroll.com/) (premium account adds: the premium catalogue) — yt-dlp. The free, ad-supported catalogue is free.
- [Patreon](https://www.patreon.com/) (account with an active patronage adds: patron-only posts) — yt-dlp. Public posts are free.
- [Bilibili](https://www.bilibili.com/) (account adds: member quality 1080p and above; a VIP account adds 4K) — BBDown. Public videos are free at anonymous quality.
- [iQIYI](https://www.iqiyi.com/) (VIP account adds: VIP catalogue and quality) — you-get. Free catalogue is free (to verify at integration).
- [Tencent Video](https://v.qq.com/) (VIP account adds: VIP catalogue and quality) — you-get. Free catalogue is free (to verify at integration).
- [NetEase Cloud Music](https://music.163.com/) (account/VIP adds: licensed and higher-quality tracks) — musicdl (planned; distribution permission and provider acceptance unresolved).
- [QQ Music](https://y.qq.com/) (VIP account adds: VIP-locked songs and quality) — musicdl (planned; distribution permission and provider acceptance unresolved).
- [Kugou Music](https://www.kugou.com/) (account/VIP adds: locked tracks) — musicdl (planned; distribution permission and provider acceptance unresolved).
- [Kuwo Music](https://www.kuwo.cn/) (account/VIP adds: locked tracks and lossless quality) — musicdl (planned; distribution permission and provider acceptance unresolved).

### File hosters (via pyLoad — background service, admin opt-in)

The isolated candidate CI reports which representative downloader plugins are actually packaged and their upstream-declared maturity from the pinned installed wheel, without importing plugin code or contacting providers. A packaged plugin is not proof of working access or a successful download. Missing plugins remain unverified. Planned hoster behavior: free transfers may have waiting times and speed caps; an optional premium account applies to its specific hoster. The isolated pyLoad candidate has verified synthetic package transport and disposable Nextcloud readback, not a live hoster or premium account. Public job admission and production settings remain unavailable ([candidate acceptance](pyload-candidate.md)).

Pinned wheel `pyload-ng 0.5.0b3.dev102`, [isolated inventory run](https://github.com/Neup123/Media-Downloader-server/actions/runs/49279471745) (2026-12-14): all five packaged representatives declare upstream maturity `testing`; none has a verified live download in this project.

- [Rapidgator](https://rapidgator.net/) — packaged plugin `RapidgatorNet 0.60`.
- [Nitroflare](https://nitroflare.com/) — packaged plugin `NitroflareCom 0.42`.
- [1fichier](https://1fichier.com/) — packaged plugin `OneFichierCom 1.23`.
- [Turbobit](https://turbobit.net/) — packaged plugin `TurbobitNet 0.58`.
- [Mega](https://en.wikipedia.org/wiki/Mega_(service)) — packaged plugin `MegaCoNz 0.61`.
- Uploaded (legacy) — `UploadedTo` is absent from this wheel; do not advertise support.

## 3. Cookies required

Nothing downloads from these sources until the site's cookies are in the vault (or provisioned by an admin).

- [LinkedIn](https://www.linkedin.com/) — yt-dlp. Account cookies are required for most video downloads.

## 4. Account required

- [Pixiv FANBOX](https://www.fanbox.cc/) — gallery-dl. Supporter-only posts need an account that supports the creator.
- [Fantia](https://fantia.jp/) — gallery-dl. Paid-plan posts need an account with that plan (to verify at integration).

## 5. Premium account required

- [Nebula](https://nebula.tv/) — yt-dlp. Subscription-only streaming; a Nebula account is required for everything (to verify at integration).
- [SoundCloud Go+](https://soundcloud.com/) — yt-dlp. Go+ catalogue tracks require a Go+ subscription (to verify at integration); all other SoundCloud content is in category 1.

## 6. Connected identity required (Telegram)

- [Telegram](https://telegram.org/) — Telegram engine. Downloading anything from Telegram — public channels included — runs through a connected Telegram account: it requires the account's api_id + api_hash (a free developer registration) and a one-time login, after which the stored session does the downloading. Public channels: everything the account can view. Private chats and groups: only ones the connected account is a member of. The connection is either the user's own or one provisioned for the whole instance by an admin — in which case all downloads run under the admin's Telegram identity, with the rate-limit and ban risk on his account.

---

## 7. DRM-protected catalogs — no supported playback-stream download path

These services generally deliver their main catalog through DRM-protected streams (such as Widevine, PlayReady or FairPlay). The engines in this project do not bypass DRM, and an account or subscription does not remove it. This classification applies to DRM-protected playback streams, not necessarily to every public trailer, thumbnail or unprotected file on a service. Confirm current engine and source behavior before returning an unsupported verdict.

- [Netflix](https://www.netflix.com/) — DRM-encrypted streaming.
- [Disney+](https://www.disneyplus.com/) — DRM-encrypted streaming.
- [Hulu](https://www.hulu.com/) — DRM-encrypted streaming.
- [Max](https://www.max.com/) — DRM-encrypted streaming.
- [Prime Video](https://www.primevideo.com/) — DRM-encrypted streaming.
- [Apple TV+](https://tv.apple.com/) — DRM-encrypted streaming (FairPlay).
- [Paramount+](https://www.paramountplus.com/) — DRM-encrypted streaming.
- [Peacock](https://www.peacocktv.com/) — DRM-encrypted streaming.
- [DAZN](https://www.dazn.com/) — DRM-encrypted streaming (sports).
- [Spotify](https://open.spotify.com/) — the audio itself is DRM-encrypted. Tools that claim to "download from Spotify" actually match the tracks on YouTube — and YouTube is downloadable directly (category 1).
- [Apple Music](https://music.apple.com/) — DRM-encrypted audio (FairPlay).

## Raw stream manifests (candidate #161)

N_m3u8DL-RE accepts direct public HTTP(S) URLs whose URL path ends in
`.m3u8` or `.mpd`. The pinned CLI is not a webpage extractor. It is
installed in the candidate image but disabled by default until the acceptance
and native UI/provider integration are complete. No credentials or decryption
keys are passed to this adapter. See [raw manifest integration](raw-manifest-integration.md).

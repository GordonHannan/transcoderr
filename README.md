# transcoderr

A small self-hosted web UI that scans your Plex movie and TV libraries and, on demand, appends **stereo** and/or **2.1** audio downmixes to media files that only have surround audio — so playback on phones, laptops, TVs without a 5.1 setup, or dialogue-heavy shows all sound right without touching the original 5.1/7.1 track.

Optionally re-encodes video to **H.265 (HEVC) via Intel VAAPI**, so you can shrink oversized 4K files using an Intel iGPU or Arc GPU.

Runs as a single Docker container next to your existing Plex / *arr stack.

---

## Features

- **Plex library browser** — lists all movie/TV libraries with per-item audio track summary (codec · channels · language).
- **On-demand jobs** — pick items via checkboxes, choose options, queue.
- **Per-job options**
  - Add stereo track (ATSC-style 5.1 → 2.0 downmix, LFE dropped, center folded at 0.707).
  - Add 2.1 track (same downmix but LFE preserved).
  - Re-encode video to H.265 using `hevc_vaapi` on a chosen `/dev/dri/renderDN` device. QP slider (18–30).
- **Non-destructive** — original file is renamed to `<name>.bak.<epoch>` and the new file is written atomically. Backups are swept after `BACKUP_TTL_DAYS` (default 3 days).
- **Live progress** — jobs page updates via Server-Sent Events, with cancel button.
- **Fast re-scans** — ffprobe results are cached in SQLite by `(path, mtime, size)`, so subsequent library views are instant.

## Screenshots

Screenshots welcome via PR.

## Requirements

- Docker with `/dev/dri` device passthrough for VAAPI (Intel iGPU or Arc GPU recommended). AMD/other VAAPI-capable GPUs may work but are untested.
- A running Plex Media Server reachable from the container, with a valid `X-Plex-Token`.
- Media files bind-mounted into the container at **the same paths that the Plex API returns for them**. Easiest way: mirror your Plex container's volume mounts verbatim.

## Quick start

1. Copy `docker-compose.example.yml` to `docker-compose.yml` and edit:
   - `PLEX_URL` — e.g. `http://host.docker.internal:32400`
   - `PLEX_TOKEN` — from your Plex account (see [How to find your Plex token](https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/))
   - `VAAPI_DEVICE` — check `ls /dev/dri/by-path` on the host to identify the right renderDN
   - `group_add` render GID — check with `getent group render` on the host
   - Media bind mounts — mirror your Plex container's volume mounts
2. Build and start:
   ```
   docker compose up -d --build
   ```
3. Browse to `http://<host>:8390/`.
4. Click a library, hit **Scan / audit all** once (may take a while on large libraries), then filter to **Missing stereo track** and queue what you want transcoded.

## Environment variables

| Variable | Default | Description |
|---|---|---|
| `PLEX_URL` | `http://host.docker.internal:32400` | Plex server URL reachable from container |
| `PLEX_TOKEN` | *(required)* | X-Plex-Token |
| `VAAPI_DEVICE` | `/dev/dri/renderD129` | DRI render node used for HEVC VAAPI encoding |
| `BACKUP_TTL_DAYS` | `3` | Days before `*.bak.*` files are cleaned up |
| `MEDIA_ROOTS` | `/plex` | Colon-separated roots swept for old backups |
| `TZ` | *(unset)* | Timezone (e.g. `America/New_York`) |

## Notes on VAAPI encoding

- Intel Arc A310/A380/A750 (DG2) only exposes `EncSliceLP` for HEVC. `transcoderr` sets `-low_power 1` unconditionally when re-encoding — this is required on Arc and harmless on iGPUs that support LP mode.
- Requires `intel-media-va-driver-non-free` (bundled in the container image).
- Verify inside the container with:
  ```
  docker exec transcoderr vainfo --device /dev/dri/renderD129
  ```

## Downmix formulas

**Stereo (5.1 → 2.0):**
```
FL' = FL + 0.707*FC + 0.707*BL + 0.5*SL
FR' = FR + 0.707*FC + 0.707*BR + 0.5*SR
LFE dropped
```

**2.1 (5.1 → 2.1):**
```
FL' = FL + 0.707*FC + 0.707*BL + 0.5*SL
FR' = FR + 0.707*FC + 0.707*BR + 0.5*SR
LFE' = LFE
```

The source audio track chosen for the downmix is the highest-channel English stream (falls back to highest-channel overall). Downmix targets are AAC (192 kbps stereo, 224 kbps 2.1). 2.1 is silently skipped if the source stream has no LFE channel.

## How it decides what's "missing" a stereo track

Only files that have been ffprobe'd populate the "audit" column. A file is treated as missing stereo if none of its audio streams has exactly 2 channels. The **Scan / audit all** button on a library page walks every file and populates the cache; it's safe to re-run.

## Security / access

There's no built-in authentication. Put it behind Cloudflare Access, Authelia, Tailscale, or your reverse proxy of choice — do not expose the port directly.

## Architecture

- **Backend**: FastAPI + `python-plexapi` + subprocess `ffmpeg`/`ffprobe`.
- **Frontend**: Server-rendered Jinja + HTMX + a bit of vanilla JS for the jobs SSE stream.
- **State**: SQLite (WAL) at `/data/transcoderr.db`.
- **Worker**: single background thread, one job at a time. Progress parsed from `ffmpeg -progress pipe:2`.

## License

MIT

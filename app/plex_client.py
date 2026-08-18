import os
from functools import lru_cache

from plexapi.server import PlexServer

PLEX_URL = os.environ.get("PLEX_URL", "http://host.docker.internal:32400")
PLEX_TOKEN = os.environ.get("PLEX_TOKEN", "")


@lru_cache(maxsize=1)
def server() -> PlexServer:
    if not PLEX_TOKEN:
        raise RuntimeError("PLEX_TOKEN not configured")
    return PlexServer(PLEX_URL, PLEX_TOKEN, timeout=30)


def libraries() -> list[dict]:
    """Return video libraries with item counts."""
    out = []
    for sec in server().library.sections():
        if sec.type not in ("movie", "show"):
            continue
        out.append({
            "key": sec.key,
            "title": sec.title,
            "type": sec.type,
            "count": sec.totalSize,
        })
    return out


def _movie_row(m) -> list[dict]:
    rows = []
    for media in m.media:
        for part in media.parts:
            rows.append({
                "plex_rating_key": m.ratingKey,
                "kind": "movie",
                "title": m.title,
                "year": getattr(m, "year", None),
                "path": part.file,
                "size": part.size,
                "duration_ms": media.duration,
                "container": media.container,
                "video_codec": media.videoCodec,
                "video_height": media.videoResolution,
                "plex_web_url": None,
            })
    return rows


def _episode_row(ep) -> list[dict]:
    rows = []
    for media in ep.media:
        for part in media.parts:
            rows.append({
                "plex_rating_key": ep.ratingKey,
                "kind": "episode",
                "title": f"{ep.grandparentTitle} S{ep.seasonNumber:02d}E{ep.index:02d} - {ep.title}",
                "year": getattr(ep, "year", None),
                "path": part.file,
                "size": part.size,
                "duration_ms": media.duration,
                "container": media.container,
                "video_codec": media.videoCodec,
                "video_height": media.videoResolution,
                "plex_web_url": None,
            })
    return rows


def library_items(key: int, limit: int | None = None) -> list[dict]:
    sec = server().library.sectionByID(int(key))
    out = []
    if sec.type == "movie":
        it = sec.all() if limit is None else sec.search(maxresults=limit)
        for m in it:
            out.extend(_movie_row(m))
    elif sec.type == "show":
        # Iterating all episodes is heavy on large libraries; batch via search
        for show in sec.all():
            for ep in show.episodes():
                out.extend(_episode_row(ep))
                if limit and len(out) >= limit:
                    return out
    return out

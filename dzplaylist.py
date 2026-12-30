#!/usr/bin/env python3
"""Build a Deezer playlist from the two most popular tracks of each listed album.

Input is a text file of "N. Artist - Album" lines (see top2025.txt). For every
album the script finds the matching Deezer album, keeps its two highest-ranked
(most popular) tracks, and — unless running as a dry run — creates a Deezer
playlist containing them.

Authentication reuses the ARL cookie stored in streamrip's config.toml.
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

import deezer
import requests

import matching

DEFAULT_STREAMRIP_CONFIG = Path.home() / ".config" / "streamrip" / "config.toml"

# Below this composite artist+title score we treat a search hit as "no confident match".
MATCH_THRESHOLD = 0.55

# Deezer may have the same album several times: how many of them are compared.
MAX_COPIES = 3


# ── input parsing ─────────────────────────────────────────────────────────────

@dataclass
class Entry:
    """One line of the input file."""

    lineno: int
    raw: str
    artist: str
    album: str


# Optional leading rank ("12. " or "12) ").
_RANK_PREFIX_RE = re.compile(r"^\s*\d+\s*[.)]\s*")
# Trailing "(YYYY)" and/or "(score)" annotations, e.g. " (2022) (52.51)".
_ANNOTATION_SUFFIX_RE = re.compile(r"(?:\s*\((?:\d{4}|\d+(?:\.\d+)?)\))+\s*$")


def parse_input(path: Path) -> list[Entry]:
    """Parse "Artist - Album" lines into Entry objects, tolerant of two formats.

    Handles both the numbered "N. Artist - Album" list and the annotated
    "Artist - Album (YYYY) (score)" list. A leading rank and any trailing
    "(year)"/"(score)" parentheticals are stripped before the artist/album split
    on the first " - ". Blank lines are skipped.
    """
    entries: list[Entry] = []
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        body = _RANK_PREFIX_RE.sub("", line)
        if " - " not in body:
            print(f"  ! line {lineno}: no ' - ' separator, skipping: {raw!r}", file=sys.stderr)
            continue
        artist, album = body.split(" - ", 1)
        album = _ANNOTATION_SUFFIX_RE.sub("", album).strip()
        entries.append(Entry(lineno, raw, artist.strip(), album))
    return entries


# ── matching ──────────────────────────────────────────────────────────────────

def _dedup(items: list[str]) -> list[str]:
    """Order-preserving dedup, dropping blanks."""
    out: list[str] = []
    for it in items:
        if it.strip() and it not in out:
            out.append(it)
    return out


def _clean_album_title(album: str) -> str:
    """A simplified album title for searching: drop parentheticals and alt titles.

    List authors annotate titles with translations and alternates the catalog
    doesn't carry — "Un Verano Sin Ti (A Summer Without You)" or
    "All Born Screaming / Todos Nacen Gritando". Stripping the parenthetical and
    everything after a " / " recovers the searchable catalog title.
    """
    cleaned = re.sub(r"\(.*?\)|\[.*?\]", "", album)
    cleaned = re.split(r"\s+/\s+", cleaned, maxsplit=1)[0]
    return cleaned.strip().strip('"').strip()


def _album_title_variants(album: str) -> list[str]:
    """Album-title spellings to score against, to survive matching.normalize().

    It drops parenthetical text, so a title whose only words live in parentheses
    (e.g. "★ (Blackstar)") would normalize to nothing. We also offer an "unwrapped"
    variant (parentheses removed, contents kept) and the cleaned title so such entries
    still contribute a usable title score.
    """
    unwrapped = album.replace("(", " ").replace(")", " ")
    return _dedup([album, unwrapped, _clean_album_title(album)])


def _raw_similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, a.lower().strip(), b.lower().strip()).ratio()


# Gate: the album-title-only fallback queries can surface an unrelated artist's album
# with the same title, e.g. "Diamond Jubilee", by Cindy Lee but also by Bent Denim.
_MIN_ARTIST_SIM = 0.55
_MIN_TITLE_SIM = 0.6
_EXACT_NAME_SIM = 0.85
_GATED_SCORE = 0.45  # kept below MATCH_THRESHOLD so a gated hit reads as "no match"

_JOINED_RE = re.compile(r"\s*[,&+]\s*|\s+(?:and|with|x)\s+", re.IGNORECASE)


def _is_credited(entry: Entry, result_title: str, result_artist: str) -> bool:
    """Whether the catalog credits the listed artist in another way than the list.

    - to one of several artists: "Tom Misch & Yussef Dayes" -> "Tom Misch"
    - in the title: "Silk Sonic" -> "Bruno Mars - An Evening With Silk Sonic"
    - to the group of a self-titled album, when the list names its members:
      "Alamnou Akrouni & Fatou Seidi Ghali - Les Filles De Illighadad"
    """
    artist, found = matching.normalize(entry.artist), matching.normalize(result_artist)
    if not artist or not found:
        return False
    return (
        found in {matching.normalize(a) for a in _JOINED_RE.split(entry.artist)}
        or f" {artist} " in f" {matching.normalize(result_title)} "
        or matching.string_similarity(entry.album, result_artist) >= _EXACT_NAME_SIM
    )


def score_candidate(entry: Entry, album: dict) -> float:
    """Composite [0,1] score for an album search hit.

    Falls back to raw (un-normalized) string similarity when either title
    normalizes to nothing — the case of all-punctuation titles like "BEAK> - >>>>"
    where normalize() would otherwise zero out a correct match. A hard gate rejects
    title-only coincidences with an unrelated artist, and artist-only ones.
    """
    result_title = album.get("title", "")
    result_artist = album.get("artist", {}).get("name", "")
    variants = _album_title_variants(entry.album)
    score = max(
        matching.score_similarity(
            query_title=title,
            query_artists=[entry.artist],
            result_title=result_title,
            result_artist=result_artist,
        )
        for title in variants
    )

    title_sim = max(matching.string_similarity(v, result_title) for v in variants)
    artist_sim = matching.string_similarity(entry.artist, result_artist)

    if not matching.normalize(entry.album) or not matching.normalize(result_title):
        raw = 0.6 * _raw_similarity(entry.album, result_title) + \
              0.4 * _raw_similarity(entry.artist, result_artist)
        score = max(score, raw)
        title_sim = max(title_sim, _raw_similarity(entry.album, result_title))
        artist_sim = max(artist_sim, _raw_similarity(entry.artist, result_artist))

    right_artist = artist_sim >= _MIN_ARTIST_SIM or _is_credited(
        entry, result_title, result_artist
    )
    if not right_artist or title_sim < _MIN_TITLE_SIM:
        return min(score, _GATED_SCORE)
    return score


# ── result container ──────────────────────────────────────────────────────────

@dataclass
class Resolved:
    entry: Entry
    album: dict | None = None          # chosen Deezer album (search hit)
    score: float = 0.0
    tracks: list[dict] = field(default_factory=list)  # top-2 track dicts
    note: str = ""                     # failure/explanation note

    @property
    def ok(self) -> bool:
        return self.album is not None and len(self.tracks) > 0


# ── Deezer resolution ─────────────────────────────────────────────────────────

def edition_preference(entry: Entry, album: dict) -> tuple[bool, bool, bool]:
    """Sorts equally good matches: the album rather than its single, the original
    rather than the deluxe edition, the explicit rather than the censored version.
    """
    def words(title: str) -> list[str]:
        return re.findall(r"\w+", title.lower())

    asked = [words(v) for v in _album_title_variants(entry.album)]
    return (
        album.get("record_type") != "single",
        words(album["title"]) in asked,
        bool(album.get("explicit_lyrics")),
    )


def find_album(dz: deezer.Deezer, entry: Entry) -> tuple[dict | None, float]:
    """Search Deezer for the entry's album; return (best_album, score).

    Tries a structured `artist:"" album:""` query first, then looser ones, and keeps
    the highest-scoring candidate. Deezer may have the same album several times: the
    preferred edition is kept, then the one that people listen to.
    """
    # Punctuation in titles ("Hardwired...To Self-Destruct" vs Deezer's
    # "Hardwired…To Self-Destruct") defeats exact search, so we also try queries
    # with punctuation flattened to spaces, and album-title-only as a last resort
    # (useful when the credited artist differs from the listed one).
    def flat(s: str) -> str:
        return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", s, flags=re.UNICODE)).strip()

    clean = _clean_album_title(entry.album)
    queries = _dedup([
        f'artist:"{entry.artist}" album:"{entry.album}"',
        f"{entry.artist} {entry.album}",
        f"{flat(entry.artist)} {flat(entry.album)}",
        f"{entry.artist} {clean}",   # drops translations/alt titles the catalog lacks
        flat(entry.album),
        flat(clean),
    ])
    best: list[dict] = []  # equally good
    best_key: tuple = (0.0,)
    seen: set[int] = set()
    for n, q in enumerate(queries):
        try:
            resp = dz.api.search_album(q, limit=10)
        except Exception as e:  # noqa: BLE001 - surface as a miss, keep going
            print(f"    search error for {q!r}: {e}", file=sys.stderr)
            continue
        for album in resp.get("data", []):
            if album["id"] in seen:
                continue
            seen.add(album["id"])
            key = (score_candidate(entry, album), *edition_preference(entry, album))
            if key > best_key:
                best, best_key = [album], key
            elif key == best_key:
                best.append(album)
        # A near-perfect hit won't be improved by the looser fallback queries;
        # stop early to save API round-trips. The first query may only know a censored
        # version, so another one is needed when the album is not explicit.
        if best_key[0] >= 0.90 and best_key[1:3] == (True, True) and (best_key[3] or n):
            break
    if len(best) > 1:
        best = [max(best[:MAX_COPIES], key=lambda a: popularity(dz, a["id"]))]
    return (best[0] if best else None), best_key[0]


def popularity(dz: deezer.Deezer, album_id: int) -> int:
    """How much people listen to the best tracks of an album."""
    try:
        return sum(t.get("rank", 0) for t in top_tracks(dz, album_id, 5))
    except Exception:  # noqa: BLE001 - another copy may do
        return 0


def top_tracks(dz: deezer.Deezer, album_id: int, count: int) -> list[dict]:
    """Return the `count` highest-ranked tracks of an album (most popular first)."""
    tracks = dz.api.get_album_tracks(album_id).get("data", [])
    tracks.sort(key=lambda t: t.get("rank", 0), reverse=True)
    return tracks[:count]


def resolve(dz: deezer.Deezer, entry: Entry, per_album: int) -> Resolved:
    album, score = find_album(dz, entry)
    if album is None:
        return Resolved(entry, note="no search results")
    if score < MATCH_THRESHOLD:
        return Resolved(
            entry, album=album, score=score,
            note=f"low confidence ({score:.2f}) — matched "
                 f"{album['artist']['name']} - {album['title']}",
        )
    try:
        tracks = top_tracks(dz, album["id"], per_album)
    except Exception as e:  # noqa: BLE001
        return Resolved(entry, album=album, score=score, note=f"track fetch failed: {e}")
    if not tracks:
        return Resolved(entry, album=album, score=score, note="album has no tracks")
    return Resolved(entry, album=album, score=score, tracks=tracks)


# ── connection and credentials ────────────────────────────────────────────────

def _https(url: str) -> str:
    return re.sub(r"^http://", "https://", url, flags=re.IGNORECASE)


class _HttpsSession(requests.Session):
    """Send over HTTPS the requests that were meant for plain HTTP.

    deezer-py 1.3.7 calls Deezer's private API with an http:// URL, which would send
    the ARL cookie, hence full access to the account, in clear over the network.
    """

    def request(self, method, url, *args, **kwargs):
        # Before the cookies are chosen: the one of the session is only for HTTPS, and
        # Deezer refuses to create a playlist without it ("Invalid CSRF token").
        return super().request(method, _https(url), *args, **kwargs)

    def send(self, request, **kwargs):
        request.url = _https(request.url)  # redirects do not go through request()
        return super().send(request, **kwargs)


def connect() -> deezer.Deezer:
    dz = deezer.Deezer()
    dz.session = dz.api.session = dz.gw.session = _HttpsSession()
    return dz


def load_arl(config_path: Path) -> str:
    with config_path.open("rb") as fh:
        cfg = tomllib.load(fh)
    arl = cfg.get("deezer", {}).get("arl", "").strip()
    if not arl:
        raise SystemExit(f"No Deezer ARL found in {config_path}")
    return arl


# ── reporting ─────────────────────────────────────────────────────────────────

def print_report(results: list[Resolved]) -> list[int]:
    """Print a per-album breakdown and return the flat list of track IDs to add."""
    track_ids: list[int] = []
    matched = 0
    for r in results:
        e = r.entry
        if r.ok:
            matched += 1
            hit = r.album
            flag = "" if r.score >= 0.85 else f"  (~{r.score:.2f})"
            print(f"[{e.lineno:>3}] {e.artist} - {e.album}")
            print(f"      -> {hit['artist']['name']} - {hit['title']} "
                  f"(album {hit['id']}){flag}")
            for t in r.tracks:
                print(f"         - {t['title']}  (id {t['id']}, rank {t.get('rank')})")
                track_ids.append(int(t["id"]))
        else:
            print(f"[{e.lineno:>3}] {e.artist} - {e.album}")
            print(f"      !! SKIPPED: {r.note}")
    print()
    print(f"Matched {matched}/{len(results)} albums; {len(track_ids)} tracks selected.")
    return track_ids


# ── main ──────────────────────────────────────────────────────────────────────

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("input", type=Path, help="Text file of 'N. Artist - Album' lines")
    ap.add_argument("--name", default=None,
                    help="Playlist title (default: derived from the input filename)")
    ap.add_argument("--description", default="",
                    help="Playlist description")
    ap.add_argument("--per-album", type=int, default=2,
                    help="Number of top tracks per album (default 2)")
    ap.add_argument("--limit", type=int, default=None,
                    help="Only process the first N entries (for testing)")
    ap.add_argument("--config", type=Path, default=DEFAULT_STREAMRIP_CONFIG,
                    help="streamrip config.toml holding the Deezer ARL")
    ap.add_argument("--private", action="store_true",
                    help="Create the playlist as private (default public)")
    ap.add_argument("--create", action="store_true",
                    help="Actually create the playlist. Without this flag it is a dry run.")
    args = ap.parse_args()

    playlist_name = args.name or f"{args.input.stem} — top {args.per_album} per album"

    entries = parse_input(args.input)
    if args.limit is not None:
        entries = entries[: args.limit]
    if not entries:
        raise SystemExit("No usable entries in input file.")
    print(f"Parsed {len(entries)} entries from {args.input}\n")

    dz = connect()
    if args.create:  # searching needs no account
        if not dz.login_via_arl(load_arl(args.config)):
            raise SystemExit("Deezer login failed — the ARL may be expired.")
        user = dz.current_user
        print(f"Logged in as {user.get('name')} (id {user.get('id')})\n")

    results = [resolve(dz, e, args.per_album) for e in entries]
    print()
    track_ids = print_report(results)

    if not args.create:
        print("\nDRY RUN — no playlist created. Re-run with --create to build it.")
        return 0

    if not track_ids:
        raise SystemExit("Nothing to add; aborting playlist creation.")

    status = deezer.gw.PlaylistStatus.PRIVATE if args.private else deezer.gw.PlaylistStatus.PUBLIC
    print(f"\nCreating playlist {playlist_name!r} ({'private' if args.private else 'public'})...")
    # create_playlist() wraps each id into [id, 0] itself, so pass flat track ids.
    playlist_id = dz.gw.create_playlist(
        title=playlist_name,
        status=status,
        description=args.description,
        songs=track_ids,
    )
    print(f"Created playlist id {playlist_id} with {len(track_ids)} tracks.")
    print(f"URL: https://www.deezer.com/playlist/{playlist_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

# DZplaylist

Build a **Deezer playlist** from a plain-text "best albums" list. For every
`Artist – Album` entry, the script finds the album on Deezer, keeps its **two
most popular tracks** (highest play `rank`), and creates a playlist containing
them.

Given a list like [`top2024.txt`](top2024.txt):

```
Charli xcx - Brat (2024) (58.20)
The Cure - Songs of a Lost World (2024) (55.10)
...
```

it produces a Deezer playlist with the two biggest tracks from *Brat*, from
*Songs of a Lost World*, and so on.

**This script was vibe coded with a beer in my hand, so that I could turn *[Redacted]*’s annual top list into a playlist. Don’t expect too much.**

## Features

- **Two input formats** are accepted transparently:
  - numbered: `1. Radiohead - A Moon Shaped Pool`
  - annotated: `Radiohead - A Moon Shaped Pool (2016) (52.51)`
- **Robust album matching** on artist and title, with fallbacks that handle
  real-world list quirks:
  - punctuation mismatches (`Hardwired...` vs Deezer's `Hardwired…`)
  - author annotations the catalog doesn't carry
    (`Un Verano Sin Ti (A Summer Without You)`, `All Born Screaming / Todos Nacen Gritando`)
  - all-punctuation titles (`BEAK> - >>>>`, `★ (Blackstar)`)
  - albums credited in another way (`Tom Misch & Yussef Dayes`, credited to
    Tom Misch alone; `Silk Sonic`, credited to Bruno Mars)
  - a **gate** that rejects the same title by an unrelated artist
- **The right edition**: the original album rather than its single or a deluxe
  edition, never a censored version when there is another one, then the entry that
  people listen to when Deezer has the same album several times.
- **Dry run by default** — nothing is written to your account until you pass `--create`.
- Albums found in the bundled lists, in December 2026:

  | 2019 | 2020 | 2021 | 2022 | 2023 | 2024 | 2025 |
  |---|---|---|---|---|---|---|
  | 98/100 | 95/99 | 96/100 | 100/100 | 100/100 | 98/100 | 98/99 |

  The others are skipped rather than forced to a wrong match. Most are absent from
  Deezer's catalog; a few have another name there, such as `K+D`, listed as
  Kruder & Dorfmeister.

## Requirements

- Python 3.11+ (uses `tomllib` from the standard library)
- [`deezer-py`](https://pypi.org/project/deezer-py/) (see `requirements.txt`)
- A Deezer **ARL** cookie for a logged-in account (only needed to *create* a
  playlist; searching/matching works without one).

## Setup

```bash
python3 -m venv venv
venv/bin/pip install -r requirements.txt
```

## Authentication

The playlist is created on the account behind your **ARL** cookie. By default
the script reads it from [streamrip](https://github.com/nathom/streamrip)'s
config:

```
~/.config/streamrip/config.toml      # [deezer] arl = "..."
```

Point it elsewhere with `--config /path/to/config.toml`. The file must contain:

```toml
[deezer]
arl = "your_arl_cookie_here"
```

> **Never commit your ARL.** It grants full access to your Deezer account.
> `config.toml` and `*.arl` are git-ignored.

The ARL is only read and sent with `--create`, and always over HTTPS. `deezer-py`
1.3.7 would send it over plain HTTP, readable by anyone on the network: the script
prevents this, but other tools based on that library may not.

## Usage

```bash
# Dry run — search, match, and print what would be added (no changes made)
venv/bin/python dzplaylist.py top2024.txt

# Actually create the playlist
venv/bin/python dzplaylist.py top2024.txt --create
```

### Options

| Flag | Default | Description |
|---|---|---|
| `--create` | *(off)* | Create the playlist. Without it, the run is a dry run. |
| `--name NAME` | derived from filename | Playlist title. |
| `--description TEXT` | *(empty)* | Playlist description. |
| `--per-album N` | `2` | Number of top tracks to take from each album. |
| `--private` | *(off)* | Create the playlist as private (default is public). |
| `--limit N` | *(all)* | Only process the first N entries (handy for testing). |
| `--config PATH` | streamrip config | Path to the `config.toml` holding the ARL. |

## Input format

One album per line, `Artist - Album`, split on the **first** ` - `. A leading
rank (`12. ` / `12) `) and trailing `(year)` / `(score)` annotations are
stripped automatically. Blank lines and lines without a ` - ` separator are
skipped with a warning.

## How matching works

For each entry the script runs several Deezer album searches (structured,
plain, punctuation-flattened, and cleaned-title variants), scores every
candidate with a composite artist+title similarity, and keeps the best. A match
below the confidence threshold is skipped rather than added, so a missing album
never pollutes the playlist with the wrong record. The two tracks with the highest
Deezer `rank` (a popularity signal) are then selected.

## Project layout

| File | Purpose |
|---|---|
| `dzplaylist.py` | The CLI script. |
| `matching.py` | String similarity helpers, adapted from Antra (see below). |
| `requirements.txt` | Python dependencies. |
| `LICENSE` | GNU General Public License v3. |
| `top20XX.txt` | Example album lists. |

## Attribution & license

DZplaylist is distributed under the **GNU GPL v3** (see [`LICENSE`](LICENSE)), like
[`deezer-py`](https://pypi.org/project/deezer-py/), which it depends on.

`matching.py` is adapted from [Antra](https://github.com/antraverse/Antra) v1.1.6
(`antra/utils/matching.py`), which was published under the MIT License. Its notice is
kept at the top of the file.

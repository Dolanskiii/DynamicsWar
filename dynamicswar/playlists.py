"""The user's playlists on the service in use: which of their tracks exist in a better master.

A playlist holds tracks, and every track is taken from one edition of an album. Checking a
track means comparing that album once - the same comparison as in the search - and then setting
the track against the same track on the best edition. What a comparison found out per track is
kept (Compared), so an album compared before, from the search, the library or another playlist,
is not asked for again."""
import json
import threading
import time
from pathlib import Path

from . import __version__, core, discover, editions, library

MAX_LISTS = 500         # playlists read from the account
MAX_TRACKS = 2000       # tracks read per playlist
PAGE = 100
# A compilation or box set that has no other edition says nothing about the album a track first
# came out on. A single is different: of the eight singles in the first real playlists none
# belonged to an album, so a single without another edition is simply the only edition.
LOOSE_TYPES = library.BOX_TYPES


# ------------------------------------------------------------ what the service returns

def entry(p):
    """One playlist as the interface shows it."""
    owner = p.get("owner") if isinstance(p.get("owner"), dict) else {}
    pictures = next((p[k] for k in ("images300", "images150", "images") if isinstance(p.get(k), list) and p[k]), [])
    updated = p.get("updated_at") or p.get("created_at")
    try:
        day = time.strftime("%Y-%m-%d", time.localtime(int(updated))) if updated else ""
    except (TypeError, ValueError, OverflowError, OSError):
        day = str(updated)[:10]
    return {"id": str(p.get("id")), "name": p.get("name") or p.get("title") or "?",
            "tracks": p.get("tracks_count") or 0, "updated": day, "owner": owner.get("name") or "",
            "covers": [u for u in pictures if isinstance(u, str)][:4],
            # changes when the playlist does: the stored track list is read again then
            "stamp": f"{updated}|{p.get('tracks_count')}"}


def row(t, album_url=None):
    """One track of a playlist with the edition it is taken from."""
    album = dict(t.get("album") or {}) if isinstance(t.get("album"), dict) else {}
    who = t.get("performer") if isinstance(t.get("performer"), dict) else {}
    if not album.get("artist"):
        album["artist"] = who
    for key in ("maximum_bit_depth", "maximum_sampling_rate"):      # the album block may leave them out
        if not album.get(key):
            album[key] = t.get(key)
    title, version = t.get("title") or "", t.get("version")
    shown = f"{title} ({version})" if version and core.norm(version) not in core.norm(title) else title
    return {"id": str(t.get("id")), "title": shown, "artist": who.get("name") or core.artist_name(album) or "?",
            "isrc": t.get("isrc") or None, "key": core.split_title(title, version)[0],
            "album": library.entry(album, album_url) if album.get("id") else None}


# ------------------------------------------------------------ what a comparison found out

def record(result, query=None, when=None, origin="search", requests=None):
    """The part of a comparison that single tracks are judged by: the editions with their place
    in the ranking and the dynamics of every album track on every ranked edition."""
    query = {k: (query or {}).get(k) for k in ("artist", "artist_id", "title", "ids")}
    group = (result.get("groups") or [None])[0]
    ranked = (group or {}).get("ranked") or []
    eds = {}
    for v in ranked:
        eds[str(v["id"])] = dict(library.brief(v), rank=v["rank"], master=v.get("same_as") or v["rank"])
    for v in (group or {}).get("unranked") or []:
        eds[str(v["id"])] = dict(library.brief(v), unranked=True)
    for v in (result.get("excluded") or []) + (result.get("partials") or []):
        eds.setdefault(str(v["id"]), dict(
            library.brief(v), reason=v.get("excluded_reason") or "Not an edition of the album: it holds only some of its tracks."))
    album = result.get("album") or {}
    title = query["title"] or album.get("title")
    ids = [str(i) for i in (query["ids"] or [])]
    if not eds and not ids:
        return None
    artist = album.get("artist") or query["artist"] or ""
    key = (f"{discover._artist_key(artist)}|{discover.album_key(title)}" if title
           else "id|" + (ids[0] if ids else sorted(eds)[0]))
    rows = []
    for r in (group or {}).get("tracks") or (group or {}).get("single") or []:
        cells = {}
        for one, c in (r.get("values") or {}).items():
            cell = {"d": c.get("dynamics"), "id": c.get("id"), "isrc": c.get("isrc")}
            if c.get("title") and c["title"] != r.get("title"):
                cell["title"] = c["title"]
            cells[str(one)] = {k: v for k, v in cell.items() if v is not None}
        rows.append({"key": r.get("key") or core.split_title(r.get("title"))[0], "title": r.get("title"), "values": cells})
    return {"key": key, "when": when or time.strftime("%Y-%m-%d %H:%M:%S"), "origin": origin, "requests": requests,
            "query": query if query["title"] else None, "editions": eds,
            "order": [str(v["id"]) for v in sorted(ranked, key=lambda v: v["rank"])], "tracks": rows,
            # every release the comparison was started for belongs here, found again or not
            "asked": ids,
            "made": __version__}                # the rules it was ranked with


class Compared:
    """Comparisons by album and by edition, kept between sessions (path=None: only in memory)."""

    def __init__(self, path=None):
        self.path = Path(path) if path else None
        self.lock = threading.Lock()
        self.albums, self.editions = {}, {}
        if self.path:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("albums"), dict):
                    for rec in data["albums"].values():
                        self._take(rec)
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                self.albums, self.editions = {}, {}

    def _take(self, rec):
        self.albums[rec["key"]] = rec
        for one in list(rec.get("editions") or {}) + list(rec.get("asked") or []):
            known = self.albums.get(self.editions.get(one))
            # an edition stays with the newer comparison that names it
            if known is None or known is rec or str(known.get("when")) <= str(rec.get("when")):
                self.editions[one] = rec["key"]

    def add(self, rec, save=True):
        """Keeps the newer comparison per album. Returns True when it was taken."""
        if not rec:
            return False
        with self.lock:
            old = self.albums.get(rec["key"])
            if old and rec.get("origin") == "report" and str(old.get("when")) >= str(rec.get("when")):
                # A report read in again is a comparison that is already known, replayed. It only
                # replaces what an earlier version ranked, and the entry keeps where it came from.
                if old.get("made") == rec.get("made"):
                    return False
                rec = dict(rec, when=old.get("when"), origin=old.get("origin"), requests=old.get("requests"))
            elif old and str(old.get("when")) > str(rec.get("when")):
                return False
            self._take(rec)
            if save:
                self._save()
        return True

    def _save(self):
        if not self.path:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"albums": self.albums}, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            pass

    def save(self):
        with self.lock:
            self._save()

    def find(self, album_id):
        """The comparison that covers this edition, or None when its album was never compared."""
        with self.lock:
            return self.albums.get(self.editions.get(str(album_id)))


def import_reports(store, folder, service="qobuz"):
    """Reads the diagnostic reports of earlier comparisons on this service, replayed with the
    current rules - so albums compared before the playlists existed need no new requests."""
    taken = 0
    for path in sorted(Path(folder).glob("*.json")):
        if path.name.startswith("_"):
            continue
        try:
            report = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(report, dict) or not isinstance(report.get("query"), dict):
                continue
            where = report.get("service") if isinstance(report.get("service"), str) else "qobuz"
            if where != service or not isinstance(report.get("albums"), list) or not report["albums"]:
                continue
            query = report["query"]
            result = editions.compare(report["albums"], query.get("title"), where.capitalize(), query.get("artist"))
            taken += store.add(record(result, query, report.get("when"), "report"), save=False)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    if taken:
        store.save()
    return taken


# ------------------------------------------------------------ one track against the best edition

def _cell(rec, album_id, track):
    """The row of the comparison that is this track, and its value on the playlist's edition.
    Found by the track's id, then its ISRC, then its name."""
    rows = [(r, r["values"][album_id]) for r in rec.get("tracks") or [] if album_id in (r.get("values") or {})]
    for test in (lambda r, c: c.get("id") is not None and str(c["id"]) == track.get("id"),
                 lambda r, c: c.get("isrc") and c["isrc"] == track.get("isrc"),
                 lambda r, c: track.get("key") and r.get("key") == track["key"],
                 lambda r, c: track.get("key") and core.split_title(c.get("title") or r.get("title"))[0] == track["key"]):
        hit = next(((r, c) for r, c in rows if test(r, c)), None)
        if hit:
            return hit
    return None


def _shown(edition, value):
    """An edition as a row shows it, with the track's own dynamics instead of the album's."""
    mark = editions.assess({"plr_mean": value}) if value is not None else None
    return dict(edition, dynamics=value, level=mark[1] if mark else None, verdict=mark[0] if mark else None)


def outcome(rec, album_id, track, service="Qobuz"):
    """What a comparison means for one track of a playlist:
    master      the track is at least MIN_GAIN dB more dynamic on the best edition
    resolution  the same (or practically the same) master exists in a higher resolution
    best        nothing better on the service
    other       the track cannot be compared, with the reason"""
    album_id = str(album_id)
    out = {"when": str(rec.get("when") or "")[:16], "origin": rec.get("origin"), "requests": rec.get("requests"),
           "query": rec.get("query")}
    eds = rec.get("editions") or {}
    mine = eds.get(album_id)
    if mine is None:
        return dict(out, kind="other", reason=f"{service} did not return this release - it may have been withdrawn.")
    if mine.get("reason"):
        return dict(out, kind="other", mine=_shown(mine, None), reason=mine["reason"])
    ranked = [eds[i] for i in rec.get("order") or [] if i in eds]
    out["editions"] = sum(1 for v in eds.values() if not v.get("reason"))
    if "rank" not in mine:
        if out["editions"] > 1:
            return dict(out, kind="other", mine=_shown(mine, mine.get("dynamics")),
                        reason="Shares no track with loudness data with the other editions.")
        ranked = [mine]
    alone = len(ranked) == 1
    if alone and str(mine.get("release_type") or "").lower() in LOOSE_TYPES:
        return dict(out, kind="other", mine=_shown(mine, None),
                    reason="Taken from a compilation or box set that has no other edition. The album the track "
                           "first came out on is not searched for.")
    hit = _cell(rec, album_id, track)
    if hit is None:
        if alone:                               # nothing to compare with anyway
            return dict(out, kind="best", only=True, mine=_shown(mine, None))
        return dict(out, kind="other", mine=_shown(mine, None),
                    reason="Bonus track or another take: it is not one of the album's own tracks, and only those "
                           "are compared between editions.")
    cells, here = hit[0]["values"], hit[1].get("d")
    out["mine"] = _shown(mine, here)
    if alone:
        return dict(out, kind="best", only=True)
    best = next((v for v in ranked if str(v["id"]) in cells), mine)        # the best edition that has the track
    if best is mine:
        return dict(out, kind="best")
    # The first place among equals goes to the edition with the most content. For a single track
    # that says nothing: the edition named like the one in the playlist is the closer suggestion.
    twin = next((v for v in ranked if str(v["id"]) in cells and v is not mine and v.get("master") == best.get("master")
                 and (v["bits"], v["rate"]) == (best["bits"], best["rate"])
                 and core.norm(v["label"]) == core.norm(mine["label"])), None)
    best = twin or best
    there = cells[str(best["id"])].get("d")
    same = mine.get("master") == best.get("master")
    higher = (best["bits"], best["rate"]) > (mine["bits"], mine["rate"])
    if here is None or there is None:
        if same and higher:
            return dict(out, kind="resolution", best=_shown(best, there), gain=None, same_master=True)
        return dict(out, kind="other", reason=f"{service} has no peak level for this track, so the gain cannot be "
                                              "stated. Open the comparison for the details.")
    gain = round(there - here, 1)
    out.update(best=_shown(best, there), gain=gain, same_master=same)
    if not same and gain >= library.MIN_GAIN:
        return dict(out, kind="master")
    if higher:
        return dict(out, kind="resolution")
    return dict(out, kind="best", equal=True)


def summary(checks):
    """How the tracks of a playlist stand: a count per result, None counts as not checked."""
    count = {"master": 0, "resolution": 0, "best": 0, "other": 0, "todo": 0}
    for c in checks:
        count[c["kind"] if c and c.get("kind") in count else ("todo" if not c else "other")] += 1
    return count


# ------------------------------------------------------------ playlists as read, kept between sessions

class Lists:
    """The track lists read so far, by playlist (path=None: only in memory). A list is read
    again when the playlist changed on the service."""

    def __init__(self, path=None):
        self.path = Path(path) if path else None
        self.lock = threading.Lock()
        self.data = {}
        if self.path:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("lists"), dict):
                    self.data = data["lists"]
            except (OSError, ValueError):
                pass

    def get(self, playlist_id, stamp=None):
        """The stored tracks, or None when there are none or the playlist changed since."""
        with self.lock:
            kept = self.data.get(str(playlist_id))
        if not isinstance(kept, dict) or (stamp is not None and kept.get("stamp") != stamp):
            return None
        return kept.get("rows") or []

    def put(self, playlist_id, stamp, rows):
        with self.lock:
            self.data[str(playlist_id)] = {"stamp": stamp, "read": time.strftime("%Y-%m-%d %H:%M"), "rows": rows}
            self._save()

    def keep_only(self, playlist_ids):
        """Drops the lists of playlists that no longer exist."""
        with self.lock:
            gone = set(self.data) - {str(i) for i in playlist_ids}
            for one in gone:
                del self.data[one]
            if gone:
                self._save()

    def _save(self):
        if not self.path:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"lists": self.data}, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            tmp.replace(self.path)
        except OSError:
            pass

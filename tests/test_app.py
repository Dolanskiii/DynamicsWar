"""Tests for search, edition logic, client and local server (no network needed).

    python -m unittest discover -s tests -v
"""
import json
import time
import unittest
import urllib.error
import urllib.request

from dynamicswar import core, demo, discover, editions, history, playlists, server
from dynamicswar.client import Client


def track(title, gain, peak=0.95, version=None, duration=240, isrc=None):
    return {"title": title, "version": version, "duration": duration, "isrc": isrc,
            "audio_info": {"replaygain_track_gain": gain, "replaygain_track_peak": peak}}


def album(album_id, title, tracks, bits=16, rate=44.1, version=None, release_type="album"):
    return {"id": album_id, "title": title, "version": version, "artist": {"name": "Band", "id": 1},
            "maximum_bit_depth": bits, "maximum_sampling_rate": rate, "release_type": release_type,
            "release_date_original": "1980-01-01", "label": {"name": "L"},
            "tracks_count": len(tracks), "tracks": {"items": tracks}}


SONGS = [f"Song {c}" for c in "ABCDEFGH"]
BONUS = [f"Bonus {c}" for c in "KLMNOP"]


def songs(gain, wobble=0.0, version=None, names=SONGS):
    return [track(s, gain + wobble * (i % 3), version=version) for i, s in enumerate(names)]


class TitleTests(unittest.TestCase):
    def test_album_key_strips_edition_words(self):
        key = discover.album_key
        self.assertEqual(key("Rumours (Deluxe Edition)"), "rumours")
        self.assertEqual(key("Rumours 2004 Remaster"), "rumours")
        self.assertEqual(key("Rumours Super Deluxe Edition"), "rumours")
        self.assertEqual(key("Thriller 40th Anniversary"), "thriller")
        self.assertEqual(key("Chicago 17"), "chicago 17")       # a bare number belongs to the name
        self.assertEqual(key("1984"), "1984")
        self.assertEqual(key("Deluxe"), "deluxe")               # never strip the whole title

    def test_title_matches(self):
        m = discover.title_matches
        self.assertTrue(m("Thriller", None, "thriller"))
        self.assertTrue(m("Thriller 25", None, "thriller"))
        self.assertTrue(m("Thriller", "25th Anniversary Edition", "thriller"))
        self.assertFalse(m("Thriller Live", None, "thriller"))
        self.assertFalse(m("Bad", None, "thriller"))

    def test_display_title_keeps_real_brackets(self):
        self.assertEqual(discover.display_title("Rumours (Deluxe Edition)"), "Rumours")
        self.assertEqual(discover.display_title("(What's the Story) Morning Glory?"),
                         "(What's the Story) Morning Glory?")
        self.assertEqual(discover.display_title("Brothers In Arms - Remastered 1996"), "Brothers In Arms")

    def test_edition_text_and_kind(self):
        self.assertEqual(editions.text_kind(discover.edition_text("X (Live at Leeds)")), "live")
        self.assertEqual(editions.text_kind(discover.edition_text("X", "2019 Stereo Mix")), "mix")
        self.assertEqual(editions.text_kind(discover.edition_text("X (Mono)")), "mono")
        self.assertIsNone(editions.text_kind(discover.edition_text("X (2011 Stereo Remaster)")))
        self.assertIsNone(editions.text_kind(discover.edition_text("X Super Deluxe Edition")))


class GroupingTests(unittest.TestCase):
    def test_editions_of_one_album_become_one_entry(self):
        items = [dict(album("1", "Rumours", []), release_date_original="1977-02-04"),
                 dict(album("2", "Rumours (Deluxe Edition)", [], 24, 96), release_date_original="2013-01-29"),
                 album("3", "Rumours", [], version="2004 Remaster"),
                 album("4", "Tusk", [])]
        groups = discover.group_albums(items)
        self.assertEqual([(g["title"], g["count"]) for g in groups], [("Rumours", 3), ("Tusk", 1)])
        self.assertEqual(groups[0]["ids"], ["1", "2", "3"])
        self.assertEqual((groups[0]["year"], groups[0]["format"]), (1977, "24/96"))


class NumberedEditionTests(unittest.TestCase):
    def item(self, album_id, title, year, artist="Band"):
        return dict(album(album_id, title, []), release_date_original=f"{year}-01-01",
                    artist={"name": artist, "id": 1})

    def test_anniversary_editions_join_the_album(self):
        # titles and years as Qobuz lists them for Thriller
        groups = discover.group_albums([
            self.item("1", "Thriller", 1982), self.item("2", "Thriller 25 (Super Deluxe Edition)", 2008),
            self.item("3", "Thriller 25 Super Deluxe Edition", 2008), self.item("4", "Thriller 40", 2022),
            self.item("5", "Thriller", 2020, artist="Cover Band")])
        self.assertEqual([(g["title"], g["artist"], g["ids"]) for g in groups],
                         [("Thriller", "Band", ["1", "3", "2", "4"]), ("Thriller", "Cover Band", ["5"])])

    def test_numbered_albums_stay_separate(self):
        groups = discover.group_albums([self.item("1", "Chicago", 1970), self.item("2", "Chicago 17", 1984),
                                        self.item("3", "Chicago 16", 1982)])
        self.assertEqual([g["title"] for g in groups], ["Chicago", "Chicago 17", "Chicago 16"])

    def test_same_year_counts_as_the_same_album(self):
        groups = discover.group_albums([self.item("1", "Album", 1990), self.item("2", "Album 30", 1990)])
        self.assertEqual([g["count"] for g in groups], [2])


class EditionTests(unittest.TestCase):
    def setUp(self):
        self.original = album("o", "Album", songs(-4.0, 0.3))
        self.remaster = album("r", "Album", songs(-8.0, 0.5, "2010 Remaster"), 24, 96, "2010 Remaster")
        self.deluxes = [album(f"d{i}", "Album", songs(-8.0 - i, 0.2 * i, "Remaster")
                              + songs(-7.0, 0.0, None, BONUS), 24, 96, "Deluxe Edition")
                        for i in range(1, 5)]

    def result(self, *albums):
        return editions.compare(list(albums))

    def test_original_stays_when_deluxe_editions_dominate(self):
        r = self.result(self.original, *self.deluxes)
        self.assertEqual(r["album"]["tracks"], 8)
        ranked = r["groups"][0]["ranked"]
        self.assertEqual(len(ranked), 5)
        self.assertEqual(ranked[0]["id"], "o")
        self.assertEqual(r["excluded"], [])

    def test_one_ranking_on_album_tracks_with_reasons(self):
        r = self.result(self.original, self.remaster, *self.deluxes[:2])
        self.assertEqual([g["key"] for g in r["groups"]], ["editions"])
        g = r["groups"][0]
        self.assertEqual([v["id"] for v in g["ranked"]], ["o", "r", "d1", "d2"])
        self.assertEqual(g["best"], "o")
        self.assertIn("widest dynamics", g["verdict"])
        self.assertIn("Most dynamic master", g["ranked"][0]["reasons"][0])
        self.assertIn("less dynamic than #1", g["ranked"][1]["reasons"][0])
        self.assertIn("louder", g["ranked"][1]["reasons"][0])
        self.assertEqual([(v["group"], v["extra"]) for v in g["ranked"]],
                         [("standard", 0), ("standard", 0), ("expanded", 6), ("expanded", 6)])
        self.assertEqual([v["compared"] for v in g["ranked"]], [8, 8, 8, 8])    # bonus tracks ignored
        self.assertEqual([t["title"] for t in g["tracks"]], SONGS)              # album order

    def test_album_without_loudness_data_like_thriller(self):
        # live finding: the plain album has no ReplayGain on Qobuz, the anniversary editions do
        plain = album("p", "Album", [track(s, 0, 0) for s in SONGS], 24, 176.4)
        a25 = album("a", "Album 25 (Super Deluxe Edition)", songs(-8.0, 0.3) + songs(-7.0, names=BONUS), 24, 44.1)
        b25 = album("b", "Album 25 Super Deluxe Edition", songs(-8.2, 0.5) + songs(-7.0, names=BONUS[:5]))
        a40 = album("c", "Album 40", songs(-8.6, 0.1) + songs(-7.0, names=BONUS), 24, 44.1)
        r = self.result(plain, a25, b25, a40)
        self.assertEqual(r["album"]["tracks"], 8)                               # the plain album defines it
        self.assertEqual(sorted(v["id"] for v in r["groups"][0]["ranked"]), ["a", "b", "c"])
        self.assertEqual([v["compared"] for v in r["groups"][0]["ranked"]], [8, 8, 8])
        self.assertEqual([v["id"] for v in r["excluded"]], ["p"])
        self.assertIn("no loudness data", r["excluded"][0]["excluded_reason"])
        self.assertIn("1 edition(s) of the album cannot be ranked", r["notes"][0])

    def test_same_master_prefers_resolution_and_says_so(self):
        cd = album("cd", "Album", songs(-8.0, 0.5, "2010 Remaster"), version="2010 Remaster")
        r = self.result(self.original, self.remaster, cd)
        ranked = r["groups"][0]["ranked"]
        self.assertEqual([v["id"] for v in ranked], ["o", "r", "cd"])
        self.assertEqual(ranked[2]["same_as"], 2)
        self.assertIn("Same master as #2", ranked[2]["reasons"][0])
        self.assertIn("lower resolution", ranked[2]["reasons"][0])

    def test_other_versions_are_shown_but_not_ranked(self):
        live = album("l", "Album (Live in Paris)", songs(-6.0))
        mono = album("m", "Album", songs(-5.0), version="Mono")
        mix = album("x", "Album", songs(-7.0), version="2019 Mix")
        live_takes = album("t", "Album", songs(-6.0, version="Live"))        # only the tracks say so
        single = album("s", "Album", songs(-9.0)[:2], release_type="single")
        other = album("z", "Album 2", songs(-9.0, names=[f"Other {i}" for i in range(8)]))
        r = self.result(self.original, self.remaster, live, mono, mix, live_takes, single, other)
        reasons = {v["id"]: v["excluded_reason"] for v in r["excluded"]}
        self.assertEqual(reasons["l"], "Live recording")
        self.assertEqual(reasons["t"], "Live recording")
        self.assertEqual(reasons["m"], "Mono version")
        self.assertTrue(reasons["x"].startswith("Different mix"))
        self.assertTrue(reasons["s"].startswith("Single or EP"))
        self.assertTrue(reasons["z"].startswith("Not this album (0 of its 8 tracks"))
        self.assertEqual([v["id"] for v in r["groups"][0]["ranked"]], ["o", "r"])
        self.assertTrue(all(v["dynamics"] is not None for v in r["excluded"]))

    # ---- cases found in live Qobuz data (25.11.2026)

    def test_more_tracks_win_when_master_and_resolution_are_equal(self):
        # Linkin Park "From Zero": standard and deluxe are identical on the album tracks
        std = album("s", "Album", songs(-9.0, 0.3), 24, 48)
        dlx = album("d", "Album (Deluxe Edition)", songs(-9.0, 0.3) + songs(-8.0, names=BONUS[:3]), 24, 48)
        cd = album("c", "Album (Deluxe Edition)", songs(-9.0, 0.3) + songs(-8.0, names=BONUS[:3]))
        g = self.result(std, dlx, cd)["groups"][0]
        self.assertEqual([v["id"] for v in g["ranked"]], ["d", "s", "c"])       # resolution still comes first
        self.assertIn("In the same resolution, Album (Deluxe Edition) [24/48] has the most tracks", g["verdict"])
        self.assertIn("but 3 more track(s)", " ".join(g["ranked"][0]["reasons"]))
        self.assertIn("with 3 fewer track(s)", g["ranked"][1]["reasons"][0])

    def test_live_bootleg_without_live_in_its_name_is_not_an_edition(self):
        # AC/DC "Greatest Hits Broadcast Collection": same song titles, other recordings
        lengths = [200, 185, 320, 260, 410, 150, 290, 500]
        boot = album("b", "Greatest Hits Broadcast Collection",
                     [track(s, -3.0, duration=240 + d) for s, d in zip(SONGS, lengths)] + songs(-3.0, names=BONUS))
        r = editions.compare([self.original, self.remaster, boot], "Album")
        self.assertEqual([v["id"] for v in r["groups"][0]["ranked"]], ["o", "r"])
        self.assertIn("Different recordings", r["excluded"][0]["excluded_reason"])

    def test_remaster_with_other_lengths_is_not_admitted_by_its_name(self):
        # "Aerosmith (2024 Remastered)" on Tidal: three of eight tracks 4-6 s longer. A wider
        # tolerance for releases that call themselves a remaster was tried and taken out: this
        # release turned out to be put together from other releases.
        longer = [0, 0, 0, 4, 6, -1, 0, 5]
        new = album("n", "Album (2024 Remastered)",
                    [track(s, -6.0, version="2024 Remaster", duration=240 + d) for s, d in zip(SONGS, longer)], 24, 96)
        r = editions.compare([self.original, self.remaster, new], "Album")
        self.assertEqual([v["id"] for v in r["groups"][0]["ranked"]], ["o", "r"])
        self.assertIn("Different recordings", r["excluded"][0]["excluded_reason"])

    def test_release_put_together_from_several_releases_is_shown_but_not_ranked(self):
        # Tidal plays some catalogue entries track by track from other releases; the service
        # marks every track with the release its audio comes from
        def marked(a, sources):
            for t, source in zip(a["tracks"]["items"], sources):
                t["source"] = source
            return a
        own = marked(album("o", "Album", songs(-8.0, 0.3)), [-9.0] * 8)
        mix = marked(album("m", "Album", [track(s, -3.0 - (i % 2) * 6) for i, s in enumerate(SONGS)], 24, 96),
                     [-5.8, -9.0, -5.8, -9.0, -12.9, -9.0, -5.8, -9.0])
        r = editions.compare([own, mix], "Album", "Tidal")
        group = r["groups"][0]
        self.assertEqual([v["id"] for v in group["ranked"] + group["unranked"]], ["o"])
        out = r["excluded"][0]
        self.assertEqual(out["id"], "m")
        self.assertIn("Put together by Tidal from tracks of 3 different releases", out["excluded_reason"])
        self.assertIsNotNone(out["dynamics"])               # its values are still shown
        self.assertIn("not ranked", r["notes"][0])
        # one source for all tracks: an ordinary release
        self.assertEqual(len(editions.compare([own, marked(album("p", "Album", songs(-5.0, 0.3), 24, 96), [-6.0] * 8)],
                                              "Album")["groups"][0]["ranked"]), 2)

    def test_box_set_counts_but_stands_behind_the_album(self):
        # "Bonfire" contains Back In Black, "Studio Collection" contains Meteora
        box = album("x", "Studio Collection", songs(-8.0, 0.5, "2010 Remaster")
                    + songs(-7.0, names=[f"Other {i}" for i in range(30)]), 24, 96)
        best_of = album("h", "Greatest Hits", songs(-8.0, 0.5)[:4] + songs(-7.0, names=BONUS))
        r = editions.compare([self.original, self.remaster, box, best_of], "Album")
        ranked = r["groups"][0]["ranked"]
        self.assertEqual([v["id"] for v in ranked], ["o", "r", "x"])
        self.assertTrue(ranked[2]["foreign"])
        self.assertIn("as part of another release", ranked[2]["reasons"][0])
        self.assertIn("Not this album (4 of its 8 tracks", r["excluded"][0]["excluded_reason"])

    def test_album_name_decides_the_track_list_not_a_smaller_live_album(self):
        # Dire Straits: "Live At The BBC" has fewer tracks than the album and no brackets in its title
        live = album("l", "Live At The BBC", [track(s, -6.0, duration=300) for s in SONGS[:6]])
        r = editions.compare([self.original, live], "Album")
        self.assertEqual(r["album"]["tracks"], 8)
        self.assertEqual(r["excluded"][0]["excluded_reason"], "Live recording")

    def test_track_names_that_differ_between_remasters(self):
        # Black Sabbath "Paranoid": 'War Pigs' (2009) is 'War Pigs / Luke's Wall' (2012)
        names = ["War Pigs / Luke's Wall", "Jack the Stripper / Fairies Wear Boots"] + SONGS[:6]
        other = ["War Pigs", "Fairies Wear Boots"] + SONGS[:6]
        a = album("a", "Album", [track(s, -4.0 - 0.1 * i, duration=200 + 30 * i) for i, s in enumerate(names)])
        b = album("b", "Album", [track(s, -6.0 - 0.3 * i, duration=201 + 30 * i) for i, s in enumerate(other)])
        g = editions.compare([a, b], "Album")["groups"][0]
        self.assertEqual([v["compared"] for v in g["ranked"]], [8, 8])

    def test_format_in_the_title_is_not_part_of_the_name(self):
        # Guns N' Roses: "Appetite For Destruction (Super Deluxe) - 192 kHz"
        self.assertEqual(discover.album_key("Appetite For Destruction - 192 kHz"), "appetite for destruction")
        self.assertEqual(discover.display_title("Appetite For Destruction - 192 kHz"), "Appetite For Destruction")
        self.assertEqual(discover.album_key("A Little Bit"), "a little bit")

    def test_old_box_set_with_better_masters_of_some_tracks(self):
        # Aerosmith "Pandora's Box": 4 of 8 album tracks as the same recording (same ISRC) in a far more
        # dynamic master, the rest as alternate takes - no edition of the album, but worth a hint
        current = album("a", "Album", [track(s, -8.5, isrc=f"US{i}") for i, s in enumerate(SONGS)], 24, 96)
        cd = album("c", "Album", [track(s, -8.7, isrc=f"US{i}") for i, s in enumerate(SONGS)])
        box = album("p", "Pandora's Box",
                    [track(s, -4.5, isrc=f"US{i}") for i, s in enumerate(SONGS[:4])]
                    + [track(s, -3.0, version="Alternate Version", duration=240) for s in SONGS[4:7]]
                    + songs(-4.0, names=BONUS))
        same_level = album("g", "Greatest Hits", [track(s, -8.5, isrc=f"US{i}") for i, s in enumerate(SONGS[:3])]
                           + songs(-8.0, names=BONUS))
        r = editions.compare([current, cd, box, same_level], "Album")
        self.assertEqual([v["id"] for v in r["groups"][0]["ranked"]], ["a", "c"])
        self.assertEqual([x["id"] for x in r["partials"]], ["p"])              # equally loud best-of: no hint
        hint = r["partials"][0]
        self.assertEqual((hint["count"], hint["album_size"], hint["gain"]), (4, 8, 4.0))
        self.assertEqual([t["title"] for t in hint["tracks"]], SONGS[:4])
        self.assertIn("4 of the album's 8 tracks as the same recording, on average 4.0 dB more dynamic", hint["summary"])
        self.assertEqual([v["id"] for v in r["excluded"]], ["g"])              # the box is not listed twice

    def test_take_marked_as_alternate_is_another_recording_even_at_equal_length(self):
        a = {"isrc": None, "variant": False, "duration": 193}
        self.assertFalse(editions.same_recording(a, {"isrc": None, "variant": True, "duration": 193}))
        self.assertTrue(editions.same_recording(a, {"isrc": None, "variant": False, "duration": 195}))
        self.assertTrue(editions.same_recording(dict(a, isrc="X1"), {"isrc": "X1", "variant": True, "duration": 400}))

    def test_six_step_meter(self):
        level = lambda plr: editions.assess({"plr_mean": plr, "gain_mean": -8.0})
        self.assertEqual([level(x)[1] for x in (5.0, 6.0, 6.9, 7.0, 8.4, 8.5, 9.9, 10.0, 12.9, 13.0, 16.0)],
                         [1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6])
        self.assertEqual([level(x)[0] for x in (5.0, 7.0, 10.0, 13.0)],
                         ["Heavily compressed", "Moderately compressed", "Dynamic", "Very dynamic"])
        by_loudness = lambda gain: editions.assess({"plr_mean": None, "gain_mean": gain})
        self.assertEqual([by_loudness(g)[1] for g in (-12.0, -10.0, -8.5, -7.0, -5.5, -4.0)], [1, 2, 3, 4, 5, 6])
        self.assertIsNone(editions.assess({"plr_mean": None, "gain_mean": None}))

    def test_alternate_version_with_identical_lengths_is_not_an_edition(self):
        # Daft Punk "Random Access Memories (Drumless Edition)": same lengths, other ISRCs, more dynamic
        # because the drums are missing - it was ranked first
        plain = album("a", "Album", [track(s, -6.5, peak=1.0, isrc=f"US{i}") for i, s in enumerate(SONGS)], 24, 88.2)
        anniv = album("b", "Album", [track(s, -6.5, peak=1.0, isrc=f"US{i}") for i, s in enumerate(SONGS)]
                      + songs(-3.0, names=BONUS), 24, 44.1, version="10th Anniversary Edition")
        drumless = album("d", "Album", [track(f"{s} (Drumless Edition)", -5.3, peak=0.99, isrc=f"GB{i}")
                                        for i, s in enumerate(SONGS)], 24, 88.2, version="Drumless Edition")
        r = editions.compare([plain, anniv, drumless], "Album")
        self.assertEqual([v["id"] for v in r["groups"][0]["ranked"]], ["a", "b"])
        self.assertEqual([(v["id"], v["excluded_reason"]) for v in r["excluded"]],
                         [("d", "Different mix (remix, new stereo or surround mix)")])
        # the same without a known keyword: the mark on every track gives it away
        odd = album("e", "Album", [track(f"{s} (Kazoo Rendition)", -5.3) for s in SONGS], version="Kazoo Rendition")
        r = editions.compare([plain, anniv, odd], "Album")
        self.assertEqual(r["excluded"][0]["excluded_reason"],
                         "Different version of the album (every track is marked \u201cKazoo Rendition\u201d)")

    def test_marks_that_every_edition_shares_do_not_exclude(self):
        # remaster wording is neutral, and a mark the album itself carries (soundtrack) is no difference
        a = album("a", "Album", [track(f"{s} (From the Motion Picture)", -6.0) for s in SONGS])
        b = album("b", "Album", [track(f"{s} (From the Motion Picture)", -8.0 - 0.2 * i, version="2015 Remaster")
                                 for i, s in enumerate(SONGS)], 24, 96)
        r = editions.compare([a, b], "Album")
        self.assertEqual(len(r["groups"][0]["ranked"]), 2)
        self.assertEqual(r["excluded"], [])
        self.assertEqual(editions.special_words(["2012 remaster", "drumless edition", "feat someone"]),
                         ["drumless", "feat someone"])

    def test_tracks_that_repeat_the_album_title_or_share_its_isrcs(self):
        # Bad Omens "CONCRETE JUNGLE (Original Soundtrack)": the 16-bit edition appends
        # "(Original Soundtrack)" to every track, the 24-bit edition does not - same ISRCs
        hi = album("h", "Jungle (Original Soundtrack)", [track(s, -9.0, isrc=f"US{i}") for i, s in enumerate(SONGS)], 24, 48)
        cd = album("c", "Jungle (Original Soundtrack)",
                   [track(f"{s} (Original Soundtrack)", -9.2, isrc=f"US{i}") for i, s in enumerate(SONGS)])
        r = editions.compare([hi, cd], "Jungle")
        self.assertEqual([v["id"] for v in r["groups"][0]["ranked"]], ["h", "c"])
        self.assertEqual(r["excluded"], [])
        # same ISRCs alone are enough, whatever the tracks are called
        odd = album("o", "Jungle (Original Soundtrack)",
                    [track(f"{s} (Kazoo Rendition)", -9.2, isrc=f"US{i}") for i, s in enumerate(SONGS)])
        self.assertEqual(editions.compare([hi, odd], "Jungle")["excluded"], [])

    def test_same_loudness_but_other_peaks_is_not_the_same_master(self):
        # Rick James "Street Songs": Deluxe and Expanded Edition are equally loud on every track, but the
        # Expanded Edition's peaks are cut lower - it was called "same master" and ranked by track count
        deluxe = album("d", "Album (Deluxe Edition)",
                       [track(s, -4.5, peak=p) for s, p in zip(SONGS, [.97, .88, .86, .66, .88, .97, .88, .90])]
                       + songs(-6.0, names=BONUS))
        expanded = album("e", "Album (Expanded Edition)", [track(s, -4.5, peak=0.82) for s in SONGS])
        box = album("x", "The Complete Albums", [track(s, -4.5, peak=0.82) for s in SONGS]
                    + songs(-6.0, names=[f"Other {i}" for i in range(20)]))
        ranked = editions.compare([deluxe, expanded, box], "Album")["groups"][0]["ranked"]
        self.assertEqual([(v["id"], v["same_as"]) for v in ranked], [("d", None), ("e", None), ("x", 2)])
        self.assertIn("less dynamic than #1", ranked[1]["reasons"][0])
        self.assertIn("Same master as #2", ranked[2]["reasons"][0])

    def test_roon_value_stops_at_the_peak_for_quiet_masters(self):
        # Rockwell "Somebody's Watching Me": Qobuz gain -0.9 dB would be +3.1 dB in Roon, but the peak is at
        # -0.5 dBFS and Roon does not amplify into clipping - it showed +0.0 dB
        quiet = album("q", "Album", [track(s, -0.9, peak=0.94455) for s in SONGS])
        loud = album("l", "Album", [track(s, -6.9 - 0.2 * i, peak=0.988556) for i, s in enumerate(SONGS)],
                     version="Deluxe Edition")
        ranked = {v["id"]: v for v in editions.compare([quiet, loud], "Album")["groups"][0]["ranked"]}
        self.assertEqual(ranked["q"]["roon_track"], 0.5)        # not +3.1
        self.assertEqual(ranked["l"]["roon_track"], -3.6)       # negative values are unchanged: gain + 4
        # album mode (the album plays through): the loudest track sets the value - Roon showed -4.0 dB for
        # the Deluxe Edition and +0.0 dB for the original
        self.assertEqual(ranked["l"]["roon_album"], -4.3)       # loudest track: gain -8.3
        self.assertEqual(ranked["q"]["roon_album"], 0.5)        # +3.1 wanted, the peak allows +0.5

    def test_rerecording_is_ranked_and_flagged(self):
        again = album("n", "Album (Band's Version)", songs(-9.0, 0.4), version="Re-Recorded")
        r = self.result(self.original, again)
        ranked = r["groups"][0]["ranked"]
        self.assertEqual([v["id"] for v in ranked], ["o", "n"])
        self.assertTrue(ranked[1]["rerecorded"])
        self.assertIn("Re-recording", ranked[1]["reasons"][-1])

    def test_no_loudness_data(self):
        silent = album("q", "Album", [track(s, 0, 0) for s in SONGS])
        r = self.result(self.original, self.remaster, silent)
        self.assertEqual([(v["id"], v["excluded_reason"]) for v in r["excluded"]],
                         [("q", "Qobuz provides no loudness data for this edition")])


class DiscoverTests(unittest.TestCase):
    def find(self, fetch):
        client = Client({}, fetch=fetch, pause=0)
        group = [g for g in discover.search(client, "northern lights")
                 if g["artist"] == "The Paper Lanterns"][0]
        seen = []
        albums, sources, truncated = discover.discover(
            client, group["artist"], group["title"], group["artist_id"], group["ids"],
            progress=lambda *a: seen.append(a))
        return sorted(str(a["id"]) for a in albums), sources, seen

    def test_finds_box_set_under_another_name(self):
        ids, sources, seen = self.find(demo.DemoQobuz(delay=0))
        self.assertEqual(ids, [str(i) for i in range(1001, 1014)])
        self.assertEqual(sources["tracks"], 2)                  # 1012 and 1013: found through their songs
        self.assertNotIn("3001", ids)                           # tribute band stays out
        self.assertEqual({s[0] for s in seen}, {"search", "load", "tracks"})

    def test_discography_fills_gaps_of_the_search(self):
        fake = demo.DemoQobuz(delay=0)
        inner = fake.__call__

        def fetch(url, headers=None, data=None, timeout=30):
            raw = inner(url, headers, data, timeout)
            if "catalog/search" in url and "type=albums" in url:
                data_ = json.loads(raw)
                data_["albums"]["items"] = [a for a in data_["albums"]["items"] if a["id"] != "1004"]
                return json.dumps(data_).encode()
            return raw

        ids, sources, _ = self.find(fetch)
        self.assertIn("1004", ids)
        self.assertEqual(sources["discography"], 1)


class ClientTests(unittest.TestCase):
    def test_retries_and_caches(self):
        fake, calls = demo.DemoQobuz(delay=0), []

        def fetch(url, headers=None, data=None, timeout=30):
            calls.append(url)
            if "album/get" in url and sum("album/get" in c for c in calls) == 1:
                raise core.ApiError(503, "busy")
            return fake(url, headers, data, timeout)

        client = Client({}, fetch=fetch, pause=0)
        self.assertEqual(client.album("1001")["id"], "1001")
        n = len(calls)
        client.album("1001")
        self.assertEqual(len(calls), n)

    def test_long_track_lists_are_paged(self):
        items = [dict(track(f"T{i}", -5.0), id=i) for i in range(70)]
        fake = demo.DemoQobuz(delay=0)

        def fetch(url, headers=None, data=None, timeout=30):
            if "album/get" in url:
                off = int(dict(p.split("=") for p in url.split("?")[1].split("&")).get("offset", 0))
                return json.dumps({"id": "9", "title": "Long", "tracks_count": 70,
                                   "tracks": {"total": 70, "items": items[off:off + 50]}}).encode()
            return fake(url, headers, data, timeout)

        client = Client({}, fetch=fetch, pause=0)
        self.assertEqual(len(client.album("9")["tracks"]["items"]), 70)


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.state = server.State(cfg={}, save=lambda cfg: None, fetch=demo.DemoQobuz(delay=0), demo=True)
        self.httpd, self.base = server.serve(self.state)
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def call(self, path, body=None, session=True, host=None):
        headers = {"X-Session": self.state.session} if session else {}
        if host:
            headers["Host"] = host
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base.rstrip("/") + path, data=data, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                raw = resp.read()
                return resp.status, (json.loads(raw) if path.startswith("/api/") else raw.decode())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def test_page_carries_session_and_api_needs_it(self):
        status, page = self.call("/", session=False)
        self.assertEqual(status, 200)
        self.assertIn(self.state.session, page)
        self.assertEqual(self.call("/api/status", session=False)[0], 403)
        self.assertEqual(self.call("/api/status", host="evil.example:80")[0], 403)
        self.assertEqual(self.call("/api/status")[1]["demo"], True)
        status, icon = self.call("/favicon.svg", session=False)
        self.assertEqual(status, 200)
        self.assertIn("<svg", icon)

    def test_search_and_compare(self):
        groups = self.call("/api/search?q=northern%20lights")[1]["groups"]
        group = [g for g in groups if g["artist"] == "The Paper Lanterns"][0]
        self.assertEqual(group["count"], 11)
        status, started = self.call("/api/compare", {"artist": group["artist"], "title": group["title"],
                                                     "artist_id": group["artist_id"], "ids": group["ids"]})
        self.assertEqual(status, 200)
        for _ in range(200):
            job = self.call("/api/job/" + started["job"])[1]
            if job["state"] != "running":
                break
            time.sleep(0.02)
        self.assertEqual(job["state"], "done", job.get("error"))
        result = job["result"]
        self.assertEqual([g["key"] for g in result["groups"]], ["editions"])
        self.assertEqual(len(result["groups"][0]["ranked"]), 8)
        self.assertEqual(result["groups"][0]["best"], "1001")
        self.assertEqual(len(result["excluded"]), 4)
        self.assertEqual([x["id"] for x in result["partials"]], ["1013"])

    def test_report_file_lists_what_was_offered(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            self.state.report_dir = tmp
            started = self.call("/api/compare", {"artist": "The Paper Lanterns", "title": "Northern Lights",
                                                 "artist_id": 1, "ids": ["1001"]})[1]
            for _ in range(200):
                job = self.call("/api/job/" + started["job"])[1]
                if job["state"] != "running":
                    break
                time.sleep(0.02)
            self.assertEqual(job["state"], "done", job.get("error"))
            self.assertGreater(job["result"]["requests"], 10)
            self.assertIn("load", job["result"]["timing"])
            report = json.loads((Path(tmp) / "The Paper Lanterns - Northern Lights.json").read_text("utf-8"))
            replay = editions.compare(report["albums"])                 # a report can be replayed
            self.assertEqual([v["id"] for v in replay["groups"][0]["ranked"]],
                             [v["id"] for v in job["result"]["groups"][0]["ranked"]])
            self.assertIn("album/get", report["requests"])
            offered = {o["id"]: o for o in report["offered"]}
            self.assertTrue(offered["1004"]["taken"])
            self.assertEqual(offered["1012"]["source"], "tracks")       # box set, found through its songs
            self.assertTrue(offered["1012"]["taken"])
            self.assertFalse(offered["1020"]["taken"])                  # another album of the artist
            self.assertNotIn("3001", {o["id"] for o in report["offered"] if o["taken"]})

    def test_report_notes_availability_and_explicit_marks(self):
        # not read by the comparison; written down to see whether such editions turn up at all
        import tempfile
        from pathlib import Path
        one = album("9", "X", [dict(track("One", -8.0), streamable=False, parental_warning=True), track("Two", -8.0)])
        one.update(streamable=True, purchasable=False, parental_warning=True)
        with tempfile.TemporaryDirectory() as tmp:
            self.state.report_dir = tmp
            self.state._report({"artist": "A", "title": "X"}, {}, [], [one, album("10", "X", [track("One", -8.0)])], {})
            first, second = json.loads((Path(tmp) / "A - X.json").read_text("utf-8"))["albums"]
            self.assertEqual((first["streamable"], first["purchasable"], first["parental_warning"]), (True, False, True))
            self.assertEqual([(t["streamable"], t["parental_warning"]) for t in first["tracks"]["items"]],
                             [(False, True), (None, None)])
            self.assertEqual((second["streamable"], second["purchasable"], second["parental_warning"]), (None, None, None))
            self.assertEqual(editions.compare([first, second])["found"], 2)          # still replays

    def test_expired_token_is_reported_as_login_needed(self):
        def fetch(url, headers=None, data=None, timeout=30):
            if "play.qobuz.com" in url:
                return demo.DemoQobuz(delay=0)(url, headers, data, timeout)
            raise core.ApiError(401, "User authentication is required")

        self.state.client.fetch = fetch
        status, body = self.call("/api/search?q=anything")
        self.assertEqual(status, 401)
        self.assertIn("token", body["error"])

    def test_status_says_when_a_restart_is_needed(self):
        self.assertFalse(self.call("/api/status")[1]["stale"])
        self.state.started = 0                                  # as if the files were replaced after the start
        self.assertTrue(self.call("/api/status")[1]["stale"])

    def test_open_only_accepts_qobuz_links(self):
        self.assertEqual(self.call("/api/open", {"url": "https://example.com/"})[0], 400)

    def test_library_over_http(self):
        self.state.library_pause, self.state.library_rate = 0, 0
        status, lib = self.call("/api/library")
        self.assertEqual(status, 200)
        self.assertEqual(len(lib["albums"]), 6)
        self.assertEqual(self.call("/api/library/check", {"ids": [str(n) for n in range(30)]})[0], 400)
        status, started = self.call("/api/library/check", {"ids": ["1002", "2002"]})
        self.assertEqual(status, 200)
        for _ in range(400):
            job = self.call("/api/job/" + started["job"])[1]
            if job["state"] != "running":
                break
            time.sleep(0.02)
        self.assertEqual((job["state"], job["kind"], job["done"]), ("done", "library", 2))
        self.assertEqual([r["check"]["kind"] for r in job["results"]], ["master", "resolution"])
        checked = {a["id"]: a["check"] for a in self.call("/api/library")[1]["albums"]}
        self.assertEqual(checked["1002"]["best"]["id"], "1001")
        self.assertIsNone(checked["1030"])


def throttling(after, endpoint="catalog/search", headers=None):
    """Demo catalogue that answers 429 once `after` requests to the endpoint went through."""
    fake, seen = demo.DemoQobuz(delay=0), []

    def fetch(url, headers_=None, data=None, timeout=30):
        if endpoint in url:
            seen.append(url)
            if len(seen) > after:
                raise core.ApiError(429, "Too Many Requests", headers)
        return fake(url, headers_, data, timeout)

    fetch.seen = seen
    return fetch


class RequestLogTests(unittest.TestCase):
    def test_throttled_requests_are_counted_and_retried(self):
        fake, state = demo.DemoQobuz(delay=0), {"n": 0}

        def fetch(url, headers=None, data=None, timeout=30):
            if "catalog/search" in url:
                state["n"] += 1
                if state["n"] == 1:
                    raise core.ApiError(429, "Too Many Requests", {"Retry-After": "0", "X-RateLimit-Limit": "60"})
            return fake(url, headers, data, timeout)

        client = Client({"app_id": "1"}, fetch=fetch, pause=0)
        mark = client.log.mark()
        self.assertTrue(client.find_albums("northern lights"))
        traffic = client.log.since(mark)
        self.assertEqual(traffic["throttled"], 1)
        self.assertEqual(traffic["throttled_endpoints"], {"catalog/search": 1})
        self.assertEqual(traffic["retries"], 1)
        self.assertEqual(traffic["status"]["429"], 1)
        self.assertGreaterEqual(traffic["status"]["200"], 1)
        self.assertEqual(traffic["events"][0]["endpoint"], "catalog/search")
        self.assertEqual(traffic["events"][0]["retry_after"], "0")
        self.assertEqual(traffic["rate_headers"]["x-ratelimit-limit"], "60")
        self.assertGreaterEqual(traffic["peak_per_second"], 2)
        self.assertEqual(client.log.since(client.log.mark())["requests"], 0)      # a mark starts from zero

    def test_strict_mode_sends_nothing_after_the_first_throttled_request(self):
        fetch = throttling(after=0)
        client = Client({"app_id": "1"}, fetch=fetch, pause=0)
        client.strict = True
        with self.assertRaises(core.ApiError):
            client.find_albums("northern lights")
        self.assertTrue(client.halted)
        self.assertEqual(len(fetch.seen), 1)                                       # no retry
        with self.assertRaises(core.ApiError):
            client.album("1001")                                                   # not even other endpoints
        self.assertEqual(client.log.since({**client.log.mark(), "total": 0, "at": 0})["requests"], 1)


    def test_rate_limit_spaces_the_requests(self):
        client = Client({"app_id": "1"}, fetch=demo.DemoQobuz(delay=0), pause=0)
        client.rate = 20
        mark, started = client.log.mark(), time.monotonic()
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(lambda i: client.call("album/get", album_id=i), ["1001", "1002", "1003", "1004"] * 5))
        self.assertGreaterEqual(time.monotonic() - started, 19 / 20 - 0.05)     # 20 requests, 20 per second
        traffic = client.log.since(mark)
        self.assertEqual(traffic["requests"], 20)
        self.assertLessEqual(traffic["peak_per_second"], 20)
        client.rate, mark = 4, client.log.mark()
        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(lambda i: client.call("album/get", album_id=i), ["1001", "1002", "1003", "1004"] * 2 + ["1001"]))
        self.assertEqual(client.log.since(mark)["peak_per_second"], 4)          # 9 requests, never 5 in a second
        client.rate = None
        started = time.monotonic()
        client.call("album/get", album_id="1001")
        self.assertLess(time.monotonic() - started, 0.5)


class TimelineTests(unittest.TestCase):
    QUERY = {"artist": "The Paper Lanterns", "title": "Northern Lights", "artist_id": 1, "ids": ["1001"]}

    def make(self, **kw):
        return server.State(cfg={}, save=lambda cfg: None, fetch=demo.DemoQobuz(delay=0), demo=kw.pop("demo", True), **kw)

    def test_every_comparison_lands_in_the_timeline(self):
        state = self.make()
        self.assertEqual(state.timeline()["albums"], [])
        state._compare(dict(self.QUERY), lambda *a: None, time.time())
        (entry,) = state.timeline()["albums"]
        self.assertEqual((entry["artist"], entry["album"], entry["year"]), ("The Paper Lanterns", "Northern Lights", 1978))
        self.assertEqual((entry["best"]["id"], entry["best"]["dynamics"], entry["editions"]), ("1001", 13.4, 8))
        self.assertEqual(entry["calc"], history.CALC)
        self.assertLess(entry["lowest"], 8)
        self.assertEqual(entry["query"]["ids"], ["1001"])               # a click on the point reopens the comparison
        state._compare(dict(self.QUERY), lambda *a: None, time.time())
        self.assertEqual(len(state.timeline()["albums"]), 1)            # compared twice, shown once

    def test_demo_albums_of_the_decades_each_give_one_point(self):
        # the demo catalogue's single-edition albums: none is taken for an edition of another
        state = self.make()
        for one, title, artist, year, dynamics, bits, rate in demo.DECADES:
            query = {"artist": demo.ARTISTS[artist], "title": title, "artist_id": artist, "ids": [one]}
            state._compare(query, lambda *a: None, time.time())
        got = {e["album"]: (e["year"], e["best"]["id"], e["editions"]) for e in state.timeline()["albums"]}
        self.assertEqual(got, {title: (year, one, 1) for one, title, artist, year, *_ in demo.DECADES})
        for e in state.timeline()["albums"]:
            want = next(d[4] for d in demo.DECADES if d[1] == e["album"])
            self.assertAlmostEqual(e["best"]["dynamics"], want, delta=0.15)

    def test_same_best_edition_under_two_names_is_one_album(self):
        store = history.Store()
        base = {"artist": "A", "album": "Thriller", "year": 1982, "cover": "", "lowest": 9.0, "editions": 3,
                "best": {"id": "7", "label": "Thriller 25", "format": "24/44.1", "bits": 24, "dynamics": 9.6}}
        store.add(dict(base, key="a|thriller 25", when="2026-11-24 10:00:00", album="Thriller 25"))
        store.add(dict(base, key="a|thriller", when="2026-11-25 10:00:00"))
        store.add(dict(base, key="a|thriller", when="2026-11-23 10:00:00", year=1900))     # older: not taken
        self.assertEqual([(e["album"], e["year"]) for e in store.albums()], [("Thriller", 1982)])

    def test_box_set_compared_with_itself_is_left_out(self):
        ed = {"id": "1", "label": "The Ten Year War", "format": "24/96", "bits": 24, "year": "2017", "dynamics": 13.3,
              "total": 66, "assessment": {"label": "Very dynamic", "level": 6}}
        result = {"album": {"title": "The Ten Year War", "artist": "Black Sabbath"},
                  "groups": [{"best": "1", "ranked": [], "unranked": [ed]}]}
        self.assertIsNone(history.record(result))
        self.assertEqual(history.record(dict(result, groups=[{"best": "1", "ranked": [], "unranked": [dict(ed, total=9)]}]))["year"], 2017)
        self.assertIsNone(history.record({"groups": []}))

    def test_earlier_reports_are_read_in_and_kept(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            first = self.make(demo=False, report_dir=tmp, history_path=Path(tmp) / "h1.json", library_path=Path(tmp) / "l.json")
            first._compare(dict(self.QUERY), lambda *a: None, time.time())
            (Path(tmp) / "_library run x.json").write_text("{}", encoding="utf-8")         # not a comparison
            fresh = self.make(demo=False, report_dir=tmp, history_path=Path(tmp) / "h2.json", library_path=Path(tmp) / "l.json")
            self.assertEqual([e["best"]["id"] for e in fresh.timeline()["albums"]], ["1001"])   # from the report
            again = self.make(demo=False, history_path=Path(tmp) / "h2.json", library_path=Path(tmp) / "l.json")
            self.assertEqual(len(again.timeline()["albums"]), 1)                                # from its own file


    def test_a_value_of_an_earlier_kind_is_replaced_from_the_report(self):
        # up to 0.7.2 the value was a plain mean. Such an entry carries no "calc"; it gives way to
        # the replay of its report although the entry was written a moment after the report
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            first = self.make(demo=False, report_dir=tmp, history_path=Path(tmp) / "h.json", library_path=Path(tmp) / "l.json")
            first._compare(dict(self.QUERY), lambda *a: None, time.time())
            file = Path(tmp) / "h.json"
            data = json.loads(file.read_text(encoding="utf-8"))
            (key, entry), = data["albums"].items()
            del entry["calc"]
            entry["when"], entry["best"]["dynamics"] = "2099-01-01 00:00:00", 99.0
            file.write_text(json.dumps(data), encoding="utf-8")
            fresh = self.make(demo=False, report_dir=tmp, history_path=file, library_path=Path(tmp) / "l.json")
            self.assertEqual([e["best"]["dynamics"] for e in fresh.timeline()["albums"]], [13.4])
            # entries of the same kind: the later comparison stays, as before
            store = history.Store()
            newer, older = dict(entry, calc=history.CALC, when="2026-02-02 10:00:00"), dict(entry, calc=history.CALC, when="2026-01-01 10:00:00")
            self.assertTrue(store.add(newer))
            self.assertFalse(store.add(older))


class PlaylistTests(unittest.TestCase):
    def make(self, fetch=None, **kw):
        state = server.State(cfg={}, save=lambda cfg: None, fetch=fetch or demo.DemoQobuz(delay=0),
                             demo=kw.pop("demo", True), **kw)
        state.library_pause, state.library_rate = 0, 0
        return state

    def wait(self, state, job):
        for _ in range(900):
            if state.job(job)["state"] != "running":
                break
            time.sleep(0.02)
        return state.job(job)

    def run_check(self, state, playlist, ids=None):
        return self.wait(state, state.playlist_check(dict({"id": playlist}, **({"ids": ids} if ids else {})))["job"])

    def tracks(self, state, playlist="501"):
        return {(t["title"], t["album"]["id"]): t["check"] for t in state.playlist(playlist)["tracks"]}

    def test_playlists_are_listed_and_opened(self):
        state = self.make()
        got = state.playlists()
        self.assertTrue(got["available"])
        self.assertEqual([(p["id"], p["name"], p["tracks"], p["read"]) for p in got["playlists"]],
                         [("501", "Late Night Drive", 12, False), ("502", "Sunday Morning", 6, False), ("503", "Workout", 8, False)])
        self.assertEqual(got["playlists"][0]["updated"], "2026-11-22")
        self.assertEqual((got["limit"], got["run"], got["busy"]), (25, None, False))
        opened = state.playlist("501")
        self.assertEqual((opened["playlist"]["albums"], opened["playlist"]["todo_albums"]), (9, 9))
        self.assertEqual(opened["playlist"]["summary"]["todo"], 12)
        self.assertEqual(opened["todo"][:2], ["1002", "2002"])                  # in the order of the playlist
        self.assertTrue(all(t["check"] is None for t in opened["tracks"]))
        first = opened["tracks"][0]
        self.assertEqual((first["title"], first["artist"]), ("Harbour Lights (2009 Remaster)", "The Paper Lanterns"))
        self.assertEqual((first["album"]["label"], first["album"]["format"]), ("Northern Lights (Remastered 2009)", "16/44.1"))
        self.assertTrue(state.playlists()["playlists"][0]["read"])               # the list knows it now
        with self.assertRaises(ValueError):
            state.playlist("999")

    def test_every_kind_of_result_per_track(self):
        state = self.make()
        before = state.requests
        job = self.run_check(state, "501")
        self.assertEqual((job["state"], job["done"], job["total"]), ("done", 9, 9), job.get("error"))
        # nine releases, four albums: one comparison answers for every edition of an album
        self.assertEqual(sum(1 for r in job["results"] if r["check"]["requests"]), 4)
        compared = sum(r["check"]["requests"] for r in job["results"])
        # on top of the comparisons: reading the list and the tracks, and one search per album
        self.assertTrue(compared < state.requests - before <= compared + 2 + 2 * 4, (compared, state.requests - before))
        got = self.tracks(state)
        up = got[("Harbour Lights (2009 Remaster)", "1002")]
        self.assertEqual((up["kind"], up["best"]["id"], up["same_master"]), ("master", "1001", False))
        # the track's own values, not the album's (album: 9.4 against 13.4 dB)
        self.assertEqual((up["mine"]["dynamics"], up["best"]["dynamics"], up["gain"]), (9.7, 13.4, 3.7))
        self.assertEqual((up["mine"]["level"], up["best"]["verdict"]), (4, "Very dynamic"))
        self.assertEqual((up["origin"], up["query"]["title"]), ("playlist", "Northern Lights"))
        res = got[("Low Winter Sun", "2002")]
        self.assertEqual((res["kind"], res["same_master"]), ("resolution", True))
        self.assertEqual(res["best"]["id"], "2001")                       # the edition of the same name, not the deluxe
        best = got[("Nets", "1020")]
        self.assertEqual((best["kind"], best["editions"], best["mine"]["dynamics"]), ("best", 2, 11.9))
        only = got[("Glasshouse", "1030")]
        self.assertEqual((only["kind"], only["only"], only["mine"]["dynamics"]), ("best", True, 10.3))
        self.assertIn("Bonus track", got[("Night Mail", "1007")]["reason"])
        self.assertEqual(got[("Last Ferry Home (Live at the Orpheum)", "1008")]["reason"], "Live recording")
        self.assertEqual(got[("Night Mail", "1011")]["kind"], "other")           # from a single
        hires = got[("Low Tide (2011 Remaster)", "1021")]                        # hi-res, but the worse master
        self.assertEqual((hires["kind"], hires["best"]["id"], hires["best"]["format"]), ("master", "1020", "16/44.1"))
        state_ = state.playlist("501")["playlist"]
        self.assertEqual(state_["summary"], {"master": 5, "resolution": 2, "best": 2, "other": 3, "todo": 0})
        self.assertEqual(state_["todo_albums"], 0)
        # every comparison is a point in the timeline, as in the library
        self.assertEqual(len(state.timeline()["albums"]), 4)

    def test_tracks_with_one_result_over_all_playlists(self):
        # the tiles count over all playlists, the list below them shows one: this says where
        state = self.make()
        self.assertEqual(state.playlist_found("master")["groups"], [])          # nothing read yet
        self.run_check(state, "501")
        state.playlist("502")
        before = state.requests
        got = state.playlist_found("master")
        self.assertEqual(state.requests, before)                                # from what is stored
        self.assertEqual([(g["playlist"]["name"], len(g["tracks"])) for g in got["groups"]],
                         [("Late Night Drive", 5), ("Sunday Morning", 3)])
        self.assertEqual(got["tracks"], 8)
        self.assertEqual({t["check"]["kind"] for g in got["groups"] for t in g["tracks"]}, {"master"})
        counted = sum(p["summary"]["master"] for p in state.playlists()["playlists"] if p["read"])
        self.assertEqual(counted, got["tracks"])                                # the number in the tile
        res = state.playlist_found("resolution")
        self.assertEqual([(g["playlist"]["id"], [t["title"] for t in g["tracks"]]) for g in res["groups"]],
                         [("501", ["Low Winter Sun", "Tide Tables"])])
        with self.assertRaises(ValueError):
            state.playlist_found("everything")

    def test_compared_albums_are_not_asked_again(self):
        state = self.make()
        self.run_check(state, "501")
        before = state.requests
        other = state.playlist("502")                                           # reading its tracks: one request
        self.assertEqual(state.requests - before, 1)
        self.assertEqual((other["todo"], other["playlist"]["summary"]["todo"]), ([], 0))
        self.assertEqual({t["check"]["kind"] for t in other["tracks"]}, {"master", "best", "other"})
        with self.assertRaises(ValueError):
            state.playlist_check({"id": "502"})                                 # nothing left to compare
        state.playlist("502")
        self.assertEqual(state.requests - before, 1)                            # the track list is kept
        # checking again asks again - once per album, even when two of its editions are named
        job = self.run_check(state, "501", ["1002", "1007", "2002"])
        self.assertEqual([bool(r["check"]["requests"]) for r in job["results"]], [True, False, True])
        self.assertGreater(state.requests - before, 40)
        with self.assertRaises(ValueError):
            state.playlist_check({"id": "501", "ids": ["4711"]})                # not in the playlist

    def test_search_and_library_comparisons_count_too(self):
        state = self.make()
        state._compare({"artist": "The Paper Lanterns", "title": "Northern Lights", "artist_id": 1, "ids": ["1001"]},
                       lambda *a: None, time.time())
        lib = state.library_check({"ids": ["2002"]})["job"]
        self.assertEqual(self.wait(state, lib)["state"], "done")
        opened = state.playlist("501")
        self.assertEqual(opened["todo"], ["1020", "1030", "1021"])               # the other six releases are known
        got = {(t["title"], t["album"]["id"]): t["check"] for t in opened["tracks"]}
        self.assertEqual((got[("Harbour Lights (2009 Remaster)", "1002")]["origin"], got[("Low Winter Sun", "2002")]["origin"]),
                         ("search", "library"))
        job = self.run_check(state, "501")
        self.assertEqual((job["done"], job["total"]), (3, 3))
        self.assertEqual([bool(r["check"]["requests"]) for r in job["results"]], [True, True, False])
        # a library run and a playlist run do not run side by side, and neither is taken for the other
        self.assertIsNone(state.library()["run"])
        self.assertIsNone(state.playlists()["run"])

    def test_results_and_track_lists_are_kept_between_sessions(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            paths = dict(library_path=Path(tmp) / "library.json", history_path=Path(tmp) / "history.json")
            first = self.make(demo=False, **paths)
            self.run_check(first, "501")
            self.assertTrue((Path(tmp) / "compared.json").exists() and (Path(tmp) / "playlists.json").exists())
            again = self.make(demo=False, **paths)
            again.client.app_id()
            before = again.requests
            listed = again.playlists()["playlists"][0]                          # one request for the list ...
            self.assertEqual((listed["read"], listed["summary"]["master"], listed["todo_albums"]), (True, 5, 0))
            self.assertEqual(again.playlist("501")["playlist"]["summary"]["todo"], 0)
            self.assertEqual(again.requests - before, 1)                        # ... and none for tracks or albums
            # a playlist that changed on the service is read again
            kept = json.loads((Path(tmp) / "playlists.json").read_text("utf-8"))
            kept["lists"]["501"]["stamp"] = "earlier"
            (Path(tmp) / "playlists.json").write_text(json.dumps(kept), encoding="utf-8")
            third = self.make(demo=False, **paths)
            self.assertFalse(third.playlists()["playlists"][0]["read"])

    def test_earlier_reports_need_no_new_requests(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            first = self.make(demo=False, report_dir=Path(tmp) / "debug", library_path=Path(tmp) / "a" / "library.json",
                              history_path=Path(tmp) / "a" / "history.json")
            first._compare({"artist": "The Paper Lanterns", "title": "Northern Lights", "artist_id": 1, "ids": ["1001"]},
                           lambda *a: None, time.time())
            # another profile, the same report folder: the comparison is known from its report
            fresh = self.make(demo=False, report_dir=Path(tmp) / "debug", library_path=Path(tmp) / "b" / "library.json",
                              history_path=Path(tmp) / "b" / "history.json")
            got = self.tracks(fresh)
            up = got[("Harbour Lights (2009 Remaster)", "1002")]
            self.assertEqual((up["kind"], up["gain"], up["origin"]), ("master", 3.7, "report"))
            self.assertIsNone(got[("Nets", "1020")])                            # no report for this album
            note = json.loads((Path(tmp) / "debug" / "_playlists read.json").read_text("utf-8"))
            self.assertEqual(note["lists"]["count"], 3)
            self.assertEqual((note["tracks"]["501"]["listed"], note["tracks"]["501"]["read"]), (12, 12))
            self.assertIn("album", note["tracks"]["501"]["item_keys"])
            self.assertNotIn("Late Night Drive", json.dumps(note))              # names of fields, no content

    def test_a_report_only_replaces_what_an_earlier_version_ranked(self):
        store = playlists.Compared()
        live = {"key": "a|x", "when": "2026-12-02 10:00:05", "origin": "library", "requests": 30, "made": "0.8.0",
                "editions": {"1": {"id": "1"}}, "asked": ["1"], "order": [], "tracks": []}
        replay = dict(live, when="2026-12-02 10:00:04", origin="report", requests=None, made="0.8.1")
        self.assertTrue(store.add(live))
        self.assertTrue(store.add(replay))                                       # ranked by other rules: replaced ...
        self.assertEqual((store.find("1")["made"], store.find("1")["origin"], store.find("1")["requests"]),
                         ("0.8.1", "library", 30))                               # ... but still the library's check
        self.assertFalse(store.add(dict(replay, editions={})))                   # the same version: nothing new
        self.assertTrue(store.add(dict(live, when="2026-12-03 09:00:00", origin="playlist")))
        self.assertEqual(store.find("1")["origin"], "playlist")
        self.assertIsNone(store.find("2"))

    def test_practically_tied_masters_are_ranked_by_resolution(self):
        # measured: "When We All Fall Asleep" in 16/44.1 stood before the 24/44.1 edition for 0.15 dB
        names = SONGS[:4]
        def ed(one, gains, bits=16, rate=44.1, extra=()):
            return album(one, "X", [track(n, g) for n, g in zip(names, gains)] + list(extra), bits, rate)
        cd = ed("cd", [-8.0, -8.4, -7.9, -8.3])                                 # 0.15 dB more dynamic on average ...
        hires = ed("hi", [-8.3, -8.2, -8.4, -8.3], 24, 44.1)                    # ... but another master, in 24 bit
        res = editions.compare([cd, hires], "X")["groups"][0]
        self.assertEqual([(v["id"], v["same_as"]) for v in res["ranked"]], [("hi", None), ("cd", None)])
        self.assertIn("practically tied (0.15 dB apart). The higher resolution ranks first.", res["verdict"])
        self.assertIn("ranked first for its higher resolution", res["ranked"][0]["reasons"][0])
        self.assertEqual(res["ranked"][1]["reasons"][0],
                         "0.15 dB more dynamic than #1 - practically tied, and #1 has the higher resolution.")
        # half a dB or more is a difference: the more dynamic master leads, whatever its resolution
        clear = ed("cd", [-7.5, -7.9, -7.4, -7.8])
        res = editions.compare([clear, hires], "X")["groups"][0]
        self.assertEqual([v["id"] for v in res["ranked"]], ["cd", "hi"])
        self.assertIn("has the widest dynamics", res["verdict"])
        # tied in the same resolution: the more dynamic one, not the one with more tracks
        long = ed("long", [-8.3, -8.2, -8.4, -8.3], extra=[track(f"Bonus {c}", -8.0) for c in "KLM"])
        res = editions.compare([cd, long], "X")["groups"][0]
        self.assertEqual([v["id"] for v in res["ranked"]], ["cd", "long"])
        self.assertIn("Let your ears decide.", res["verdict"])
        # a band reaches less than half a dB below its best: the third one is no part of it
        mid = ed("mid", [-8.4, -8.5, -8.3, -8.6], 24, 44.1)                     # 0.3 dB below cd
        low = ed("low", [-8.6, -8.9, -8.7, -8.8], 24, 96)                       # 0.6 dB below cd, 0.3 below mid
        res = editions.compare([cd, mid, low], "X")["groups"][0]
        self.assertEqual([v["id"] for v in res["ranked"]], ["mid", "cd", "low"])
        # only first place is shared: further down the more dynamic master stays ahead
        top = ed("top", [-6.0, -6.4, -5.9, -6.3])
        res = editions.compare([top, cd, mid], "X")["groups"][0]
        self.assertEqual([v["id"] for v in res["ranked"]], ["top", "cd", "mid"])
        self.assertIn("less dynamic than #1", res["ranked"][2]["reasons"][0])
        # a re-recording is another performance: its resolution does not put it before the original
        again = album("tv", "X (Taylor's Version)", [track(n, g) for n, g in zip(names, [-8.2, -8.4, -8.3, -8.4])], 24, 48)
        res = editions.compare([cd, hires, again], "X")["groups"][0]
        self.assertEqual([(v["id"], v["rerecorded"]) for v in res["ranked"]], [("hi", False), ("cd", False), ("tv", True)])
        res = editions.compare([cd, again], "X")["groups"][0]
        self.assertEqual([v["id"] for v in res["ranked"]], ["cd", "tv"])
        self.assertIn("Let your ears decide.", res["verdict"])
        # the library and the playlists follow: the 16-bit edition is no longer "the best"
        from dynamicswar import library
        got = library.outcome(editions.compare([cd, hires], "X"), "cd")
        self.assertEqual((got["kind"], got["best"]["id"], got["same_master"], got["gain"]), ("resolution", "hi", False, -0.2))

    def test_album_of_the_same_name_by_someone_else_is_not_the_album(self):
        # measured: "Greatest Hits" by Queen Ekanem (12 tracks) stood for Queen's (17 tracks), and
        # Queen's own release was "not this album"; the same with "Please Please Me" on ukulele
        mine = album("1", "Greatest Hits", songs(-8.0))
        other = dict(album("2", "Greatest Hits", [track(f"Other {c}", -9.0) for c in "ABCD"]),
                     artist={"name": "Band Ekanem", "id": 2})
        self.assertEqual(editions.compare([mine, other], "Greatest Hits")["album"]["artist"], "Band Ekanem")   # by size alone
        for asked in ("Band", "The Band", "band"):
            res = editions.compare([mine, other], "Greatest Hits", artist=asked)
            self.assertEqual((res["album"]["artist"], res["album"]["tracks"]), ("Band", 8))
            self.assertEqual([(v["id"], v["excluded_reason"][:14]) for v in res["excluded"]], [("2", "Not this album")])
        # nobody of that name among the releases: as before, rather than no album at all
        self.assertEqual(editions.compare([mine, other], "Greatest Hits", artist="Someone")["album"]["artist"], "Band Ekanem")
        rec = playlists.record(editions.compare([mine, other], "Greatest Hits", artist="Band"), {"title": "Greatest Hits", "ids": ["1"]})
        got = playlists.outcome(rec, "1", {"id": None, "isrc": None, "key": "song a"})
        self.assertEqual((got["kind"], got["only"]), ("best", True))

    def test_alternate_take_on_a_lone_edition_still_has_its_value(self):
        # "Rock with You (Single Version)" on the only edition of "Off The Wall" was shown without a value
        one = album("9", "X", [track("Song A", -8.0, 1.0), track("Song B", -6.0, 1.0, version="Single Version"),
                               track("Song C", -8.0, 1.0)])
        rec = playlists.record(editions.compare([one], "X"), {"title": "X", "ids": ["9"]})
        got = playlists.outcome(rec, "9", {"id": None, "isrc": None, "key": "song b"})
        self.assertEqual((got["kind"], got["only"], got["mine"]["dynamics"]), ("best", True, 12.0))

    def test_single_without_another_edition_is_the_only_edition(self):
        # measured on the first real playlists: 8 of 25 releases were singles that belong to no album
        def check(release_type, title="Lighthouse"):
            one = album("9", title, [dict(track(title, -8.0, 0.9), id=901)], release_type=release_type)
            rec = playlists.record(editions.compare([one], title), {"title": title, "ids": ["9"]})
            return playlists.outcome(rec, "9", {"id": "901", "isrc": None, "key": core.split_title(title)[0]})
        single = check("single")
        self.assertEqual((single["kind"], single["only"]), ("best", True))
        self.assertAlmostEqual(single["mine"]["dynamics"], 9.1, places=1)      # the track's own value is shown
        self.assertEqual(single["mine"]["verdict"], "Moderately compressed")
        self.assertEqual(check("album")["only"], True)
        box = check("compilation")                                              # here an album behind it is likely
        self.assertEqual(box["kind"], "other")
        self.assertIn("compilation or box set", box["reason"])

    def test_report_of_a_run_lists_every_track_with_its_result(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            state = self.make(demo=False, report_dir=Path(tmp) / "debug", library_path=Path(tmp) / "library.json",
                              history_path=Path(tmp) / "history.json")
            self.run_check(state, "501")
            (file,) = (Path(tmp) / "debug").glob("_playlist run *.json")
            report = json.loads(file.read_text("utf-8"))
            self.assertEqual((report["playlist"]["id"], report["checked"], len(report["tracks"])), ("501", 4, 12))
            rows = {(t["title"], t["album_id"]): t for t in report["tracks"]}
            up = rows[("Harbour Lights (2009 Remaster)", "1002")]
            self.assertEqual((up["kind"], up["dynamics"], up["best_id"], up["best_dynamics"], up["gain"]),
                             ("master", 9.7, "1001", 13.4, 3.7))
            self.assertEqual((up["album"], up["format"], up["best_format"]), ("Northern Lights (Remastered 2009)", "16/44.1", "16/44.1"))
            self.assertEqual(rows[("Last Ferry Home (Live at the Orpheum)", "1008")]["reason"], "Live recording")
            self.assertTrue(rows[("Glasshouse", "1030")]["only"])
            self.assertNotIn("user_auth_token", file.read_text("utf-8"))

    def test_long_playlists_are_read_page_by_page(self):
        inner = demo.DemoQobuz(delay=0)

        def capped(url, headers=None, data=None, timeout=30):      # the server returns five per page, whatever is asked
            if "playlist/get?" in url:
                url = url.replace("limit=100", "limit=5")
            return inner(url, headers, data, timeout)
        state = self.make(fetch=capped)
        state.client.app_id()
        before = state.requests
        self.assertEqual(len(state.playlist("501")["tracks"]), 12)
        self.assertEqual(state.requests - before, 1 + 3)                        # the list, then three pages of tracks

    def test_failed_album_is_not_asked_again_by_itself(self):
        inner, broken = demo.DemoQobuz(delay=0), {"on": True}

        def fetch(url, headers=None, data=None, timeout=30):
            if broken["on"] and "catalog/search" in url and "Glasshouse" in url:
                raise core.ApiError(400, "Bad request")
            return inner(url, headers, data, timeout)
        state = self.make(fetch=fetch)
        job = self.run_check(state, "501")
        self.assertEqual(job["state"], "done")
        failed = self.tracks(state)[("Glasshouse", "1030")]
        self.assertEqual((failed["kind"], failed["failed"]), ("other", True))
        self.assertIn("400", failed["reason"])
        self.assertEqual(state.playlist("501")["todo"], [])                     # not queued again by itself ...
        broken["on"] = False
        self.run_check(state, "501", ["1030"])                                  # ... but "check again" works
        self.assertEqual(self.tracks(state)[("Glasshouse", "1030")]["kind"], "best")

    def test_release_the_service_no_longer_returns(self):
        inner = demo.DemoQobuz(delay=0)

        def fetch(url, headers=None, data=None, timeout=30):
            if "album_id=1030" in url:
                raise core.ApiError(404, "No result matching given argument")
            return inner(url, headers, data, timeout)
        state = self.make(fetch=fetch)
        self.run_check(state, "501")
        gone = self.tracks(state)[("Glasshouse", "1030")]
        self.assertEqual(gone["kind"], "other")
        self.assertIn("did not return this release", gone["reason"])
        self.assertEqual(state.playlist("501")["todo"], [])                     # compared: it is not asked for forever


class LibraryTests(unittest.TestCase):
    def make(self, fetch=None, **kw):
        state = server.State(cfg={}, save=lambda cfg: None, fetch=fetch or demo.DemoQobuz(delay=0),
                             demo=kw.pop("demo", True), **kw)
        state.library_pause, state.library_rate = 0, 0
        return state

    def run_check(self, state, ids):
        job = state.library_check({"ids": ids})["job"]
        for _ in range(600):
            if state.job(job)["state"] != "running":
                break
            time.sleep(0.02)
        return state.job(job)

    def test_favourites_are_listed_unchecked(self):
        lib = self.make().library()
        self.assertEqual([a["id"] for a in lib["albums"]], demo.FAVOURITES)
        self.assertEqual(lib["albums"][0]["label"], "Northern Lights (Remastered 2009)")
        self.assertEqual(lib["albums"][0]["title"], "Northern Lights")
        self.assertTrue(all(a["check"] is None for a in lib["albums"]))
        self.assertEqual((lib["limit"], lib["paused"], lib["run"]), (25, 0, None))
        state = self.make()
        self.assertEqual((state.status()["connected"], state.status()["throttled"]), (True, 0))

    def test_every_kind_of_result(self):
        state = self.make()
        job = self.run_check(state, demo.FAVOURITES)
        self.assertEqual(job["state"], "done", job.get("error"))
        got = {r["id"]: r["check"] for r in job["results"]}
        self.assertEqual(got["1002"]["kind"], "master")                 # the original is 4 dB more dynamic
        self.assertEqual(got["1002"]["best"]["id"], "1001")
        self.assertEqual(got["1002"]["gain"], 4.0)
        self.assertFalse(got["1002"]["same_master"])
        self.assertEqual(got["1007"]["kind"], "master")
        self.assertEqual(got["2002"]["kind"], "resolution")             # same master in 24 bit
        self.assertTrue(got["2002"]["same_master"])
        self.assertEqual(got["2002"]["best"]["format"], "24/44.1")
        self.assertEqual(got["2002"]["best"]["id"], "2001")              # the same edition in 24 bit ...
        self.assertEqual((got["2002"]["also"]["id"], got["2002"]["also"]["more_tracks"]), ("2003", 3))   # ... then more
        self.assertEqual(got["1020"]["kind"], "best")
        self.assertEqual(got["1020"]["editions"], 2)
        self.assertTrue(got["1030"]["only"])
        self.assertEqual((got["1008"]["kind"], got["1008"]["reason"]), ("other", "Live recording"))
        self.assertEqual(got["1002"]["query"]["title"], "Northern Lights")   # what Compare reopens
        checked = {a["id"]: a["check"] for a in state.library()["albums"]}
        self.assertEqual(checked["1002"]["kind"], "master")
        state.library_forget({"ids": ["1002"]})
        self.assertIsNone({a["id"]: a["check"] for a in state.library()["albums"]}["1002"])

    def test_upgrade_of_the_same_edition_comes_before_more_content(self):
        from dynamicswar import library

        def ed(rank, label, bits, rate, total, same_as=None, dyn=9.0):
            return {"id": str(rank), "label": label, "format": f"{bits}/{rate:g}", "bits": bits, "rate": rate,
                    "year": "1987", "dynamics": dyn, "rank": rank, "same_as": same_as, "total": total,
                    "assessment": {"label": "Moderately compressed", "level": 4}, "url": f"u{rank}"}

        ranked = [ed(1, "Appetite (Super Deluxe)", 24, 192, 73), ed(2, "Appetite (Deluxe Edition)", 24, 192, 30, 1),
                  ed(3, "Appetite", 24, 192, 12, 1), ed(4, "Appetite (Super Deluxe)", 24, 96, 73, 1),
                  ed(5, "Appetite (Deluxe Edition)", 24, 96, 30, 1), ed(6, "Appetite", 16, 44.1, 12, 1)]
        result = {"groups": [{"ranked": ranked, "unranked": []}], "excluded": [], "partials": []}
        got = library.outcome(result, "5")                      # the Deluxe Edition in 24/96 is in the library
        self.assertEqual(got["kind"], "resolution")
        self.assertEqual((got["best"]["label"], got["best"]["format"]), ("Appetite (Deluxe Edition)", "24/192"))
        self.assertEqual((got["also"]["label"], got["also"]["more_tracks"]), ("Appetite (Super Deluxe)", 43))
        self.assertEqual((got["also"]["same_master"], got["also"]["gain"]), (True, 0.0))    # said in the second line too
        self.assertTrue(got["same_master"])
        got = library.outcome(result, "4")                      # the Super Deluxe itself: its upgrade is #1
        self.assertEqual(got["best"]["id"], "1")
        self.assertNotIn("also", got)
        ranked[1]["label"] = "Appetite (Deluxe)"                # no edition of the same name: first of the ranking
        got = library.outcome(result, "5")
        self.assertEqual(got["best"]["id"], "1")
        self.assertNotIn("also", got)

    def test_box_set_is_not_called_the_best_edition(self):
        from dynamicswar import library
        only = {"kind": "best", "only": True, "editions": 1, "mine": {"label": "The Ten Year War", "tracks": 66}}
        got = library.adjust({"tracks": 66, "media": 1}, only)
        self.assertEqual((got["kind"], got["box"]), ("other", True))
        self.assertIn("66 tracks", got["reason"])
        typed = dict(only, mine={"label": "Pandora's Box", "tracks": 12, "release_type": "compilation"})
        self.assertIn("Box set or compilation", library.adjust({"tracks": 12, "media": 1}, typed)["reason"])
        self.assertEqual(library.adjust({"tracks": 9, "media": 1}, dict(only, mine={"tracks": 9}))["kind"], "best")
        ranked = {"kind": "best", "only": False, "editions": 3, "mine": {"tracks": 70}}      # a real ranking stays
        self.assertEqual(library.adjust({"tracks": 70, "media": 4}, ranked)["kind"], "best")
        stored = {"kind": "best", "only": True, "mine": {"label": "Old result"}}             # stored before 0.2.1
        self.assertEqual(library.adjust({"tracks": 53, "media": 3}, stored)["kind"], "other")
        self.assertIsNone(library.adjust({"tracks": 53}, None))

    def test_run_sets_and_clears_the_rate_limit(self):
        state = self.make()
        state.library_rate = 500
        state.library()                                         # reading the favourites is not part of a run
        seen = []
        inner = state.client.fetch
        state.client.fetch = lambda url, *a, **kw: (seen.append(state.client.rate), inner(url, *a, **kw))[1]
        self.assertEqual(self.run_check(state, ["1030"])["state"], "done")
        self.assertEqual(set(seen), {500})
        self.assertIsNone(state.client.rate)

    def test_limit_and_unknown_albums(self):
        state = self.make()
        with self.assertRaises(ValueError):
            state.library_check({"ids": []})
        with self.assertRaises(ValueError):
            state.library_check({"ids": [str(n) for n in range(26)]})
        with self.assertRaises(ValueError):
            state.library_check({"ids": ["4711"]})                      # not a favourite

    def test_results_survive_a_restart(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "library.json"
            state = self.make(demo=False, library_path=path)
            self.assertEqual(self.run_check(state, ["2002"])["state"], "done")
            again = self.make(demo=False, library_path=path)
            self.assertEqual({a["id"]: a["check"] for a in again.library()["albums"]}["2002"]["kind"], "resolution")

    def test_run_stops_at_the_first_throttled_request_and_pauses(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            fetch = throttling(after=12, headers={"Retry-After": "30"})
            state = self.make(fetch=fetch, report_dir=tmp)
            job = self.run_check(state, demo.FAVOURITES)
            self.assertEqual(job["state"], "stopped")
            self.assertIn("slowed", job["message"])
            sent = len(fetch.seen)
            self.assertEqual(sent, 13)                                  # nothing after the throttled request
            self.assertLess(len(job["results"]), len(demo.FAVOURITES))
            self.assertTrue(all(r["check"]["kind"] != "other" or not r["check"].get("failed") for r in job["results"]))
            self.assertGreater(state.library()["paused"], 800)
            self.assertGreater(state.status()["throttled"], 800)       # status light: amber
            with self.assertRaises(ValueError):
                state.library_check({"ids": ["1030"]})                  # paused
            self.assertFalse(state.client.strict or state.client.halted)    # single comparisons work again
            report = json.loads(next(Path(tmp).glob("_library run *.json")).read_text("utf-8"))
            self.assertEqual(report["state"], "stopped")
            self.assertEqual(report["traffic"]["throttled"], 1)
            self.assertEqual(report["traffic"]["events"][0]["retry_after"], "30")
            self.assertEqual(report["checked"], len(job["results"]))
            self.assertIn("item_keys", report["favourites"]["shape"])

    def test_checking_again_keeps_the_result_until_the_new_one_is_in(self):
        fetch = throttling(after=10 ** 6)
        state = self.make(fetch=fetch)
        self.assertEqual(self.run_check(state, ["2002"])["state"], "done")
        first = {a["id"]: a["check"] for a in state.library()["albums"]}["2002"]
        self.assertEqual(first["kind"], "resolution")
        state.client.fetch = state.client._logged(throttling(after=0))      # from now on Qobuz throttles at once
        again = self.run_check(state, ["2002"])
        self.assertEqual(again["state"], "stopped")
        kept = {a["id"]: a["check"] for a in state.library()["albums"]}["2002"]
        self.assertEqual((kept["kind"], kept["when"]), ("resolution", first["when"]))
        state.store.pause(0)
        state.client.fetch = state.client._logged(demo.DemoQobuz(delay=0))
        state.client.forget()
        self.assertEqual(self.run_check(state, ["2002"])["state"], "done")     # a clean run replaces it
        self.assertEqual({a["id"]: a["check"] for a in state.library()["albums"]}["2002"]["kind"], "resolution")

    def test_stop_button_ends_the_run_after_the_current_album(self):
        state = self.make(fetch=demo.DemoQobuz(delay=0.01))
        job = state.library_check({"ids": demo.FAVOURITES})["job"]
        state.library_stop({})
        for _ in range(600):
            if state.job(job)["state"] != "running":
                break
            time.sleep(0.02)
        done = state.job(job)
        self.assertEqual(done["state"], "cancelled")
        self.assertLess(len(done["results"]), len(demo.FAVOURITES))
        self.assertEqual(state.library()["paused"], 0)

    def test_single_comparison_reports_throttling(self):
        import tempfile
        from pathlib import Path
        fake, n = demo.DemoQobuz(delay=0), {"n": 0}

        def fetch(url, headers=None, data=None, timeout=30):
            if "album/get" in url:
                n["n"] += 1
                if n["n"] == 2:
                    raise core.ApiError(429, "Too Many Requests")
            return fake(url, headers, data, timeout)

        with tempfile.TemporaryDirectory() as tmp:
            state = self.make(fetch=fetch, report_dir=tmp)
            state.client.pause = 0
            result = state._compare({"artist": "The Paper Lanterns", "title": "Northern Lights", "artist_id": 1,
                                     "ids": ["1001"]}, lambda *a: None, time.time())
            self.assertEqual(result["traffic"]["throttled"], 1)
            self.assertEqual(result["traffic"]["retries"], 1)
            self.assertGreater(state.status()["throttled"], 800)       # also after a single comparison
            self.assertTrue(any("slowed down 1 request" in note for note in result["notes"]))
            self.assertEqual(result["groups"][0]["best"], "1001")       # the retry got the edition after all
            report = json.loads((Path(tmp) / "The Paper Lanterns - Northern Lights.json").read_text("utf-8"))
            self.assertEqual(report["traffic"]["throttled_endpoints"], {"album/get": 1})


if __name__ == "__main__":
    unittest.main()

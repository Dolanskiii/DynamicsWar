# Changelog

What changed from one published version to the next. Versions before 0.7.1 were not published.

## 0.8.5 - 2026-12-02

### Added

- **Playlists tab** (Qobuz). Lists the playlists of the account and checks, on request,
  whether their tracks exist in a better master: album by album, at most 25 albums per run,
  with the limits and the pause of the library. Result per track: better master, same master
  in a higher resolution, already the best edition, or not comparable. An album compared
  before - in the search, the library or another playlist - is not asked for again.
  Playlists are only read, never changed.
- The result tiles of Library and Playlists lead somewhere: in the library a click jumps to
  the albums a tile counts, in the playlists it lists every track with that result, playlist
  by playlist.
- Timeline: a dashed line through the medians of the decades shows the overall trend.
- Reports: availability (`streamable`, `purchasable`) and `parental_warning` per album and
  track. Each playlist run writes `debug/_playlist run <date>.json` with the result of every
  track.
- Demo mode: three playlists, and eleven more albums spread over the decades so that the
  timeline has its medians and its trend line.

### Changed

- The dynamics value shown for an edition is the mean over the album's tracks weighted by
  track length; a short intro no longer moves it. The ranking still compares track by track
  and does not change with this.
- Masters less than 0.5 dB behind the most dynamic one are practically tied with it: among
  them the higher resolution ranks first, and the comparison says so. Between an original and
  a re-recording resolution decides nothing - there the more dynamic one leads.
- A single without another edition is shown as the only edition, with its value, instead of
  "not comparable".
- Buttons look and react the same in every tab: one hover transition, one look when
  disabled, the same conditions for the same button. Library and Playlists lock each other's
  checks while a run is going.

### Fixed

- The album's track list could be taken from a release of the same name by another artist
  (a tribute or cover band). Releases by the artist asked for now come first.
- An album with a single edition lists all of its tracks, alternate takes included.
- Timeline: a value written by an older version is replaced as soon as its album is compared
  again or its report is read in.

## 0.7.2 - 2026-11-25

### Added

- Screenshots of the demo mode in the README.

### Fixed

- The line under the album title of a comparison ("13 releases found ...") wrapped into a
  narrow column.

## 0.7.1 - 2026-11-25

First published version.

- Compare: all editions of an album on Qobuz or Tidal in one ranking by dynamics (peak minus
  loudness, from the services' own metadata), with detection of identical masters, a table
  per track and "Better masters of single tracks".
- Library: checks favourite albums for a better master or a higher resolution, at most 25
  per run, throttled.
- Timeline: dynamics of the best edition by year of release, with the median per decade.
- Settings: Qobuz and Tidal side by side; tokens stay on this computer.
- Demo mode (`--demo`) with an invented catalogue, and a report per comparison in `debug/`.
- Starting another version replaces the one that is running.

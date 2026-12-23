"""Tests of the parts of the provider that need no server and no network."""

from heidi import _song_case
from heidi.api import covering, timestamp
from heidi.rewind import best_variant, parse_segments

BASE = "https://example.com/live/master.m3u8"
PLAYLIST = """#EXTM3U
#EXT-X-MEDIA-SEQUENCE:7
#EXT-X-PROGRAM-DATE-TIME:2026-12-23T20:00:00.000Z
#EXTINF:10.0,
a.ts
#EXTINF:9.5,
b.ts
#EXT-X-DISCONTINUITY
#EXT-X-PROGRAM-DATE-TIME:2026-12-23T20:01:00.000Z
#EXTINF:10.0,
https://other.example.com/c.ts
"""


def test_best_variant() -> None:
    """The highest bandwidth wins; a playlist without variants is its own variant."""
    master = (
        "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=96000\nlow.m3u8\n"
        '#EXT-X-STREAM-INF:AVERAGE-BANDWIDTH=1,BANDWIDTH=192000,CODECS="a,b"\nhigh.m3u8\n'
    )
    assert best_variant(master, BASE) == "https://example.com/live/high.m3u8"
    assert best_variant(PLAYLIST, BASE) == BASE


def test_parse_segments() -> None:
    """Each segment gets its number, address and time, also after a break in the stream."""
    segments = parse_segments(PLAYLIST, BASE)
    eight = timestamp("2026-12-23T21:00:00+01:00")
    assert [s.sequence for s in segments] == [7, 8, 9]
    assert [s.start - eight for s in segments] == [0, 10, 60]
    assert segments[0].url == "https://example.com/live/a.ts"
    assert segments[2].url == "https://other.example.com/c.ts"


def test_covering() -> None:
    """A programme covers its start but not its end; a song without a length ends too."""
    at = timestamp("2026-12-23T21:00:00+01:00")
    show = {"startTime": "2026-12-23T21:00:00+01:00", "endTime": "2026-12-23T22:00:00+01:00"}
    song = {"date": "2026-12-23T21:00:00+01:00", "duration": 180000}
    unknown = {"date": "2026-12-23T21:00:00+01:00", "isPlayingNow": True}
    assert covering([show], at) is show
    assert covering([show], at + 3600) is None
    assert covering([song], at + 179) is song
    assert covering([song], at + 181) is None
    assert covering([unknown], at + 60) is unknown
    assert covering([unknown], at + 3600) is None
    assert covering([{"date": None}, {"startTime": "odd"}], at) is None


def test_song_case() -> None:
    """Shouted titles are calmed down, names written on purpose are kept."""
    assert _song_case("GOODBYES YOU") == "Goodbyes You"
    assert _song_case("ABBA") == "ABBA"
    assert _song_case("Patent Ochsner") == "Patent Ochsner"

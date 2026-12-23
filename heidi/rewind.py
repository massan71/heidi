"""
Playback of a live station from a moment in the past.

SRG SSR keeps the last six hours of each station in its live HLS playlist, for the rewind
button of its own players. This reads the segments of that playlist from a moment on, at the
pace they play, and goes on into the live programme without an end.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Final
from urllib.parse import urljoin

import aiohttp
from music_assistant_models.errors import AudioError, MediaNotFoundError

from music_assistant.constants import MASS_USER_AGENT

if TYPE_CHECKING:
    import logging

TIMEOUT: Final = aiohttp.ClientTimeout(total=20)
# seconds of audio handed over ahead of playback
READ_AHEAD: Final = 40
MAX_FAILURES: Final = 5


@dataclass(frozen=True)
class Segment:
    """A piece of the live programme, about ten seconds long."""

    sequence: int
    url: str
    start: float  # seconds since the epoch
    duration: float


def best_variant(master: str, base_url: str) -> str:
    """
    Return the address of the variant with the highest bandwidth.

    :param master: The text of the playlist; a playlist without variants is its own variant.
    :param base_url: The address the playlist came from.
    """
    best, best_bandwidth, bandwidth = base_url, -1, None
    for line in map(str.strip, master.splitlines()):
        if line.startswith("#EXT-X-STREAM-INF"):
            match = re.search(r"[:,]BANDWIDTH=(\d+)", line)
            bandwidth = int(match.group(1)) if match else 0
        elif line and not line.startswith("#") and bandwidth is not None:
            if bandwidth > best_bandwidth:
                best, best_bandwidth = urljoin(base_url, line), bandwidth
            bandwidth = None
    return best


def parse_segments(playlist: str, base_url: str) -> list[Segment]:
    """
    Return the segments of a media playlist with the time each was on air.

    :param playlist: The text of the playlist.
    :param base_url: The address the playlist came from.
    """
    segments: list[Segment] = []
    sequence, clock, duration = 0, 0.0, 0.0
    for line in map(str.strip, playlist.splitlines()):
        if line.startswith("#EXT-X-MEDIA-SEQUENCE:"):
            sequence = int(line.partition(":")[2])
        elif line.startswith("#EXT-X-PROGRAM-DATE-TIME:"):
            clock = datetime.fromisoformat(line.partition(":")[2]).timestamp()
        elif line.startswith("#EXTINF:"):
            duration = float(line.partition(":")[2].partition(",")[0])
        elif line and not line.startswith("#"):
            segments.append(Segment(sequence, urljoin(base_url, line), clock, duration))
            sequence += 1
            clock += duration
    return segments


class Rewind:
    """Reads a live station from a moment in the past on."""

    def __init__(self, session: aiohttp.ClientSession, logger: logging.Logger) -> None:
        """
        Initialize the reader.

        :param session: The HTTP session of the server.
        :param logger: The logger of the provider.
        """
        self._session = session
        self._logger = logger

    async def stream(self, master_url: str, start: float) -> AsyncGenerator[bytes]:
        """
        Yield the MPEG-TS audio of a station from a moment on.

        :param master_url: The address of the HLS playlist of the station.
        :param start: The moment, in seconds since the epoch.
        """
        variant = best_variant((await self._fetch(master_url)).decode(), master_url)
        segments = await self._segments(variant)
        if not segments or segments[0].start > start + segments[0].duration:
            raise MediaNotFoundError("This programme is no longer in the live rewind")
        pending = [s for s in segments if s.start + s.duration > start]
        last = pending[0].sequence - 1 if pending else segments[-1].sequence
        began, sent, failures = time.monotonic(), 0.0, 0
        while True:
            for segment in pending:
                last = segment.sequence
                try:
                    data = await self._fetch(segment.url)
                except (aiohttp.ClientError, TimeoutError) as err:
                    failures += 1
                    self._logger.debug("Segment %s failed: %s", segment.sequence, err)
                    if failures >= MAX_FAILURES:
                        raise AudioError("The live stream of SRG SSR stopped answering") from err
                    continue
                failures = 0
                yield data
                sent += segment.duration
                ahead = sent - (time.monotonic() - began)
                if ahead > READ_AHEAD:
                    await asyncio.sleep(ahead - READ_AHEAD)
            try:
                pending = [s for s in await self._segments(variant) if s.sequence > last]
            except (aiohttp.ClientError, TimeoutError) as err:
                failures += 1
                pending = []  # nothing new: the old list must not play again
                if failures >= MAX_FAILURES:
                    raise AudioError("The live stream of SRG SSR stopped answering") from err
            if not pending:
                await asyncio.sleep(5)  # at the live edge: wait for the next segment

    async def _segments(self, url: str) -> list[Segment]:
        return parse_segments((await self._fetch(url)).decode(), url)

    async def _fetch(self, url: str) -> bytes:
        async with self._session.get(
            url, headers={"User-Agent": MASS_USER_AGENT}, timeout=TIMEOUT
        ) as resp:
            resp.raise_for_status()
            return await resp.read()

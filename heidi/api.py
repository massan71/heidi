"""Client of the Integration Layer, the API behind the players of SRG SSR."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Final

import aiohttp
from music_assistant_models.errors import (
    MediaNotFoundError,
    ProviderUnavailableError,
    RateLimited,
    ResourceTemporarilyUnavailable,
)

from music_assistant.constants import MASS_USER_AGENT
from music_assistant.helpers.throttle_retry import (
    ThrottlerManager,
    parse_retry_after,
    throttle_with_retries,
)

API_BASE: Final = "https://il.srgssr.ch/integrationlayer/2.0/"
API_TIMEOUT: Final = aiohttp.ClientTimeout(total=15)
API_RATE: Final = 5  # requests per second
# a song the API gives no length is believed to last at most this long
MAX_SONG: Final = 6 * 60

Json = dict[str, Any]


class SrgApi:
    """Reads the public lists of SRG SSR, one throttled request at a time."""

    def __init__(self, session: aiohttp.ClientSession, logger: logging.Logger) -> None:
        """
        Initialize the client.

        :param session: The HTTP session of the server.
        :param logger: The logger of the provider.
        """
        self.logger = logger
        self.throttler = ThrottlerManager(
            rate_limit=API_RATE, period=1, retry_attempts=3, initial_backoff=1
        )
        self._session = session

    async def get(self, path: str, **params: Any) -> Json:
        """
        Return the JSON object at a path of the API.

        :param path: The path below the base, or the full address of a next page.
        :param params: The query parameters.
        """
        # a next page comes from the API itself; anything outside of it is refused
        url = path if path.startswith(API_BASE) else API_BASE + path
        try:
            return await self._request(url, {k: str(v) for k, v in params.items()})
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            msg = f"SRG SSR is unreachable: {str(err) or type(err).__name__}"
            raise ProviderUnavailableError(msg) from err

    async def get_list(self, path: str, key: str, **params: Any) -> list[Json]:
        """
        Return a list of the API, empty when it does not exist.

        :param path: The path below the base.
        :param key: The field of the answer that holds the list.
        :param params: The query parameters.
        """
        try:
            data = await self.get(path, **params)
        except MediaNotFoundError:
            return []
        items: list[Json] = data.get(key) or []
        return items

    @throttle_with_retries
    async def _request(self, url: str, params: dict[str, str]) -> Json:
        async with self._session.get(
            url, params=params, headers={"User-Agent": MASS_USER_AGENT}, timeout=API_TIMEOUT
        ) as resp:
            if resp.status == 404:
                raise MediaNotFoundError("SRG SSR does not have this item (any more)")
            if resp.status == 429:
                wait = parse_retry_after(resp.headers.get("Retry-After"))
                raise RateLimited("SRG SSR asks to slow down", backoff_time=wait)
            if resp.status in (502, 503, 504):
                raise ResourceTemporarilyUnavailable(f"SRG SSR answered {resp.status}")
            resp.raise_for_status()
            data: Json = await resp.json(content_type=None)
            return data


def timestamp(value: str | None) -> float:
    """Return a date of the API as seconds since the epoch, 0 when it is missing or odd."""
    try:
        return datetime.fromisoformat(value or "").timestamp()
    except ValueError:
        return 0.0


def covering(entries: list[Json], at: float) -> Json | None:
    """
    Return the programme or song that was on air at a moment.

    :param entries: Entries with a start and an end, or a date and a duration in ms.
    :param at: The moment, in seconds since the epoch.
    """
    for entry in entries:
        start = timestamp(entry.get("startTime") or entry.get("date"))
        if not start or start > at:
            continue
        if end := timestamp(entry.get("endTime")):
            if at < end:
                return entry
        elif duration := entry.get("duration"):
            if at < start + duration / 1000:
                return entry
        elif entry.get("isPlayingNow") and at - start < MAX_SONG:
            return entry
    return None

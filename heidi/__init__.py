"""
Heidi: the radio of Switzerland for Music Assistant.

The live stations, news and archive of SRG SSR in its four languages: RSI, SRF, RTS and RTR,
with the Radio Swiss music stations. Besides playing live, a programme on air starts from its
beginning, and the last six hours of a station can be played again (see rewind.py).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncGenerator, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Final

from music_assistant_models.config_entries import ConfigEntry, ConfigValueOption
from music_assistant_models.enums import (
    ConfigEntryType,
    ContentType,
    ImageType,
    MediaType,
    ProviderFeature,
    StreamType,
)
from music_assistant_models.errors import MediaNotFoundError, MusicAssistantError
from music_assistant_models.media_items import (
    AudioFormat,
    BrowseFolder,
    ItemMapping,
    MediaItemImage,
    MediaItemType,
    Podcast,
    PodcastEpisode,
    ProviderMapping,
    Radio,
    RecommendationFolder,
    SearchResults,
    UniqueList,
)
from music_assistant_models.streamdetails import StreamDetails, StreamMetadata

from music_assistant.controllers.cache import use_cache
from music_assistant.models.music_provider import MusicProvider

from .api import SrgApi, covering, timestamp
from .channels import (
    CONTAINER_TOPICS,
    FIXED_STATIONS,
    LANGUAGE_UNIT,
    MUSIC_UNIT,
    MUSIC_UNIT_NAME,
    NEWS_SHOWS,
    UNITS,
)
from .rewind import Rewind

if TYPE_CHECKING:
    from music_assistant_models.config_entries import ProviderConfig
    from music_assistant_models.provider import ProviderManifest

    from music_assistant.mass import MusicAssistant
    from music_assistant.models import ProviderInstanceType

SUPPORTED_FEATURES = {
    ProviderFeature.BROWSE,
    ProviderFeature.SEARCH,
    ProviderFeature.RECOMMENDATIONS,
    ProviderFeature.LIBRARY_RADIOS,
}

CONF_UNITS: Final = "units"
CONF_FORMAT: Final = "live_format"
CONF_SYNC: Final = "sync_stations"
FORMAT_AAC: Final = "aac"
FORMAT_MP3: Final = "mp3"
ALL_UNITS: Final = {**UNITS, MUSIC_UNIT: MUSIC_UNIT_NAME}

# the live playlists hold six hours; the oldest minutes would vanish while they start
REWIND_WINDOW: Final = 6 * 3600 - 600
# what is heard runs this far behind the clock on a live HLS stream
LIVE_DELAY: Final = 30
METADATA_INTERVAL: Final = 15
PAGE: Final = 100
MAX_EPISODES: Final = 300  # some news shows have over 100,000
LIST_SIZE: Final = 25
REWIND_PREFIX: Final = "from~"

Json = dict[str, Any]
Items = list[MediaItemType | ItemMapping | BrowseFolder]


@dataclass(frozen=True)
class Station:
    """A live station."""

    station_id: str  # the urn of its live stream, or the id of a fixed station
    name: str
    unit: str
    image: str | None
    channel_id: str | None

    @property
    def rewindable(self) -> bool:
        """Return whether the API knows a live playlist with its last hours."""
        return self.station_id not in FIXED_STATIONS


async def setup(
    mass: MusicAssistant, manifest: ProviderManifest, config: ProviderConfig
) -> ProviderInstanceType:
    """Initialize the provider for one settings entry."""
    return HeidiProvider(mass, manifest, config, SUPPORTED_FEATURES)


class HeidiProvider(MusicProvider):
    """The live radio and archive of SRG SSR."""

    api: SrgApi
    rewind: Rewind

    @property
    def max_concurrent_streams(self) -> None:
        """Return None: the public streams have no limit."""
        return

    async def get_config_entries(self) -> tuple[ConfigEntry, ...]:
        """Return the options of this provider."""
        return (
            ConfigEntry(
                key=CONF_UNITS,
                type=ConfigEntryType.STRING,
                multi_value=True,
                options=[ConfigValueOption(title=n, value=u) for u, n in ALL_UNITS.items()],
                default_value=list(ALL_UNITS),
                required=False,
                label="Broadcasters to show",
                description="The one in the language of your server comes first.",
            ),
            ConfigEntry(
                key=CONF_FORMAT,
                type=ConfigEntryType.STRING,
                options=[
                    ConfigValueOption(title="AAC 192 kbps", value=FORMAT_AAC),
                    ConfigValueOption(title="MP3 128 kbps", value=FORMAT_MP3),
                ],
                default_value=FORMAT_AAC,
                required=False,
                label="Format of the live stations",
                description="AAC sounds better, MP3 starts closer to live.",
            ),
            ConfigEntry(
                key=CONF_SYNC,
                type=ConfigEntryType.BOOLEAN,
                default_value=True,
                required=False,
                label="Add the live stations to the library",
            ),
        )

    async def handle_async_init(self) -> None:
        """Prepare the clients."""
        self.api = SrgApi(self.mass.http_session, self.logger)
        self.rewind = Rewind(self.mass.http_session, self.logger)

    # ------------------------------------------------------------------ search and browse

    async def search(
        self, search_query: str, media_types: list[MediaType], limit: int = 5
    ) -> SearchResults:
        """Search the stations by name, and the shows of all chosen broadcasters."""
        result = SearchResults()
        query = search_query.strip()
        if not query:
            return result
        if MediaType.RADIO in media_types:
            stations = [s for s in await self._stations() if query.lower() in s.name.lower()]
            result.radio = [self._radio(s) for s in stations[:limit]]
        if MediaType.PODCAST in media_types:
            found = await asyncio.gather(
                *(self._search_shows(unit, query, limit) for unit in self._archive_units)
            )
            # one of each broadcaster in turn, shows named like the query before the others
            shows = [shows[i] for i in range(limit) for shows in found if i < len(shows)]
            shows.sort(key=lambda show: query.lower() not in show["title"].lower())
            result.podcasts = [self._podcast(show) for show in shows[:limit]]
        return result

    async def browse(self, path: str) -> Sequence[MediaItemType | ItemMapping | BrowseFolder]:
        """
        Browse the stations and the archive.

        :param path: The path to browse, such as heidi://rsi/shows.
        """
        base, _, sub = path.partition("://")
        base += "://"
        parts = [p for p in sub.split("/") if p]
        match parts:
            case []:
                return [
                    self._folder(f"{base}live", "live", "📻 Live"),
                    self._folder(f"{base}on_now", "on_now", "⏮️ On air now, from the start"),
                    self._folder(f"{base}news", "news", "📰 Latest news"),
                    self._folder(f"{base}trending", "trending", "📈 Trending"),
                    *(
                        self._folder(base + unit, None, ALL_UNITS[unit], item_id=unit)
                        for unit in self._units
                    ),
                ]
            case ["live"]:
                return [self._radio(s) for s in await self._stations()]
            case ["on_now"]:
                return await self._on_now()
            case ["news"]:
                return await self._news()
            case ["trending"]:
                return await self._ranked("trending")
            case ["swiss"]:
                return [self._radio(s) for s in await self._stations(MUSIC_UNIT)]
            case [unit, *rest] if unit in UNITS:
                return await self._browse_unit(base, unit, rest)
        raise MediaNotFoundError(f"There is no folder {sub}")

    async def _browse_unit(self, base: str, unit: str, rest: list[str]) -> Items:
        here = f"{base}{unit}"
        match rest:
            case []:
                folders = [
                    ("live", "📻 Live"),
                    ("catch_up", "⏪ The last six hours"),
                    ("shows", "🎙️ Shows and podcasts A-Z"),
                    ("topics", "🗂️ Topics"),
                    ("most_played", "🏆 Most played"),
                ]
                has_topics = bool(await self._topics(unit))
                return [
                    self._folder(f"{here}/{key}", key, name)
                    for key, name in folders
                    if key != "topics" or has_topics
                ]
            case ["live"]:
                return [self._radio(s) for s in await self._stations(unit)]
            case ["catch_up"]:
                return [
                    self._folder(
                        f"{here}/catch_up/{s.station_id}", None, s.name, s.station_id, s.image
                    )
                    for s in await self._stations(unit)
                    if s.rewindable
                ]
            case ["catch_up", station_id]:
                return await self._catch_up(await self._station(station_id))
            case ["shows"]:
                return [self._podcast(show) for show in await self._shows(unit)]
            case ["topics"]:
                return [
                    self._folder(f"{here}/topics/{t['urn']}", None, t["title"], t["urn"])
                    for t in await self._topics(unit)
                ]
            case ["topics", urn]:
                entries = await self._medias(f"mediaList/latest/byTopicUrn/{urn}", PAGE)
                return [self._episode(m) for m in entries]
            case ["most_played"]:
                return await self._ranked("mostClicked", unit)
        raise MediaNotFoundError(f"There is no folder {unit}/{'/'.join(rest)}")

    def _folder(
        self,
        path: str,
        key: str | None,
        name: str,
        item_id: str | None = None,
        image: str | None = None,
    ) -> BrowseFolder:
        return BrowseFolder(
            item_id=item_id or key or path,
            provider=self.instance_id,
            path=path,
            name=name,
            translation_key=key,
            image=self._image(image) if image else None,
        )

    # ------------------------------------------------------------------ recommendations

    async def get_recommendations(self) -> list[RecommendationFolder]:
        """Return the rows for the home page; their items come separately."""
        rows = (
            ("on_now", "On air now, from the start", "mdi-skip-backward"),
            ("news", "The latest news of Switzerland", "mdi-newspaper"),
            ("trending", "Trending on Swiss radio", "mdi-trending-up"),
        )
        return [
            RecommendationFolder(
                item_id=key, provider=self.instance_id, name=name, translation_key=key, icon=icon
            )
            for key, name, icon in rows
        ]

    async def get_recommendation_items(
        self, item_id: str
    ) -> UniqueList[MediaItemType | ItemMapping | BrowseFolder]:
        """Return the items of a row of the home page."""
        match item_id:
            case "on_now":
                return UniqueList(await self._on_now())
            case "news":
                return UniqueList(await self._news())
            case "trending":
                return UniqueList(await self._ranked("trending"))
        return UniqueList()

    # ------------------------------------------------------------------ library and items

    async def get_library_radios(self) -> AsyncGenerator[Radio]:
        """Offer the live stations of the chosen broadcasters."""
        if not self.get_config_value(CONF_SYNC):
            return
        for station in await self._stations():
            yield self._radio(station)

    async def get_radio(self, prov_radio_id: str) -> Radio:
        """Return a station, or a programme of it played from its start."""
        if not prov_radio_id.startswith(REWIND_PREFIX):
            return self._radio(await self._station(prov_radio_id))
        station_id, start = self._parse_rewind_id(prov_radio_id)
        station = await self._station(station_id)
        programme = covering(await self._programmes(station), start)
        return self._rewind_radio(station, programme or {}, start)

    async def get_podcast(self, prov_podcast_id: str) -> Podcast:
        """Return a show."""
        return self._podcast(await self._show(prov_podcast_id))

    async def get_podcast_episodes(self, prov_podcast_id: str) -> AsyncGenerator[PodcastEpisode]:
        """Yield the newest episodes of a show, up to MAX_EPISODES."""
        page: str | None = f"mediaList/latest/byShowUrn/{prov_podcast_id}?pageSize={PAGE}"
        for _ in range(MAX_EPISODES // PAGE):
            if not page:
                return
            data = await self._page(page)
            for media in data["mediaList"]:
                yield self._episode(media)
            page = data["next"]

    async def get_podcast_episode(self, prov_episode_id: str) -> PodcastEpisode:
        """Return an episode."""
        return self._episode(await self._media(prov_episode_id))

    # ------------------------------------------------------------------ playback

    async def get_stream_details(self, item_id: str, media_type: MediaType) -> StreamDetails:
        """Return the stream of a station, a programme from its start, or an episode."""
        if media_type == MediaType.PODCAST_EPISODE:
            return await self._episode_stream(item_id)
        start = 0.0
        station_id = item_id
        if item_id.startswith(REWIND_PREFIX):
            station_id, start = self._parse_rewind_id(item_id)
            if start < time.time() - REWIND_WINDOW:
                raise MediaNotFoundError("This programme is no longer in the live rewind")
        station = await self._station(station_id)
        details = StreamDetails(
            provider=self.instance_id,
            item_id=item_id,
            audio_format=AudioFormat(content_type=ContentType.MP3, bit_rate=128),
            media_type=MediaType.RADIO,
            stream_type=StreamType.HTTP,
            can_seek=False,
            allow_seek=False,
        )
        await self._set_live_source(details, station, start)
        if station.channel_id:

            async def update(streamdetails: StreamDetails, elapsed: int) -> None:
                at = start + elapsed if start else time.time() - LIVE_DELAY
                streamdetails.stream_metadata = await self._heard(station, at)

            details.stream_metadata_update_callback = update
            details.stream_metadata_update_interval = METADATA_INTERVAL
        return details

    async def _set_live_source(
        self, details: StreamDetails, station: Station, start: float
    ) -> None:
        """
        Fill in where the audio of a live station comes from.

        :param details: The stream details, set up for an MP3 stream.
        :param station: The station.
        :param start: The moment to play from in seconds since the epoch, 0 for live.
        """
        if fixed := FIXED_STATIONS.get(station.station_id):
            details.path = fixed.url
            return
        resources = await self._resources(station.station_id)
        hls = next((r["url"] for r in resources if r["protocol"].startswith("HLS")), None)
        mp3 = next((r["url"] for r in resources if r["protocol"] == "HTTPS"), None)
        if start:
            if not hls:
                raise MediaNotFoundError(f"{station.name} has no live rewind")
            details.stream_type = StreamType.CUSTOM
            details.data = {"master": hls, "start": start}
            details.audio_format = AudioFormat(content_type=ContentType.MPEG, bit_rate=192)
        elif hls and (self.get_config_value(CONF_FORMAT) != FORMAT_MP3 or not mp3):
            details.stream_type = StreamType.HLS
            details.path = hls
            details.audio_format = AudioFormat(content_type=ContentType.AAC, bit_rate=192)
        elif mp3:
            details.path = mp3
        else:
            raise MediaNotFoundError(f"{station.name} has no stream")

    async def get_audio_stream(
        self, streamdetails: StreamDetails, seek_position: int = 0
    ) -> AsyncGenerator[bytes]:
        """Yield the audio of a programme played from its start."""
        data = streamdetails.data
        async for chunk in self.rewind.stream(data["master"], data["start"]):
            yield chunk

    async def _episode_stream(self, urn: str) -> StreamDetails:
        media, resources = await asyncio.gather(self._media(urn), self._resources(urn))
        # the highest quality of the plain files
        files = [r for r in resources if r["protocol"] in ("HTTPS", "HTTP")]
        files.sort(key=lambda r: r.get("quality") != "HD")
        if not files:
            raise MediaNotFoundError(f"{media['title']} has no audio file")
        return StreamDetails(
            provider=self.instance_id,
            item_id=urn,
            audio_format=AudioFormat(content_type=ContentType.try_parse(files[0]["mimeType"])),
            media_type=MediaType.PODCAST_EPISODE,
            stream_type=StreamType.HTTP,
            path=files[0]["url"],
            duration=media["duration"] / 1000 or None,
            can_seek=True,
            allow_seek=True,
        )

    async def _resources(self, urn: str) -> list[Json]:
        """Return the streams of a live station or an episode, as the API gives them now."""
        data = await self.api.get(f"mediaComposition/byUrn/{urn}")
        chapters = data.get("chapterList") or []
        chapter = next((c for c in chapters if c.get("urn") == urn), None)
        if chapter is None:
            raise MediaNotFoundError(f"{urn} has no audio")
        # rights, regions and dates are up to SRG SSR: what it blocks does not play
        if reason := chapter.get("blockReason"):
            raise MediaNotFoundError(f"SRG SSR does not offer {chapter.get('title')} ({reason})")
        return [
            r for r in chapter.get("resourceList") or [] if r.get("tokenType", "NONE") == "NONE"
        ]

    async def _heard(self, station: Station, at: float) -> StreamMetadata:
        """Return the song, else the programme, that a station had on air at a moment."""
        song = programme = None
        try:
            song = covering(await self._songs(station), at)
            programme = covering(await self._programmes(station), at)
        except MusicAssistantError as err:
            self.logger.debug("No programme data of %s: %s", station.name, err)
        show = (programme or {}).get("title")
        image = (programme or {}).get("imageUrl") or station.image
        if song:
            return StreamMetadata(
                title=_song_case(song["title"]),
                artist=_song_case((song.get("artist") or {}).get("name") or "") or station.name,
                album=" · ".join(x for x in (show, station.name) if x),
                image_url=image,
            )
        return StreamMetadata(
            title=show or station.name,
            artist=station.name if show else None,
            description=(programme or {}).get("description") or None,
            image_url=image,
        )

    # ------------------------------------------------------------------ lists

    async def _on_now(self) -> Items:
        """Return the programme on air of each station, to play from its start."""
        stations = [s for s in await self._stations() if s.rewindable]
        found = await asyncio.gather(*(self._programmes(s) for s in stations))
        now = time.time()
        items: Items = []
        for station, programmes in zip(stations, found, strict=True):
            programme = covering(programmes, now)
            if programme and timestamp(programme["startTime"]) > now - REWIND_WINDOW:
                start = timestamp(programme["startTime"])
                items.append(self._rewind_radio(station, programme, start))
        return items

    async def _catch_up(self, station: Station) -> Items:
        """Return the programmes of the last six hours of a station, newest first."""
        now = time.time()
        return [
            self._rewind_radio(station, p, start)
            for p in await self._programmes(station)
            if now - REWIND_WINDOW < (start := timestamp(p["startTime"])) <= now
        ]

    async def _news(self) -> Items:
        """Return the newest edition of each news show."""
        urns = [urn for unit in self._archive_units for urn in NEWS_SHOWS[unit]]
        found = await asyncio.gather(*(self._newest(urn) for urn in urns))
        return [self._episode(entries[0]) for entries in found if entries]

    async def _ranked(self, order: str, unit: str | None = None) -> Items:
        """Return the trending or most played episodes, of the broadcasters in turn."""
        units = [unit] if unit else self._archive_units
        found = await asyncio.gather(
            *(self._medias(f"{u}/mediaList/audio/{order}", LIST_SIZE) for u in units)
        )
        return [
            self._episode(entries[i])
            for i in range(LIST_SIZE)
            for entries in found
            if i < len(entries)
        ]

    @property
    def _units(self) -> list[str]:
        """The chosen broadcasters, the one in the language of the server first."""
        value = self.get_config_value(CONF_UNITS)
        chosen = value if isinstance(value, list) and value else list(ALL_UNITS)
        home = LANGUAGE_UNIT.get(self.mass.metadata.preferred_language)
        return sorted((u for u in ALL_UNITS if u in chosen), key=lambda u: u != home)

    @property
    def _archive_units(self) -> list[str]:
        return [u for u in self._units if u in UNITS]

    async def _stations(self, unit: str | None = None) -> list[Station]:
        """Return the live stations of one broadcaster, or of all that are chosen."""
        units = [unit] if unit else self._units
        found = await asyncio.gather(*(self._live(u) for u in units if u in UNITS))
        live = dict(zip((u for u in units if u in UNITS), found, strict=True))
        stations: list[Station] = []
        for u in units:
            stations += [
                Station(m["urn"], m["name"], u, m["image"], m["channel"]) for m in live.get(u, [])
            ]
            stations += [
                Station(f.station_id, f.name, u, f.image, f.channel_id)
                for f in FIXED_STATIONS.values()
                if f.unit == u
            ]
        return stations

    async def _station(self, station_id: str) -> Station:
        # a station in the library stays playable when its broadcaster is no longer chosen
        fixed = FIXED_STATIONS.get(station_id)
        unit = fixed.unit if fixed else station_id.split(":")[1] if ":" in station_id else ""
        if unit in ALL_UNITS:
            for station in await self._stations(unit):
                if station.station_id == station_id:
                    return station
        raise MediaNotFoundError(f"There is no station {station_id}")

    # ------------------------------------------------------------------ cached requests

    @use_cache(24 * 3600)
    async def _live(self, unit: str) -> list[dict[str, Any]]:
        entries = await self.api.get_list(f"{unit}/mediaList/audio/livestreams", "mediaList")
        return [
            {
                "urn": m["urn"],
                "name": (m.get("channel") or {}).get("title") or m["title"],
                "image": (m.get("channel") or {}).get("imageUrl") or m.get("imageUrl"),
                "channel": (m.get("channel") or {}).get("id"),
            }
            for m in entries
        ]

    @use_cache(24 * 3600)
    async def _shows(self, unit: str) -> list[dict[str, Any]]:
        shows = await self.api.get_list(
            f"{unit}/showList/radio/alphabetical", "showList", pageSize="unlimited"
        )
        return [_slim_show(s) for s in shows]

    @use_cache(24 * 3600)
    async def _show(self, urn: str) -> dict[str, Any]:
        return _slim_show(await self.api.get(f"show/byUrn/{urn}"))

    @use_cache(3600)
    async def _search_shows(self, unit: str, query: str, limit: int) -> list[dict[str, Any]]:
        shows = await self.api.get_list(
            f"{unit}/searchResultShowList",
            "searchResultShowList",
            q=query,
            mediaType="AUDIO",
            pageSize=limit,
        )
        return [_slim_show(s) for s in shows]

    @use_cache(24 * 3600)
    async def _topics(self, unit: str) -> list[dict[str, Any]]:
        topics = await self.api.get_list(f"{unit}/topicList/radio", "topicList")
        return [
            {"urn": t["urn"], "title": t["title"]}
            for t in topics
            if t["title"] not in CONTAINER_TOPICS
        ]

    @use_cache(900)
    async def _medias(self, path: str, size: int) -> list[dict[str, Any]]:
        return [_slim_media(m) for m in await self.api.get_list(path, "mediaList", pageSize=size)]

    @use_cache(300)
    async def _newest(self, show_urn: str) -> list[dict[str, Any]]:
        path = f"mediaList/latest/byShowUrn/{show_urn}"
        return [_slim_media(m) for m in await self.api.get_list(path, "mediaList", pageSize=1)]

    @use_cache(900)
    async def _page(self, path: str) -> dict[str, Any]:
        data = await self.api.get(path)
        return {
            "mediaList": [_slim_media(m) for m in data.get("mediaList") or []],
            "next": data.get("next"),
        }

    @use_cache(3600)
    async def _media(self, urn: str) -> dict[str, Any]:
        return _slim_media(await self.api.get(f"media/byUrn/{urn}"))

    @use_cache(300)
    async def _programmes_of(self, unit: str, channel_id: str) -> list[dict[str, Any]]:
        programmes = await self.api.get_list(
            f"{unit}/programListComposition/radio/byChannel/{channel_id}",
            "programList",
            pageSize=PAGE,
        )
        fields = ("title", "startTime", "endTime", "description", "imageUrl")
        return [{f: p.get(f) for f in fields} for p in programmes if p.get("startTime")]

    @use_cache(METADATA_INTERVAL)
    async def _songs_of(self, unit: str, channel_id: str) -> list[dict[str, Any]]:
        return await self.api.get_list(
            f"{unit}/songList/radio/byChannel/{channel_id}", "songList", pageSize=PAGE
        )

    async def _programmes(self, station: Station) -> list[Json]:
        if not station.channel_id:
            return []
        return await self._programmes_of(station.unit, station.channel_id)

    async def _songs(self, station: Station) -> list[Json]:
        if not station.channel_id:
            return []
        return await self._songs_of(station.unit, station.channel_id)

    # ------------------------------------------------------------------ media items

    @staticmethod
    def _parse_rewind_id(item_id: str) -> tuple[str, float]:
        station_id, _, start = item_id.removeprefix(REWIND_PREFIX).rpartition("~")
        if not station_id or not start.isdigit():
            raise MediaNotFoundError(f"There is no programme {item_id}")
        return station_id, float(start)

    def _mapping(self, item_id: str, url: str | None = None) -> set[ProviderMapping]:
        return {
            ProviderMapping(
                item_id=item_id,
                provider_domain=self.domain,
                provider_instance=self.instance_id,
                url=url,
            )
        }

    def _image(self, url: str) -> MediaItemImage:
        return MediaItemImage(
            type=ImageType.THUMB, path=url, provider=self.instance_id, remotely_accessible=True
        )

    def _radio(self, station: Station) -> Radio:
        radio = Radio(
            item_id=station.station_id,
            provider=self.instance_id,
            name=station.name,
            provider_mappings=self._mapping(station.station_id),
        )
        radio.metadata.description = ALL_UNITS[station.unit]
        if station.image:
            radio.metadata.add_image(self._image(station.image))
        return radio

    def _rewind_radio(self, station: Station, programme: Json, start: float) -> Radio:
        """Return a programme of a station, played from its start."""
        item_id = f"{REWIND_PREFIX}{station.station_id}~{int(start)}"
        # the API gives its times in Swiss time, as listeners know them
        clock = (programme.get("startTime") or "")[11:16]
        title = programme.get("title") or station.name
        radio = Radio(
            item_id=item_id,
            provider=self.instance_id,
            name=" · ".join(x for x in (clock, title, station.name) if x),
            provider_mappings=self._mapping(item_id),
        )
        radio.metadata.description = programme.get("description") or None
        if image := programme.get("imageUrl") or station.image:
            radio.metadata.add_image(self._image(image))
        return radio

    def _podcast(self, show: Json) -> Podcast:
        podcast = Podcast(
            item_id=show["urn"],
            provider=self.instance_id,
            name=show["title"],
            publisher=show["urn"].split(":")[1].upper(),
            total_episodes=show["episodes"],
            provider_mappings=self._mapping(show["urn"]),
        )
        podcast.metadata.description = show["description"]
        if show["image"]:
            podcast.metadata.add_image(self._image(show["image"]))
        return podcast

    def _episode(self, media: Json) -> PodcastEpisode:
        released = timestamp(media["date"])
        show = media["show"]
        episode = PodcastEpisode(
            item_id=media["urn"],
            provider=self.instance_id,
            name=media["title"],
            position=int(released),
            duration=int(media["duration"] / 1000),
            podcast=ItemMapping(
                # an item without a show stands for itself
                item_id=show["urn"] if show else media["urn"],
                provider=self.instance_id,
                name=show["title"] if show else media["title"],
                media_type=MediaType.PODCAST,
            ),
            provider_mappings=self._mapping(media["urn"]),
        )
        episode.metadata.description = media["description"]
        if released:
            episode.metadata.release_date = datetime.fromisoformat(media["date"])
        if media["image"]:
            episode.metadata.add_image(self._image(media["image"]))
        return episode


def _slim_show(show: Json) -> Json:
    """Return what Heidi uses of a show; the lists are large and stay in the cache for a day."""
    return {
        "urn": show["urn"],
        "title": show["title"],
        "description": show.get("description") or show.get("lead"),
        "image": show.get("podcastImageUrl") or show.get("imageUrl"),
        "episodes": show.get("numberOfEpisodes"),
    }


def _slim_media(media: Json) -> Json:
    """Return what Heidi uses of an episode."""
    show = media.get("show")
    texts = (media.get("lead"), media.get("description"))
    return {
        "urn": media["urn"],
        "title": media["title"],
        "description": "\n\n".join(dict.fromkeys(t for t in texts if t)) or None,
        "image": media.get("imageUrl"),
        "date": media.get("date"),
        "duration": media.get("duration") or 0,
        "show": {"urn": show["urn"], "title": show["title"]} if show else None,
    }


def _song_case(text: str) -> str:
    """Return a title without the capitals some stations send: 'GOODBYES' -> 'Goodbyes'."""
    if len(text) <= 4 or text != text.upper():
        return text  # 'ABBA' and 'U2' are meant so
    return " ".join(word.capitalize() for word in text.split())

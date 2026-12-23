"""Tests of the provider, loaded by a real server, with the live API of SRG SSR."""

import asyncio
import time

import pytest
from music_assistant_models.enums import MediaType, ProviderTier, StreamType
from music_assistant_models.errors import MediaNotFoundError
from music_assistant_models.media_items import BrowseFolder, PodcastEpisode, Radio

from music_assistant.mass import MusicAssistant
from music_assistant.models.music_provider import MusicProvider
from tests import DOMAIN

RETE_TRE = "urn:rsi:audio:livestream_ReteTre"
# the longest the provider may hold the event loop at once, in seconds
MAX_LOOP_HOLD = 0.2


async def _add(mass: MusicAssistant) -> MusicProvider:
    step = await mass.config.setup_provider(DOMAIN)
    assert step.result is not None
    provider = mass.get_provider(step.result["instance_id"])
    assert isinstance(provider, MusicProvider)
    return provider


async def test_provider_loads(mass: MusicAssistant) -> None:
    """The server loads the provider from this repository as a community provider."""
    assert mass.get_provider_manifest(DOMAIN).tier == ProviderTier.COMMUNITY


async def test_browse_every_folder(mass: MusicAssistant) -> None:
    """Every folder opens and holds items, and none holds the event loop for long."""
    provider = await _add(mass)
    base = f"{provider.instance_id}://"
    loop = asyncio.get_running_loop()
    worst, running = 0.0, True

    async def heartbeat() -> None:
        nonlocal worst
        while running:
            before = loop.time()
            await asyncio.sleep(0.005)
            worst = max(worst, loop.time() - before - 0.005)

    beat = asyncio.create_task(heartbeat())
    seen: list[str] = []
    try:
        root = await provider.browse(base)
        for folder in root:
            assert isinstance(folder, BrowseFolder)
            items = await provider.browse(folder.path)
            assert items, f"{folder.path} is empty"
            seen.append(folder.path.removeprefix(base))
            for sub in items:
                if not isinstance(sub, BrowseFolder):
                    break
                inner = await provider.browse(sub.path)
                assert inner, f"{sub.path} is empty"
                if isinstance(inner[0], BrowseFolder):
                    assert await provider.browse(inner[0].path), f"{inner[0].path} is empty"
    finally:
        running = False
        await beat
    assert {"live", "on_now", "news", "trending", "rsi", "srf", "rts", "rtr", "swiss"} == set(seen)
    assert worst < MAX_LOOP_HOLD, f"the event loop was held for {worst * 1000:.0f} ms"


async def test_live_and_metadata(mass: MusicAssistant) -> None:
    """A station plays live and tells what is on air."""
    provider = await _add(mass)
    radios = [radio async for radio in provider.get_library_radios()]
    assert len({radio.item_id for radio in radios}) == len(radios) >= 26
    details = await provider.get_stream_details(RETE_TRE, MediaType.RADIO)
    assert details.stream_type == StreamType.HLS
    assert details.stream_metadata_update_callback is not None
    await details.stream_metadata_update_callback(details, 0)
    assert details.stream_metadata is not None
    assert details.stream_metadata.title
    swiss = await provider.get_stream_details("rsj", MediaType.RADIO)
    assert swiss.stream_type == StreamType.HTTP
    with pytest.raises(MediaNotFoundError):
        await provider.get_radio("urn:rsi:audio:nothing")


async def test_play_from_the_start(mass: MusicAssistant) -> None:
    """The past hours of a station play again, as MPEG-TS and faster than live at first."""
    provider = await _add(mass)
    past = await provider.browse(f"{provider.instance_id}://rsi/catch_up/{RETE_TRE}")
    assert len(past) > 3
    radio = past[-1]
    assert isinstance(radio, Radio)
    assert (await provider.get_radio(radio.item_id)).name == radio.name
    details = await provider.get_stream_details(radio.item_id, MediaType.RADIO)
    assert details.stream_type == StreamType.CUSTOM
    audio = provider.get_audio_stream(details)
    began = time.monotonic()
    chunks = [await anext(audio) for _ in range(3)]
    await audio.aclose()
    assert time.monotonic() - began < 15
    assert all(chunk[0] == 0x47 and len(chunk) % 188 == 0 for chunk in chunks)
    old = f"from~{RETE_TRE}~{int(time.time()) - 7 * 3600}"
    with pytest.raises(MediaNotFoundError):
        await provider.get_stream_details(old, MediaType.RADIO)


async def test_shows_and_episodes(mass: MusicAssistant) -> None:
    """A show is found, lists its episodes, and an episode has an audio file."""
    provider = await _add(mass)
    result = await provider.search("echo der zeit", [MediaType.PODCAST, MediaType.RADIO])
    assert result.podcasts[0].name == "Echo der Zeit"
    podcast = await provider.get_podcast(result.podcasts[0].item_id)
    episodes = [e async for e in provider.get_podcast_episodes(podcast.item_id)]
    assert 100 < len(episodes) <= 300
    assert len({e.item_id for e in episodes}) == len(episodes)
    assert episodes[0].position > episodes[-1].position
    episode = await provider.get_podcast_episode(episodes[0].item_id)
    assert isinstance(episode, PodcastEpisode)
    details = await provider.get_stream_details(episode.item_id, MediaType.PODCAST_EPISODE)
    assert str(details.path).startswith("https://")
    assert details.duration

"""The broadcasting units, stations and news bulletins of SRG SSR that Heidi offers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

STREAM_BASE: Final = "https://stream.srg-ssr.ch/srgssr"

# the units with an archive: id -> name, in the order of the language regions
UNITS: Final[dict[str, str]] = {
    "rsi": "RSI · Svizzera italiana",
    "srf": "SRF · Deutschschweiz",
    "rts": "RTS · Suisse romande",
    "rtr": "RTR · Svizra rumantscha",
}
# the music stations without presenters are not in the archive
MUSIC_UNIT: Final = "swiss"
MUSIC_UNIT_NAME: Final = "Radio Swiss Pop · Classic · Jazz"

# the unit a listener most likely wants first, by the language of the server
LANGUAGE_UNIT: Final = {"it": "rsi", "de": "srf", "fr": "rts", "rm": "rtr"}


@dataclass(frozen=True)
class FixedStation:
    """A station whose stream has a fixed address, not listed by the API."""

    station_id: str
    name: str
    unit: str
    image: str | None = None
    channel_id: str | None = None  # the channel whose programme and songs it shares

    @property
    def url(self) -> str:
        """Return the address of the MP3 stream."""
        return f"{STREAM_BASE}/{self.station_id}/mp3/128"


SRF_1: Final = "69e8ac16-4327-4af4-b873-fd5cd6e895a7"
_SRF_1_IMAGE: Final = (
    "https://download-media.srf.ch/world/image/audio/2022/08/b725aafca4b94a95add7f3e9633d2d8e.jpg"
)

FIXED_STATIONS: Final[dict[str, FixedStation]] = {
    station.station_id: station
    for station in (
        *(
            FixedStation(f"regi_{region}", f"Radio SRF 1 {name}", "srf", _SRF_1_IMAGE, SRF_1)
            for region, name in (
                ("ag_so", "Aargau Solothurn"),
                ("bs_bl", "Basel Baselland"),
                ("be_fr_vs", "Bern Freiburg Wallis"),
                ("gr", "Graubünden"),
                ("ost", "Ostschweiz"),
                ("zentr", "Zentralschweiz"),
                ("zh_sh", "Zürich Schaffhausen"),
            )
        ),
        FixedStation(
            "rsp",
            "Radio Swiss Pop",
            MUSIC_UNIT,
            "https://www.radioswisspop.ch/social-media/rsp-web.png",
        ),
        FixedStation(
            "rsj",
            "Radio Swiss Jazz",
            MUSIC_UNIT,
            "https://www.radioswissjazz.ch/social-media/rsj-web.png",
        ),
        *(
            FixedStation(
                f"rsc_{language}",
                f"Radio Swiss Classic ({language.upper()})",
                MUSIC_UNIT,
                "https://www.radioswissclassic.ch/social-media/rsc-web.png",
            )
            for language in ("de", "fr", "it")
        ),
    )
}

# the news shows of each unit; the newest bulletin of each is offered
NEWS_SHOWS: Final[dict[str, tuple[str, ...]]] = {
    "rsi": ("urn:rsi:show:radio:1864030", "urn:rsi:show:radio:703560"),
    "srf": (
        "urn:srf:show:radio:4d8995b0-8492-4e6c-b97d-1030781d815f",
        "urn:srf:show:radio:28549e81-c453-4671-92ad-cb28796d06a8",
        "urn:srf:show:radio:179ababb-4b36-40b2-951d-92d5c207fe9f",
    ),
    "rts": (
        "urn:rts:show:radio:2031524",
        "urn:rts:show:radio:1423859",
        "urn:rts:show:radio:1784426",
    ),
    "rtr": ("urn:rtr:show:radio:e0c6add1-55a2-4ae1-af09-143fd7f29a31",),
}

# the containers the topics hang under in the API, which are no topics themselves
CONTAINER_TOPICS: Final = {"SRF Audio Kategorien", "RTR Player RADIO Themen"}

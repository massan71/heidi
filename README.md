# Heidi

**The radio of Switzerland for [Music Assistant](https://music-assistant.io)**, in its four
languages: the live stations, news, shows and podcasts of RSI, SRF, RTS and RTR, with Radio Swiss
Pop, Classic and Jazz.

Heidi is unofficial and not affiliated with SRG SSR.

## What it does

| | |
|---|---|
| ⏮️ **From the start** | Tuned in too late? Play the programme on air from its beginning, on any station of RSI, SRF, RTS and RTR. |
| ⏪ **The last six hours** | Play the past programmes of a station again, also those that never become a podcast. Playback goes on into the live programme. |
| 📻 **Live** | All stations, with the regional versions of Radio SRF 1, in AAC 192 kbps or MP3 128 kbps. |
| 🎵 **What is on air** | The song with its artist, or else the programme, also while you listen to the past. |
| 📰 **News** | The newest bulletins of each language region in one folder. |
| 🎙️ **Shows and podcasts** | The archive from A to Z, by topic (SRF and RTR), trending and most played, and a search across all four broadcasters. |

The broadcaster in the language of your server comes first. Heidi speaks English, German, French
and Italian.

## Settings

The broadcasters to show, the format of the live stations, and whether the stations are added to
your library.

## Good to know

- No account is needed. What SRG SSR blocks, by region or by date, does not play here either.
- Heidi lists the newest 300 episodes of a show.
- It only talks to SRG SSR and its stream servers, through a rate limit and a cache.

## Develop

Based on the
[community provider template](https://github.com/music-assistant/community-provider-template):

```sh
uv sync
uv run pytest
uv run ruff check . && uv run mypy && uv run codespell
scripts/run.sh   # a Music Assistant server with Heidi on http://localhost:8095
```

## Licence

Apache-2.0. The programmes belong to SRG SSR.

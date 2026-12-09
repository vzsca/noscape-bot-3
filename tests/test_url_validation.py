"""Strict host parsing for user-supplied Twitch and YouTube URLs."""

import pytest

from cogs.annonce import AnnonceCog
from cogs.twitch import TwitchCog
from cogs.youtube import YouTubeCog


@pytest.mark.parametrize(
    "url",
    [
        "https://twitch.tv:443.evil.example/streamer",
        "https://twitch.tv@evil.example/streamer",
        "https://evil.example@twitch.tv/streamer",
        "https://twitch.tv:9999/streamer",
        "https://twitch.tv:not-a-port/streamer",
    ],
)
def test_twitch_urls_reject_ambiguous_authorities(url):
    assert TwitchCog._extract_twitch_login(url) is None
    assert AnnonceCog._detect_platform(url) is None


@pytest.mark.parametrize(
    "url",
    [
        "https://youtube.com:443.evil.example/@creator",
        "https://youtube.com@evil.example/@creator",
        "https://evil.example@youtube.com/@creator",
        "https://youtube.com:9999/@creator",
        "https://youtube.com:not-a-port/@creator",
    ],
)
def test_youtube_urls_reject_ambiguous_authorities(url):
    assert YouTubeCog._extract_identifier(url) is None
    assert AnnonceCog._detect_platform(url) is None


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://twitch.tv/streamer", "twitch"),
        ("https://www.twitch.tv/streamer", "twitch"),
        ("https://twitch.tv:443/streamer", "twitch"),
        ("https://youtube.com/@creator", "youtube"),
        ("https://www.youtube.com/@creator", "youtube"),
        ("https://youtube.com:443/@creator", "youtube"),
    ],
)
def test_platform_detection_accepts_canonical_hosts_and_standard_ports(url, expected):
    assert AnnonceCog._detect_platform(url) == expected

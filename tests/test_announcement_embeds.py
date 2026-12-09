"""Announcement command output stays within Discord embed limits."""

from cogs.annonce import AnnonceCog


def test_announcement_list_is_paginated_without_dropping_entries():
    announcements = [
        {
            "id": index,
            "type": "youtube" if index % 2 else "twitch",
            "source_url": "https://example.invalid/" + ("s" * 1500),
            "channel_id": 1000 + index,
            "was_live": index % 2 == 0,
            "message": "@everyone " + ("m" * 1800),
        }
        for index in range(1, 13)
    ]

    embeds = AnnonceCog._build_announcement_embeds(announcements, "Test guild")

    assert len(embeds) == 3
    assert [len(embed.fields) for embed in embeds] == [5, 5, 2]
    assert sum(len(embed.fields) for embed in embeds) == len(announcements)

    for embed in embeds:
        assert len(embed) <= 6000
        assert all(len(field.name) <= 256 for field in embed.fields)
        assert all(len(field.value) <= 1024 for field in embed.fields)


def test_announcement_list_handles_missing_optional_fields():
    embeds = AnnonceCog._build_announcement_embeds(
        [{"id": 1, "type": "youtube"}],
        "Test guild",
    )

    assert len(embeds) == 1
    assert len(embeds[0].fields) == 1
    assert "Unknown" in embeds[0].fields[0].value

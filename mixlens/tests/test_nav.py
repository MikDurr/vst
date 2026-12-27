"""Moving around the app: tabs, and the screens inside the Songs tab."""
from pathlib import Path

import pytest

TABS = ["Songs", "Stuck?", "References"]


@pytest.fixture
def ui(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parent.parent / "ui"))
    import nav
    state = {}
    monkeypatch.setattr(nav.st, "session_state", state)
    return nav, state


def test_opens_on_songs_and_goes_where_its_told(ui):
    nav, state = ui
    assert nav.resolve(TABS) == nav.HOME
    nav.request(nav.STUCK)
    assert nav.resolve(TABS) == nav.STUCK == nav.resolve(TABS)


def test_songs_tab_leads_back_from_a_song(ui):
    nav, state = ui
    nav.request(nav.SONG, "Fantasy", "v1")
    assert nav.resolve(TABS) == nav.SONG == nav.resolve(TABS)      # and it stays there on later runs
    assert state["page"] is None and state["cmp_song"] == "Fantasy" and state["cmp_version"] == "v1"
    state["page"] = nav.HOME                                       # the click
    assert nav.resolve(TABS) == nav.HOME


def test_opening_a_song_shows_its_latest_version(ui):
    nav, state = ui
    state["cmp_version"] = "v1"                                    # left over from another song
    nav.request(nav.SONG, "RoundAbout")
    assert "cmp_version" not in state


def test_a_tab_that_went_away_falls_back_to_songs(ui):
    nav, state = ui
    state["page"] = "Regret"
    assert nav.resolve(TABS) == nav.HOME

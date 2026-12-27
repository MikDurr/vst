"""Which screen is showing. The top bar holds the tabs; one song's page and the add-a-mix form are
screens inside the Songs tab, so there's a single place to find, open and add songs."""
from __future__ import annotations

import streamlit as st

import widgets

HOME, STUCK, CONSISTENCY, REFERENCES, REGRET = "Songs", "Stuck?", "Consistency", "References", "Regret"
SONG, ADD = "song", "add"
INSIDE = (SONG, ADD)
TARGET, SCREEN = "nav_target", "_songs_screen"


def request(screen: str, song: str | None = None, version: str | None = None) -> None:
    """Ask for a screen on the next run (a widget's state can't change once it's drawn). Opening a song
    shows its latest version unless one is named."""
    if song:
        widgets.set_current_song(song)
        st.session_state["cmp_song"] = song
        if version:
            st.session_state["cmp_version"] = version
        else:
            st.session_state.pop("cmp_version", None)
    st.session_state[TARGET] = screen


def go(screen: str, song: str | None = None, version: str | None = None) -> None:
    request(screen, song, version)
    st.rerun()


def resolve(tabs: list[str]) -> str:
    """Call before the top bar is drawn. Returns the screen to show. Inside the Songs tab no tab is
    selected, so clicking Songs counts as a click and leads back to the list."""
    s = st.session_state
    target = s.pop(TARGET, None)
    if target in INSIDE:
        s["page"], s[SCREEN] = None, target
    elif target in tabs:
        s["page"] = target
    if s.get("page") not in tabs and not (s.get("page") is None and s.get(SCREEN) in INSIDE):
        s["page"] = HOME
    if s["page"] is not None:
        s.pop(SCREEN, None)
    return s["page"] or s[SCREEN]

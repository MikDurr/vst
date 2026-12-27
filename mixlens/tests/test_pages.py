"""The pages, drawn for real on a throwaway project: the states a new or half-finished song goes through."""
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).parent.parent
SR = 44100


def _app(root, screen, song):
    """What app.py does, for one project folder."""
    from pathlib import Path

    import streamlit as st

    import nav
    import widgets
    from mixlens.config import load_config
    from mixlens.db.repo import Repo
    from views import analyze, compare, library, stuck

    widgets.keep_state()
    if "started" not in st.session_state:
        st.session_state["started"] = True
        nav.request(screen, song)
    shown = nav.resolve([nav.HOME, nav.STUCK, nav.REFERENCES])
    st.session_state["shown"] = shown
    st.radio("Page", [nav.HOME, nav.STUCK, nav.REFERENCES], key="page")
    page = {nav.HOME: library, nav.SONG: compare, nav.ADD: analyze, nav.STUCK: stuck}[shown]
    page.render(Repo(Path(root) / "t.db"), load_config(Path(root) / "config.yaml"), Path(root))


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "ui"))
    (tmp_path / "config.yaml").write_text((ROOT / "config.yaml").read_text())
    (tmp_path / "mixes").mkdir()
    return tmp_path


def _open(project, screen, song=None):
    at = AppTest.from_function(_app, args=(str(project), screen, song), default_timeout=60).run()
    assert not at.exception, at.exception
    return at


def _text(at):
    return " ".join(e.value for e in [*at.markdown, *at.caption, *at.warning, *at.error])


def _save(project, song="demo", version="v1"):
    d = project / "mixes" / song
    d.mkdir(exist_ok=True)
    (d / "song.yaml").write_text(f"song: {song}\nstyle: ''\nbpm: 120\n")
    sf.write(d / f"{song}__{version}__mix.wav", np.random.default_rng(0).normal(0, .05, (SR * 2, 2)), SR)


def _click(at, label):
    next(b for b in at.button if b.label == label).click()
    at.run()
    assert not at.exception, at.exception
    return at


def test_empty_library_leads_to_the_add_form_and_back(project):
    at = _open(project, "Songs")
    assert "No songs yet" in _text(at)
    assert _click(at, "Add a song").session_state["shown"] == "add"
    assert _click(at, "← All songs").session_state["shown"] == "Songs"


def test_a_saved_song_is_listed_and_can_be_analyzed_from_its_page(project):
    _save(project)
    at = _open(project, "Songs")
    assert "Not analyzed yet" in _text(at)
    _click(at, "Open")
    assert at.session_state["shown"] == "song" and "saved but not analyzed yet" in _text(at)
    assert any(b.label == "Analyze v1" for b in at.button)


def test_adding_a_version_comes_back_to_the_same_song(project):
    _save(project)
    at = _click(_open(project, "song", "demo"), "Add a version")
    assert at.session_state["shown"] == "add" and at.session_state["up_song_pick"] == "demo" and at.session_state["up_version"] == "v2"
    assert _click(at, "← Back to demo").session_state["shown"] == "song"


def test_deleting_needs_a_tick_and_only_removes_that_version(project):
    _save(project)
    _save(project, version="v2")
    at = _open(project, "song", "demo")
    assert next(b for b in at.button if b.label == "Delete this version").disabled
    next(c for c in at.checkbox if c.label == "Yes, delete v2").check()
    _click(at.run(), "Delete this version")
    assert at.session_state["shown"] == "song" and at.session_state["cmp_version"] == "v1"
    assert [p.name for p in (project / "mixes" / "demo").glob("*.wav")] == ["demo__v1__mix.wav"]


def _bounces(folder, skip=()):
    folder.mkdir()
    rng = np.random.default_rng(1)
    parts = {n: rng.normal(0, .03, (SR * 8, 2)) for n in ("bass", "synths", "drums")}
    for name, x in {**parts, "dry": sum(parts.values())}.items():
        if name not in skip:
            sf.write(folder / f"{name}.wav", x, SR, subtype="FLOAT")
    return str(folder)


def test_stuck_runs_on_a_folder_with_the_songs_tempo(project):
    _save(project)
    at = _open(project, "Stuck?", "demo")
    at.text_input(key="stk_folder").set_value(_bounces(project / "groups")).run()
    assert next(t for t in at.text_input if t.label == "BPM").value == "120"
    _click(at, "Find what's crowding it")
    assert "demo, bars 1 to 4" in " ".join(s.value for s in at.subheader)


def test_stuck_explains_what_is_missing(project):
    at = _open(project, "Stuck?")
    at.text_input(key="stk_folder").set_value(_bounces(project / "no_dry", skip=("dry",))).run()
    assert "dry.wav is missing" in _text(at) and next(b for b in at.button if b.label.startswith("Find")).disabled
    at.text_input(key="stk_folder").set_value(_bounces(project / "no_bass", skip=("bass",))).run()
    assert "don't add up" in _text(_click(at, "Find what's crowding it"))

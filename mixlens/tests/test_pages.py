"""The pages, drawn for real on a throwaway project: the states a new or half-finished song goes through."""
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
import yaml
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
    assert "A part is missing" in _text(_click(at, "Find what's crowding it"))


def test_stuck_lists_background_sounds_apart_from_the_groups(project):
    folder = _bounces(project / "groups", skip=("bass", "drums", "dry"))
    sf.write(project / "groups" / "misc.wav", np.zeros((SR * 8, 2)), SR, subtype="FLOAT")
    sf.write(project / "groups" / "dry.wav", sf.read(project / "groups" / "synths.wav")[0], SR, subtype="FLOAT")
    at = _open(project, "Stuck?")
    at.text_input(key="stk_folder").set_value(folder).run()
    assert "Found 1 group: synths. Background sounds, which won't be judged: misc." in _text(at)
    assert next(b for b in at.button if b.label.startswith("Find")).disabled      # one real part is nothing to compare


def _ride_folder(folder, names=("vocals", "music")):
    """A vocal 3.4 dB louder in bars 9-12 of 24, one second to the bar."""
    folder.mkdir()
    rng, n = np.random.default_rng(3), 24 * SR
    parts = {k: rng.normal(0, .03, (n, 1)).repeat(2, axis=1) for k in names}
    parts["vocals"][8 * SR:12 * SR] *= 10 ** (3.4 / 20)
    for name, x in {**parts, "dry": sum(parts.values())}.items():
        sf.write(folder / f"{name}.wav", x, SR, subtype="FLOAT")
    (folder / "song.yaml").write_text("song: Mine\nbpm: 240\nfirst_bar: 1\n")
    return folder


def test_stuck_shows_rides_and_remembers_what_is_on_purpose(project):
    """Mark a ride on purpose, undo it, then say where the vocal sits best: each is saved and shows at once."""
    folder = _ride_folder(project / "rides")
    saved = lambda: (yaml.safe_load((folder / "song.yaml").read_text())).get("vocal_rides")
    at = _open(project, "Stuck?")
    at.text_input(key="stk_folder").set_value(str(folder)).run()
    _click(at, "Find what's crowding it")
    assert "Down 2.5 dB" in _text(at) and "Bars 9-12" in _text(at) and "Nothing stands out" not in _text(at)

    _click(at, "This is on purpose")
    assert saved() == {"leave_alone": [[9, 12]]}
    assert "Left alone: bars 9-12 (on purpose)" in _text(at) and "steady distance" in _text(at) and "Down 2.5 dB" not in _text(at)
    _click(at, "Undo")
    assert saved() is None and "Down 2.5 dB" in _text(at)

    box = lambda: next(t for t in at.text_input if t.label.startswith("Where does the vocal sit best"))
    box().set_value("9-12").run()
    assert saved() == {"target_bars": [9, 12]} and "Up 2.5 dB" in _text(at) and box().value == "9-12"
    box().set_value("nine").run()
    assert "should look like 61-76" in _text(at) and saved() == {"target_bars": [9, 12]} and box().value == "9-12"
    box().set_value("").run()
    assert saved() is None and "Down 2.5 dB" in _text(at) and not at.exception


def test_stuck_without_a_vocal_never_mentions_rides(project):
    at = _open(project, "Stuck?")
    at.text_input(key="stk_folder").set_value(_bounces(project / "groups")).run()
    _click(at, "Find what's crowding it")
    assert not any("sit best" in t.label for t in at.text_input)


def test_vocal_tab_starts_from_your_sound_and_keeps_what_you_pick(project, monkeypatch):
    """The dials open on the usual sound, a change is saved for that song only, and it can become the usual one."""
    from streamlit.testing.v1.element_tree import ButtonGroup

    from mixlens.db.repo import Repo
    from mixlens.types import FeatureRow

    def picked(self):        # AppTest can't replay a pick-one segmented control by itself
        chosen = self.value if isinstance(self.value, list) else [self.value]
        return [[o.content for o in self.proto.options].index(self.format_func(v).content) for v in chosen]
    monkeypatch.setattr(ButtonGroup, "indices", property(picked))
    repo = Repo(project / "t.db")

    def tab(root):
        from pathlib import Path

        from mixlens.config import load_config
        from mixlens.db.repo import Repo
        from views import vocal_chain
        vocal_chain.render(Repo(Path(root) / "t.db"), load_config(Path(root) / "config.yaml"), Path(root), "demo", "v1", 1, False)

    for i in range(10):
        rid = repo.upsert_ref(f"r{i}.wav", "", "", f"r{i}", f"h{i}", "")
        repo.insert_features("ref", rid, [FeatureRow("vc_steady", .16 + i * .02), FeatureRow("vir_med", -9.0 + i), FeatureRow("csi", .5 + i * .03)])
    _save(project)
    vid = repo.upsert_version("demo", "v1", "h", "c")
    assert vid == 1
    repo.insert_features("version", vid, [FeatureRow("vc_steady", .17), FeatureRow("vir_med", -14.0), FeatureRow("csi", .6), FeatureRow("vc_wet", -8.0),
                                          FeatureRow("ret_low", 6.0)])
    at = AppTest.from_function(tab, args=(str(project),), default_timeout=60).run()
    assert not at.exception, at.exception
    text = _text(at)
    assert "Clean up the reverb" in text and "Bring it up a little" in text and "past understated" in text

    level = next(b for b in at.get("button_group") if b.key == "vc_sound_demo_level")
    level.set_value(["high"]).run()
    assert repo.vocal_sound("demo")["level"] == "high" and repo.vocal_sound("other")["level"] == "low"
    next(b for b in at.button if b.label == "Use this sound for every song").click().run()
    assert not at.exception and repo.vocal_sound("other")["level"] == "high"

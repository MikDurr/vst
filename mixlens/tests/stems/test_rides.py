"""Vocal rides on short synthetic bounces. One bar is one second (240 BPM), 24 bars, so six blocks of four."""
import io
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf
import yaml

from mixlens import pipeline
from mixlens.io.ingest import save_sections, save_stems
from mixlens.stems.report import read_settings, render_text, run
from mixlens.stems.rides import STEADY, make_spans, save_ride_settings, vocal_names

SR, BARS = 44100, 24
N = SR * BARS


def noise(seed, lo=300, hi=5000, rms=0.05):
    spec, f = np.fft.rfft(np.random.default_rng(seed).standard_normal(N)), np.fft.rfftfreq(N, 1 / SR)
    spec[(f < lo) | (f >= hi)] = 0
    x = np.fft.irfft(spec, N)
    return x * rms / np.sqrt(np.mean(x ** 2))


def louder(x, db, first, last):
    """`x` with bars `first` to `last` turned up by `db`."""
    x = x.copy()
    x[(first - 1) * SR: last * SR] *= 10 ** (db / 20)
    return x


def band():
    """A steady vocal over steady guitars and synths."""
    return {"vocals": noise(1), "guitars": noise(2), "synths": noise(3)}


def go(folder, groups, cfg, bars=None, **settings):
    folder.mkdir(exist_ok=True)
    for name, x in {**groups, "dry": sum(groups.values())}.items():
        sf.write(folder / f"{name}.wav", np.stack([x, x], axis=1), SR, subtype="FLOAT")
    (folder / "song.yaml").write_text(yaml.dump({"song": "T", "bpm": 240, "vocal_rides": settings}))
    return run(folder, cfg, bars=bars)


def moves(rep):
    return [(r.first, r.last, r.move) for r in rep.rides.rides]


def test_a_steady_vocal_has_nothing_to_ride(tmp_path, cfg):
    rep = go(tmp_path, band(), cfg)
    assert moves(rep) == [] and STEADY in render_text(rep)


def test_a_buried_vocal_goes_up_first_and_the_rides_stay(tmp_path, cfg):
    g = band()
    g["vocals"] = louder(g["vocals"], 3, 9, 12)
    fine, buried = (go(tmp_path / str(db), {**g, "vocals": g["vocals"] * 10 ** (db / 20)}, cfg) for db in (0, -7))
    assert fine.rides.whole == 0 and buried.rides.whole >= 3 and "Turn the whole vocal up" in render_text(buried)
    assert [m[:2] for m in moves(fine)] == [m[:2] for m in moves(buried)] == [(9, 12)]


def test_quieter_music_never_turns_the_vocal_down(tmp_path, cfg):
    """It's easier to hear there, but no louder than anywhere else, so a cut would only make it soft."""
    g = {k: louder(x, 0 if k == "vocals" else -5, 9, 12) for k, x in band().items()}
    assert moves(go(tmp_path, g, cfg)) == []


def test_a_cut_stops_at_the_vocals_own_usual_level(tmp_path, cfg):
    g = {k: louder(x, 1.5 if k == "vocals" else -5, 9, 12) for k, x in band().items()}
    assert moves(go(tmp_path, g, cfg)) == [(9, 12, -1.5)]


def test_a_part_that_moves_into_the_vocals_range_is_named(tmp_path, cfg):
    """The music is as loud as before by its level, but the synths now sit right on the words."""
    away, on = noise(6, 6000, 14000, 0.05), noise(7, 1000, 3500, 0.05)
    synths = away.copy()
    synths[8 * SR: 12 * SR] = on[8 * SR: 12 * SR]
    rep = go(tmp_path, {"vocals": noise(1), "guitars": noise(2, rms=0.015), "synths": synths}, cfg)
    ride, = rep.rides.rides
    assert (ride.first, ride.last) == (9, 12) and ride.move > 0 and "covers it most is the synths" in ride.why


def test_music_too_dense_for_a_ride_says_what_to_cut(tmp_path, cfg):
    g = band()
    rep = go(tmp_path, {**g, "synths": louder(g["synths"], 14, 9, 12)}, cfg)
    ride, = rep.rides.rides
    assert ride.move == 4.0 and any("also cut the synths about" in n for n in ride.notes) and ride.after < rep.rides.aim


def test_louder_music_gets_a_ride_up_and_the_blame(tmp_path, cfg):
    g = band()
    rep = go(tmp_path, {"vocals": g["vocals"], "music": louder(g["guitars"], 4, 9, 12)}, cfg)
    assert moves(rep) == [(9, 12, 4.0)]
    assert "music is 4 dB louder" in rep.rides.rides[0].why and "vocal stays put" in rep.rides.rides[0].why


def test_a_louder_vocal_gets_a_ride_down_and_the_blame(tmp_path, cfg):
    g = band()
    rep = go(tmp_path, {**g, "vocals": louder(g["vocals"], 3, 9, 12)}, cfg)
    (first, last, move), = moves(rep)
    assert (first, last) == (9, 12) and -3 <= move <= -2.5 and "vocal itself is 3 dB louder" in rep.rides.rides[0].why
    assert rep.rides.rides[0].confidence == "high"


def test_a_sub_on_its_own_is_not_a_vocal_problem(tmp_path, cfg):
    sub = louder(noise(4, 30, 60, 1e-6), 118, 9, 12)            # about as loud as it gets, only in those bars
    rep = go(tmp_path, {**band(), "sub": sub}, cfg)
    assert moves(rep) == []


def test_a_quieter_vocal_part_is_left_alone_unless_it_is_lost(tmp_path, cfg):
    g = band()
    g["vocals"] = louder(g["vocals"] * 2, -10, 9, 12)
    rep = go(tmp_path / "soft", g, cfg)
    assert moves(rep) == [] and rep.rides.quiet == [(9, 12)]
    assert "Left alone: bars 9-12 (a quieter vocal part)." in render_text(rep)
    lost = go(tmp_path / "lost", {**g, "vocals": louder(g["vocals"], -5, 9, 12)}, cfg)
    assert [(a, b) for a, b, m in moves(lost) if m > 0] == [(9, 12)] and not lost.rides.quiet


def test_a_drift_on_purpose_is_left_alone(tmp_path, cfg):
    g = band()
    g["vocals"] = louder(louder(g["vocals"], 3, 9, 12), 3, 21, 24)
    rep = go(tmp_path, g, cfg, leave_alone=[[9, 12]])
    assert [m[:2] for m in moves(rep)] == [(21, 24)] and rep.rides.on_purpose == [(9, 12)]


def test_target_bars_move_the_target(tmp_path, cfg):
    g = band()
    g["vocals"] = louder(g["vocals"], 3, 9, 12)
    rep = go(tmp_path, g, cfg, target_bars=[9, 12])
    assert [(a, b) for a, b, _m in moves(rep)] == [(1, 8), (13, 24)] and all(m > 0 for *_s, m in moves(rep))
    assert "vocal itself is 3 dB quieter" in rep.rides.rides[0].why and "bars 9-12" in render_text(rep)


def test_bars_only_limit_what_is_shown(tmp_path, cfg):
    g = band()
    g["vocals"] = louder(g["vocals"], 3, 9, 12)
    assert [m[:2] for m in moves(go(tmp_path, g, cfg, bars=(11, 20)))] == [(11, 12)]
    elsewhere = go(tmp_path, g, cfg, bars=(1, 4))
    assert moves(elsewhere) == [] and "in these bars" in elsewhere.rides.message


def test_too_little_song_says_so(tmp_path, cfg):
    g = band()
    g["vocals"][8 * SR:] = 0
    assert "isn't enough of the song" in go(tmp_path, g, cfg).rides.message


def test_a_ride_up_mentions_a_clash_with_the_vocal(tmp_path, cfg):
    g = {"vocals": noise(1), "guitars": noise(2, 80, 250), "synths": noise(3, 6000, 12000)}
    crowd = louder(noise(5, 300, 5000, 1e-6), 97, 9, 12)       # guitars as loud as the vocal, right on top of it
    rep = go(tmp_path, {**g, "guitars": louder(g["guitars"], 6, 9, 12) + crowd, "synths": louder(g["synths"], 6, 9, 12)}, cfg)
    ride, = rep.rides.rides
    assert ride.move > 0 and any("is a clash with the vocal" in n for n in ride.notes)


def test_vocals_are_known_by_name(cfg):
    names = ["lead", "background_vocals", "lead vox", "bgv", "drums", "chops", "invoice", "vocoder"]
    assert vocal_names(names, cfg) == ["background_vocals", "lead vox", "bgv", "vocoder"]
    assert vocal_names(names, cfg, ["Chops", "lead_vox"]) == ["lead vox", "chops"]


def test_three_files_give_rides_and_no_clash_talk(tmp_path, cfg):
    g = band()
    rep = go(tmp_path, {"vocals": louder(g["vocals"], 3, 9, 12), "music": g["guitars"]}, cfg)
    assert len(moves(rep)) == 1 and rep.findings == [] and rep.skipped
    text = render_text(rep)
    assert "Only the vocal rides were checked" in text and "Nothing stands out" not in text


def test_no_vocal_no_rides(tmp_path, cfg):
    g = band()
    rep = go(tmp_path, {"guitars": g["guitars"], "synths": g["synths"]}, cfg)
    assert rep.rides is None and not rep.skipped and "ride" not in render_text(rep).lower()


def test_blocks_start_again_at_sections_and_split_at_left_alone_bars():
    assert make_spans(1, 16, [(1, 6), (7, 16)], [], 4) == [(1, 4), (5, 6), (7, 10), (11, 14), (15, 16)]
    # a range left alone splits the block it cuts through, and the blocks after it stay where they were
    assert make_spans(1, 12, [], [(6, 7)], 4) == [(1, 4), (5, 5), (6, 7), (8, 8), (9, 12)]


@pytest.mark.parametrize("raw, said", [({"target_bars": 13}, "target_bars"), ({"leave_alone": [[9]]}, "leave_alone"), ("yes", "vocal_rides")])
def test_a_typo_in_the_settings_is_said_not_a_crash(tmp_path, raw, said):
    (tmp_path / "song.yaml").write_text(yaml.dump({"song": "T", "vocal_rides": raw}))
    assert said in read_settings(tmp_path).rides.problems[0]


def test_the_app_keeps_ride_settings_when_it_rewrites_song_yaml(tmp_path):
    keep = {"target_bars": [13, 28], "leave_alone": [[89, 108]], "vocal_groups": ["vocals", "chops"]}
    wav = io.BytesIO()
    sf.write(wav, np.zeros((SR, 2)), SR, format="WAV")
    folder = save_stems(tmp_path, "T", "v1", "", 120, {"mix": wav.getvalue()})
    yml = folder / "song.yaml"
    yml.write_text(yaml.dump({**yaml.safe_load(yml.read_text()), "vocal_rides": keep}))
    save_stems(tmp_path, "T", "v2", None, 100, {"mix": wav.getvalue()})
    save_sections(folder, {"verse": (1, 8)})
    pipeline._detect_bpm(folder, SimpleNamespace(mix=np.zeros((2, SR)), sr=SR))
    pipeline._mark_instrumental(folder)
    assert yaml.safe_load(yml.read_text())["vocal_rides"] == keep


def test_saving_a_choice_keeps_everything_else(tmp_path):
    yml = tmp_path / "song.yaml"
    yml.write_text(yaml.dump({"song": "Señorita", "bpm": 90, "vocal_rides": {"vocal_groups": ["chops"], "target_bars": [1, 4]}}, allow_unicode=True))
    save_ride_settings(yml, None, [(9, 12)])
    s = read_settings(tmp_path)
    assert (s.song, s.bpm, s.rides.vocal_groups, s.rides.target_bars, s.rides.leave_alone) == ("Señorita", 90, ["chops"], None, [(9, 12)])
    yml.write_text("song: T\nbpm: 90\n")
    save_ride_settings(yml, (1, 4), [])
    save_ride_settings(yml, None, [])
    assert yaml.safe_load(yml.read_text()) == {"song": "T", "bpm": 90}          # cleared again, nothing left behind

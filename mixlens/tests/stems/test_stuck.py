"""Stuck mode on short synthetic bounces (stem-mode-spec.md, section 8). One bar is one second here
(240 BPM), 16 bars, with the trouble in bars 9-12 unless a test says otherwise."""
import numpy as np
import pytest
import soundfile as sf

from mixlens.stems.loader import check_group_set, load_group_set
from mixlens.stems.report import NOTHING, read_settings, render_text, run

SR, BARS = 44100, 16
N = SR * BARS
YAML = "song: Test\nbpm: 240\n"


def noise(lo, hi, rms, seed, bars=(1, BARS)):
    """Band-limited noise at a set level, playing only over `bars` (inclusive)."""
    spec = np.fft.rfft(np.random.default_rng(seed).standard_normal(N))
    f = np.fft.rfftfreq(N, 1 / SR)
    spec[(f < lo) | (f >= hi)] = 0
    x = np.fft.irfft(spec, N)
    x *= rms / np.sqrt(np.mean(x ** 2))
    gate = np.zeros(N)
    gate[(bars[0] - 1) * SR: bars[1] * SR] = 1
    return x * gate


def quiet_band():
    """Four parts, each in its own range and steady all song: a clean arrangement."""
    return {"bass": noise(70, 130, 0.05, 1), "guitars": noise(700, 1500, 0.05, 2),
            "synths": noise(2500, 5000, 0.05, 3), "drums": noise(7000, 14000, 0.05, 4)}


def bounce(folder, groups, reverb=None, dry=None, yaml=YAML):
    """Write a folder of bounces the way Logic would, as float WAVs."""
    dry = sum(groups.values()) if dry is None else dry
    files = {**groups, "dry": dry, "full": dry + (0 if reverb is None else reverb)}
    for name, x in files.items():
        sf.write(folder / f"Test__v1__{name}.wav", np.stack([x, x], axis=1), SR, subtype="FLOAT")
    (folder / "song.yaml").write_text(yaml)
    return folder


def test_one_loud_part_is_the_culprit(tmp_path, cfg):
    g = quiet_band()
    g["guitars"] = g["guitars"] + noise(270, 330, 0.12, 5, (9, 12))
    rep = run(bounce(tmp_path, g), cfg)
    top = rep.findings[0]
    assert top.groups[0] == "guitars" and "One culprit" in top.verdict and top.fix.cut == ["guitars"]
    assert (top.first, top.last) == (9, 12) and top.low <= 300 <= top.high and top.confidence == "high"


def test_four_equal_parts_are_a_buildup(tmp_path, cfg):
    g = {k: v + noise(270, 330, 0.08, 10 + i, (9, 12)) for i, (k, v) in enumerate(quiet_band().items())}
    found = [f for f in run(bounce(tmp_path, g), cfg).findings if f.title.startswith("Buildup")]
    assert found and (found[0].first, found[0].last) == (9, 12) and found[0].low <= 300 <= found[0].high
    assert "No single culprit" in found[0].verdict and len(found[0].fix.cut) == 2


def test_two_parts_sharing_a_band_clash(tmp_path, cfg):
    g = quiet_band()
    g["guitars"] = g["guitars"] + noise(360, 440, 0.12, 20, (9, 12))
    g["synths"] = g["synths"] + noise(360, 440, 0.12, 21, (9, 12))
    rep = run(bounce(tmp_path, g), cfg)
    top = rep.findings[0]
    assert set(top.groups[:2]) == {"guitars", "synths"} and (top.first, top.last) == (9, 12)
    assert top.low <= 400 <= top.high and top.high <= 600
    assert len(rep.findings) == 1                      # the zone and the clash are one problem, said once


def test_a_clicky_kick_is_still_the_kick(tmp_path, cfg):
    g = quiet_band()
    t = np.arange(int(0.03 * SR)) / SR
    kick, click = np.zeros(N), np.sin(2 * np.pi * 8000 * t) * np.exp(-t / 0.008)
    for i in range(BARS * 4):
        s = int(i * SR / 4)
        kick[s: s + len(t)] += click * (0.9 if 32 <= i < 48 else 0.05)
    rep = run(bounce(tmp_path, {**g, "kick": kick, "drums": g["drums"] * 0.4}), cfg)
    air = [f for f in rep.findings if f.high > 6000]
    assert air and air[0].groups[0] == "kick" and air[0].fix.cut == ["kick"]
    assert "hat" not in render_text(rep, details=True).lower()


def test_kick_and_bass_get_ducking_not_eq(tmp_path, cfg):
    t = np.arange(int(0.2 * SR)) / SR
    thump, kick = np.sin(2 * np.pi * 80 * t) * np.exp(-t / 0.08), np.zeros(N)
    for i in range(BARS * 2):
        s = int(i * SR / 2)
        kick[s: s + len(t)] += 0.4 * thump
    g = {**quiet_band(), "kick": kick, "bass": noise(65, 100, 0.2, 30)}
    found = [f for f in run(bounce(tmp_path, g), cfg).findings if set(f.groups[:2]) == {"kick", "bass"}]
    assert found and "Duck the bass" in found[0].fix.text and found[0].fix.cut == ["bass"]


def test_a_missing_group_stops_with_the_likely_cause(tmp_path, cfg):
    g = quiet_band()
    dry = sum(g.values())
    del g["bass"]
    with pytest.raises(ValueError, match=r"don't add up to `dry`.*bass range.*a group is missing"):
        run(bounce(tmp_path, g, dry=dry), cfg)


def _group_arrays():
    g = {k: np.stack([v, v]) for k, v in quiet_band().items()}
    g["vocals"] = np.stack([noise(300, 3000, 0.03, 9, (6, 9))] * 2)      # only plays in the middle
    return {**g, "dry": sum(g.values())}


@pytest.mark.parametrize("seconds", [3, -1])
def test_bounces_may_end_at_different_points(cfg, seconds):
    a = _group_arrays()
    for k in a:
        if k != "dry":
            a[k] = np.pad(a[k], ((0, 0), (0, seconds * SR))) if seconds > 0 else a[k][:, :seconds * SR]
    a["dry"] = a["dry"] if seconds > 0 else np.pad(a["dry"], ((0, 0), (0, 2 * SR)))
    gs = check_group_set(a, SR, cfg)
    assert gs.dry.shape == gs.groups["vocals"].shape == gs.groups["bass"].shape


def test_a_different_start_point_still_stops(cfg):
    a = _group_arrays()
    a["bass"] = a["bass"][:, 2 * SR:]
    with pytest.raises(ValueError, match=r"same point as `dry`: `bass` starts 2\.0 s later\. Bounce"):
        check_group_set(a, SR, cfg)


def _ducked():
    """A band whose bass drops 12 dB on every kick, bounced as groups that don't duck. -> (groups + dry, true bass)"""
    g = {k: np.stack([v, v]) for k, v in quiet_band().items()}
    t = np.arange(N) / SR % 0.5
    g["kick"] = np.stack([0.4 * np.sin(2 * np.pi * 50 * t) * np.exp(-12 * t)] * 2)
    bass = g["bass"] * 10 ** (-12 * np.minimum(t / 0.004, 1) * np.exp(-t / 0.1) / 20)
    g["bass"] = g["bass"] * 4
    return {**g, "dry": sum(v for k, v in g.items() if k != "bass") + bass * 4}, bass * 4


def test_ducking_lost_by_soloing_is_put_back(cfg):
    a, bass = _ducked()
    gs = check_group_set(a, SR, cfg)
    assert any("ducking" in n and "bass by up to" in n and "kick by" not in n for n in gs.notes)
    assert gs.residual_db < -30 and np.std(gs.groups["bass"] - bass) < 0.1 * np.std(bass)


def test_ducking_does_not_hide_a_missing_group(cfg):
    a, _ = _ducked()
    with pytest.raises(ValueError, match="group is missing"):
        check_group_set({k: v for k, v in a.items() if k != "kick"}, SR, cfg)


def test_full_minus_dry_is_the_reverb(tmp_path, cfg):
    verb = noise(200, 4000, 0.02, 40)
    gs = load_group_set(bounce(tmp_path, quiet_band(), reverb=verb), cfg)
    assert np.max(np.abs(gs.verb[0] - verb)) < 1e-6
    assert "reverb" in gs.parts


def test_no_reverb_is_said_not_reported_on(tmp_path, cfg):
    rep = run(bounce(tmp_path, quiet_band()), cfg)
    assert any("No reverb found" in n for n in rep.notes)


def test_a_clean_mix_has_no_findings(tmp_path, cfg):
    rep = run(bounce(tmp_path, quiet_band(), reverb=noise(300, 5000, 0.004, 41)), cfg)
    assert rep.findings == [] and NOTHING in render_text(rep)


def test_first_bar_and_bar_filter(tmp_path, cfg):
    g = quiet_band()
    g["guitars"] = g["guitars"] + noise(270, 330, 0.12, 5, (9, 12))
    folder = bounce(tmp_path, g, yaml=YAML + "first_bar: 61\n")
    assert (run(folder, cfg).findings[0].first, run(folder, cfg).findings[0].last) == (69, 72)
    assert run(folder, cfg, bars=(61, 66)).findings == []
    # still judged against the whole song when only the bad bars are asked about
    assert run(folder, cfg, bars=(69, 72)).findings[0].groups[0] == "guitars"


def test_sample_rates_must_match(tmp_path, cfg):
    bounce(tmp_path, quiet_band())
    sf.write(tmp_path / "Test__v1__bass.wav", np.zeros((48000, 2)), 48000)
    with pytest.raises(ValueError, match="different sample rates"):
        run(tmp_path, cfg)


def test_sections_come_from_bars_or_the_apps_seconds(tmp_path):
    (tmp_path / "song.yaml").write_text("song: T\nbpm: 120\nsection_bars: {verse: [1, 8], chorus: [9, 16]}\n")
    assert read_settings(tmp_path).sections == {"verse": (1, 8), "chorus": (9, 16)}
    (tmp_path / "song.yaml").write_text("song: T\nbpm: 120\nsections: {verse: [0.0, 16.0], chorus: [16.0, 32.0]}\n")
    assert read_settings(tmp_path).sections == {"verse": (1, 8), "chorus": (9, 16)}

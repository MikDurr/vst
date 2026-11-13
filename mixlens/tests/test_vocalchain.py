"""Vocal chain measurements on synthetic vocals with known answers."""
import numpy as np

from mixlens.compare.vocalchain import DIFFERS, IN_LINE, PINNED, build_vocal_chain, note_value
from mixlens.features.vocalchain import delay, tuning, width

SR = 22050


def voice(midi_notes, note_s=0.45, glide_s=0.0, vibrato_cents=0.0, detune_cents=0.0, seed=0):
    """A buzzy harmonic 'voice' singing `midi_notes`, sliding `glide_s` between them."""
    rng = np.random.default_rng(seed)
    per = int(note_s * SR)
    pitch = []
    for i, m in enumerate(midi_notes):
        seg = np.full(per, m + detune_cents * rng.uniform(-1, 1) / 100)
        g = int(glide_s * SR)
        if i and g:
            seg[:g] = np.linspace(midi_notes[i - 1], m, g)
        pitch.append(seg)
    pitch = np.concatenate(pitch)
    t = np.arange(len(pitch)) / SR
    pitch = pitch + vibrato_cents / 100 * np.sin(2 * np.pi * 5.5 * t)
    f0 = 440 * 2 ** ((pitch - 69) / 12)
    phase = 2 * np.pi * np.cumsum(f0) / SR
    return sum(np.sin(k * phase) / k for k in range(1, 8)).astype(np.float32) * 0.2


def feats(rows):
    return {r.feature: r.value for r in rows}


MELODY = [60, 62, 64, 65, 67, 65, 64, 62] * 6


def test_hard_tuning_reads_tight_and_snappy():
    hard = feats(tuning(voice(MELODY), SR))
    natural = feats(tuning(voice(MELODY, glide_s=0.15, vibrato_cents=35, detune_cents=25), SR))
    assert hard["vc_tune_dev"] < 6 < natural["vc_tune_dev"]
    assert hard["vc_tune_snap"] > 0.8 > natural["vc_tune_snap"]
    assert hard.get("vc_glide", 0) < natural["vc_glide"]


def test_tuning_ignores_a_song_tuned_off_440():
    off = feats(tuning(voice([m + 0.3 for m in MELODY]), SR))  # everything 30 cents sharp
    assert off["vc_tune_dev"] < 6


def test_delay_repeats_are_found_after_phrases():
    phrase = voice([60, 62, 64, 62], note_s=0.4)
    gap = np.zeros(int(1.6 * SR), dtype=np.float32)
    dry = np.concatenate([np.concatenate([phrase, gap]) for _ in range(10)])
    d = int(0.375 * SR)
    wet = dry.copy()
    wet[d:] += 0.3 * dry[:-d]
    found = feats(delay(wet, SR))
    assert abs(found["vc_delay_ms"] - 375) <= 30
    assert feats(delay(dry, SR))["vc_delay_ms"] == 0


def test_width_mono_vs_doubled():
    v = voice(MELODY)
    mono = feats(width(np.stack([v, v]), SR))["vc_width"]
    double = voice(MELODY, detune_cents=12, seed=3)
    wide = feats(width(np.stack([v, 0.8 * double[: len(v)]]), SR))["vc_width"]
    assert mono < -40 and wide > mono + 20


def test_report_flags_differences_and_respects_pins():
    refs = [{("vc_tune_dev", ""): 12.0 + i, ("vc_sib", ""): 10.0 + i * 0.5, ("vc_ltas", "1000Hz"): 0.0,
             ("vc_width", ""): -10.0 + i} for i in range(6)]
    yours = {("vc_tune_dev", ""): 4.0, ("vc_sib", ""): 18.0, ("vc_ltas", "1000Hz"): 0.0, ("vc_width", ""): -8.0}
    r = build_vocal_chain(yours, refs, pins={"tuning"})
    by = {s.stage.key: s for s in r.stages}
    assert by["tuning"].verdict == PINNED and not by["tuning"].moves
    assert by["deess"].verdict == DIFFERS and "De-ess more" in by["deess"].moves[0]
    assert by["eq"].verdict == IN_LINE
    assert by["width"].verdict == IN_LINE and not by["width"].moves
    assert "de-essing" in r.headline


def test_note_values():
    assert note_value(250, 120) == "about a 1/8 note"
    assert note_value(375, 120) == "about a dotted 1/8 note"

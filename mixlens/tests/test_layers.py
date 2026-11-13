"""Layer and section measurements against synthetic songs with known arrangements."""
import numpy as np

from mixlens.dsp.structure import BASE, LIFT, fold_near, segment_song
from mixlens.features.layers import detect_hits, extract_layers, harmonic_density

from conftest import stereo

SR = 44100
BPM = 120.0
SECS = 64


def clicks(period, start=0.0, end=SECS, amp=0.2, dur=0.03, seed=0, highpass=True):
    rng = np.random.default_rng(seed)
    x, length = np.zeros(SECS * SR), int(dur * SR)
    decay = np.exp(-np.arange(length) / (length / 5))
    for t in np.arange(start, end, period):
        i = int(t * SR)
        if i + length < len(x):
            x[i:i + length] += amp * decay * rng.standard_normal(length)
    return np.diff(x, prepend=0.0) * 3 if highpass else x


def tone(f, amp, start=0.0, end=SECS):
    x = np.zeros(SECS * SR)
    t = np.arange(int((end - start) * SR)) / SR
    x[int(start * SR):int(start * SR) + len(t)] = amp * np.sin(2 * np.pi * f * t)
    return x


def kick(start=0.0, end=SECS, amp=0.5):
    x = np.zeros(SECS * SR)
    t = np.arange(int(0.15 * SR)) / SR
    hit = amp * np.sin(2 * np.pi * 60 * t) * np.exp(-t * 25)
    for s in np.arange(start, end, 0.5):
        i = int(s * SR)
        x[i:i + len(hit)] += hit
    return x


def song(hat_period=0.125):
    """Quiet first half; a louder, fuller second half where the hats come in."""
    drums = kick() + clicks(hat_period, start=32)
    stems = {
        "drums": stereo(drums.astype(np.float32)),
        "bass": stereo((tone(70, 0.1, 0, 32) + tone(70, 0.25, 32)).astype(np.float32)),
        "other": stereo((tone(220, 0.04, 0, 32) + sum(tone(f, 0.08, 32) for f in (220, 277, 330, 440))).astype(np.float32)),
    }
    return sum(stems.values()), stems


def rows(a):
    return {(r.feature, r.band): r.value for r in a.rows}


def test_hit_detection_counts_a_steady_pattern():
    hits = detect_hits(clicks(0.125), SR, 7000, 16000, -80.0)
    assert abs(len(hits) - SECS / 0.125) <= 3


def test_steady_noise_is_not_hits():
    noise = 0.05 * np.random.default_rng(1).standard_normal(SECS * SR)
    assert len(detect_hits(noise, SR, 7000, 16000, -80.0)) < 20


def test_sections_split_where_the_arrangement_changes():
    mix, _ = song()
    segments = segment_song(mix[0], SR, BPM)
    big = [s for s in segments if s.tier == LIFT]
    assert any(s.tier == BASE for s in segments) and big
    assert abs(big[0].start - 32) <= 2 and abs(big[-1].end - SECS) <= 1


def test_hats_are_counted_per_tier_away_from_the_kick(cfg):
    mix, stems = song()
    r = rows(extract_layers(mix, stems, SR, cfg, bpm=BPM))
    # 16ths at 120 BPM are 8 hits a second; the 2 a second on the kick don't count
    assert 5.5 <= r[("hat_rate", LIFT)] <= 6.5
    assert r[("hat_rate", BASE)] < 0.5
    assert r[("layer_presence", f"hats|{LIFT}")] > 90 and r[("layer_presence", f"hats|{BASE}")] < 10


def test_a_kit_with_a_bright_click_and_no_hats_reads_as_no_hats(cfg):
    drums = kick() + clicks(0.5) + clicks(1.0, start=0.5, amp=0.4, dur=0.08, highpass=False)
    stems = {"drums": stereo(drums.astype(np.float32)), "bass": stereo(tone(70, 0.2).astype(np.float32)), "other": stereo(tone(220, 0.1).astype(np.float32))}
    r = rows(extract_layers(sum(stems.values()), stems, SR, cfg, bpm=BPM))
    assert r[("hat_rate", LIFT)] < 0.3 and r[("layer_presence", f"hats|{LIFT}")] < 10


def test_one_crash_doesnt_erase_the_quiet_hats_around_it():
    hats = clicks(0.125, amp=0.02) + clicks(8.0, amp=0.9, dur=0.8)
    assert len(detect_hits(hats, SR, 7000, 16000, -90.0)) > 0.7 * SECS / 0.125


def test_a_typed_tempo_doesnt_change_hit_rates_and_folding_goes_to_the_nearest_pulse(cfg):
    mix, stems = song()
    a = rows(extract_layers(mix, stems, SR, cfg, bpm=120.0))
    b = rows(extract_layers(mix, stems, SR, cfg, bpm=60.0))
    assert abs(a[("hat_rate", LIFT)] - b[("hat_rate", LIFT)]) < 0.3
    assert a[("arr_tempo", "")] == 120.0
    assert fold_near(66, 132) == 132 and fold_near(174, 128) == 174 and fold_near(78, 160) == 156


def test_a_half_time_tempo_reading_doesnt_turn_snares_into_hats(cfg):
    drums = kick(amp=0.5) + clicks(1.0, start=0.5, amp=0.4, dur=0.08, highpass=False)
    stems = {"drums": stereo(drums.astype(np.float32)), "bass": stereo(tone(70, 0.2).astype(np.float32)), "other": stereo(tone(220, 0.1).astype(np.float32))}
    for bpm in (120.0, 60.0):
        assert rows(extract_layers(sum(stems.values()), stems, SR, cfg, bpm=bpm))[("hat_rate", LIFT)] < 0.3


def test_a_short_loud_moment_doesnt_demote_every_other_big_section():
    a = (tone(220, 0.1, 0, 32) + tone(220, 0.4, 32, 60) + tone(220, 0.8, 60, 62) + tone(220, 0.4, 62, SECS))
    big = [s for s in segment_song(a.astype(np.float32), SR, BPM) if s.tier == LIFT]
    assert sum(s.duration for s in big) > 20


def test_a_short_quiet_intro_still_counts_as_a_step_up(cfg):
    def t(amp, a, b):
        return tone(220, amp, a, b)
    other = t(0.01, 0, 8) + t(0.2, 8, SECS)
    stems = {"drums": stereo((kick(8) * 0.5).astype(np.float32)), "other": stereo(other.astype(np.float32))}
    r = rows(extract_layers(sum(stems.values()), stems, SR, cfg, bpm=BPM))
    assert r[("arr_lift", "loud")] > 3


def test_a_mismatched_stem_length_doesnt_crash(cfg):
    mix, stems = song()
    stems["other"] = stems["other"][:, :-1]
    assert extract_layers(mix, stems, SR, cfg, bpm=BPM).rows


def test_raising_the_kick_doesnt_stop_a_synth_counting_as_playing(cfg):
    mix, stems = song()
    loud = {**stems, "drums": stems["drums"] * 4, "bass": stems["bass"] * 4}
    a = rows(extract_layers(mix, stems, SR, cfg, bpm=BPM))
    b = rows(extract_layers(sum(loud.values()), loud, SR, cfg, bpm=BPM))
    assert b[("layer_presence", f"other|{LIFT}")] == a[("layer_presence", f"other|{LIFT}")]


def test_chords_read_fuller_than_a_single_note():
    one = tone(220, 0.2)[: 20 * SR]
    chord = sum(tone(f, 0.2) for f in (220, 277, 330, 415))[: 20 * SR]
    assert np.median(harmonic_density(chord, SR, 20)) > np.median(harmonic_density(one, SR, 20)) + 1


def test_lift_measures_the_step_up_and_timeline_marks_sections(cfg):
    mix, stems = song()
    a = extract_layers(mix, stems, SR, cfg, bpm=BPM)
    r = rows(a)
    assert r[("arr_lift", "loud")] > 3
    assert {s["tier"] for s in a.timeline["sections"]} >= {LIFT, BASE}
    assert set(a.timeline["levels"]) >= {"kick", "hats", "bass", "other"}
    assert "vocals" not in a.timeline["levels"]


def test_too_short_to_analyze_returns_nothing(cfg):
    short = np.zeros((2, 3 * SR), dtype=np.float32)
    assert extract_layers(short, {"drums": short}, SR, cfg).rows == []


def test_digital_silence_doesnt_crash(cfg):
    silent = np.zeros((2, 20 * SR), dtype=np.float32)
    a = extract_layers(silent, {"drums": silent, "bass": silent, "other": silent}, SR, cfg, bpm=BPM)
    assert all(np.isfinite(r.value) for r in a.rows)

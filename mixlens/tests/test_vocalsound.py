"""The vocal you're after: its readings on vocals with known reverb and vocoder, and the moves that come out."""
import numpy as np
import pytest

from mixlens.compare.plan import vocal_items
from mixlens.compare.vocalchain import DIFFERS, IN_LINE, NOT_MEASURED, build_vocal_chain
from mixlens.compare.vocalsound import HIGH, LOW, MID, REFS, SPLIT_S, Sound, predelay_ms
from mixlens.features.vocalsound import SR, return_rows, steadiness, wetness

LIBRARY = {"vc_steady": list(np.linspace(.16, .33, 20)), "vir_med": list(np.linspace(-9, 0, 20)), "vc_tune_dev": list(np.linspace(4, 20, 20)),
           "vc_glide": list(np.linspace(20, 90, 20)), "vc_width": list(np.linspace(-15, -2, 20)), "csi": list(np.linspace(.45, .9, 20)),
           "vc_sib": list(np.linspace(2, 16, 20))}
REFERENCES = [{("vc_width", ""): -10.0 + i, ("vc_sib", ""): 6.0 + i, ("vc_crest", ""): 10.0} for i in range(5)]
GOOD = {"vc_steady": .32, "vir_med": -7.0, "vc_tune_dev": 5.0, "vc_glide": 25.0, "vc_width": -8.0, "csi": .7, "vc_sib": 8.0, "vc_wet": -7.0, "ret_low": -9.0}


def report(sound=None, bpm=120, **changes):
    yours = {(k, ""): v for k, v in {**GOOD, **changes}.items() if v is not None}
    return build_vocal_chain(yours, REFERENCES, set(), bpm, Sound(sound or {}, LIBRARY))


def stage(r, key):
    return next(s for s in r.stages if s.stage.key == key)


def singing(drift_cents, seconds=24, seed=0):
    """Notes with gaps. `drift_cents`: how far the pitch wanders, as a voice's does and a synth's doesn't."""
    rng, t = np.random.default_rng(seed), np.arange(int(seconds * SR)) / SR
    note = 220 * 2 ** (rng.choice([0, 2, 4, 7, 9], int(seconds / .8) + 1)[(t / .8).astype(int)] / 12)
    wander = np.interp(t, np.arange(0, seconds + .1, .08), rng.normal(0, drift_cents, int(np.ceil((seconds + .1) / .08))))
    phase = 2 * np.pi * np.cumsum(note * 2 ** (wander / 1200)) / SR
    on = np.clip(np.minimum((t % .8) / .02, (.36 - t % .8) / .02), 0, 1)
    return (sum(np.sin(k * phase) / k for k in range(1, 12)) * on * .1).astype(np.float32)


def reverb(x, seconds=1.8, predelay=0.0, seed=1):
    n = int(seconds * SR)
    ir = np.random.default_rng(seed).normal(0, 1, n) * 10 ** (-3 * np.arange(n) / n)
    ir = np.concatenate([np.zeros(int(predelay * SR)), ir])
    size = len(x) + len(ir)
    w = np.fft.irfft(np.fft.rfft(x, size) * np.fft.rfft(ir, size), size)[: len(x)]
    return (w * np.sqrt(np.mean(x ** 2) / np.mean(w ** 2))).astype(np.float32)


def test_wetness_rises_with_reverb_and_pre_delay_is_read():
    x = singing(15)
    levels = [wetness(x + g * reverb(x)) for g in (0.02, .2, 1)]
    assert levels[0] < levels[1] < levels[2] and levels[2] > levels[0] + 6
    rows = {r.feature: r.value for r in return_rows(x, .5 * reverb(x, predelay=.04), SR)}
    assert rows["ret_predelay"] == pytest.approx(40, abs=8)
    assert abs(rows["ret_low"]) < 4
    dry_only = {r.feature for r in return_rows(x, np.zeros_like(x), SR)}
    assert not any(f.startswith("ret_") for f in dry_only)


def test_a_synth_holds_its_pitch_and_a_voice_does_not():
    assert steadiness(singing(0)) > steadiness(singing(25)) + .15


def test_nothing_to_do_when_the_vocal_already_has_the_sound():
    r = report()
    assert r.top == [] and "sound you're after" in r.headline
    assert all(s.verdict in (IN_LINE, NOT_MEASURED) for s in r.stages)


def test_the_dials_decide_what_counts_as_off():
    assert stage(report(), "vocoder").verdict == IN_LINE
    natural = report({"vocoder": LOW, "space": LOW})
    assert {"vocoder", "space"} <= {m.key for m in natural.moves}
    assert stage(report({"vocoder": LOW}, vc_steady=.17), "vocoder").verdict == IN_LINE


def test_understated_is_fine_and_buried_is_not():
    assert stage(report(vir_med=-7.0), "level").verdict == IN_LINE
    buried = stage(report(vir_med=-13.0), "level")
    assert buried.verdict == DIFFERS and "buried" in buried.summary and "Raise the vocal" in buried.moves[0]


def test_nothing_is_flagged_unless_your_own_files_agree():
    assert stage(report(vir_med=-13.0, vir_med_true=-7.5), "level").verdict == IN_LINE
    split = stage(report(vir_med=-13.0, vir_med_true=1.0), "level")
    assert split.verdict == NOT_MEASURED and "opposite" in split.summary and not split.moves
    both = stage(report(vir_med=-16.0, vir_med_true=-12.0), "level")
    assert both.verdict == DIFFERS and both.metrics[0].yours == -12.0          # the milder of the two
    assert stage(report(csi=.3, csi_true=.7), "words").verdict == IN_LINE


def test_reverb_troubles_only_matter_when_there_is_reverb():
    r = report(ret_low=6.0, ret_predelay=2.0, ret_duck=-10.0)
    move = next(m for m in r.top if m.key == "space")
    assert [w in " ".join(move.do) for w in ("High-pass", "31 ms", "Duck")] == [True] * 3
    dry = report(vc_wet=-18.0, ret_low=6.0, ret_predelay=2.0)
    assert "High-pass" not in " ".join(stage(dry, "space").moves) and "wetter" in next(m for m in dry.top if m.key == "space").title
    assert stage(report(vc_wet=None), "space").verdict == NOT_MEASURED


def test_lost_words_get_the_vocoder_fix_only_when_its_the_vocoder():
    heavy = report(csi=.3, vc_sib=2.0)
    assert SPLIT_S in stage(heavy, "words").moves
    assert SPLIT_S not in stage(report({"vocoder": LOW}, csi=.3, vc_sib=2.0, vc_steady=.17), "words").moves
    quiet = report(csi=.3, vir_med=-14.0)                                     # too low explains the words, said once
    assert "words" not in {m.key for m in quiet.moves} and "level" in {m.key for m in quiet.moves}


def test_at_most_three_moves_in_chain_order_and_all_reach_the_plan():
    r = report(vc_tune_dev=19.0, vc_steady=.17, vir_med=-14.0, vc_wet=-19.0, vc_width=5.0)
    order = [s.stage.key for s in r.stages]
    assert len(r.top) == 3 and [order.index(m.key) for m in r.top] == sorted(order.index(m.key) for m in r.top)
    items, covered = vocal_items(r)
    assert len(items) == len(r.moves) > 3 and all(i.title.startswith("Vocal: ") for i in items)
    assert {("vir_med", ""), ("csi", "")} <= covered


def test_too_few_references_falls_back_to_the_ones_you_picked():
    s = Sound({"vocoder": HIGH, "space": MID}, {"vc_steady": [.2, .3]})
    assert s.choice("vocoder") == REFS and s.target("vocoder", "vc_steady") is None
    assert s.choice("space") == MID                                            # reverb has its own scale


def test_pre_delay_follows_the_tempo():
    assert "35 ms" in predelay_ms(108) and "20-40" in predelay_ms(None)


def test_raw_vocal_numbers_never_argue_with_the_sound_you_picked():
    for r in (report(vir_med=-7.0), report(vir_med=-13.0, vir_med_true=1.0)):        # fine as it is, and can't be judged
        assert {("vir_med", ""), ("stem_level", "vocals")} <= vocal_items(r)[1]


def test_a_dial_in_range_still_says_when_something_on_it_is_off():
    dial = lambda r: next(v for v in r.dials if v.dial.key == "tuning")
    assert not dial(report()).off and dial(report(vc_glide=80.0)).off


def test_raising_the_vocal_says_how_far():
    assert "Raise the vocal 4 dB" in stage(report({"level": HIGH}, vir_med=-7.0), "level").moves[0]

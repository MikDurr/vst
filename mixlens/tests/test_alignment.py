"""Stems bounced over different ranges: fix what's only a different end, explain a different start."""
import numpy as np
import pytest

from mixlens.io.loader import check_alignment

SR = 8000


def _song(seconds=40, seed=1):
    """A 'mix' of irregular hits plus a 'vocal' that's some of them, so the two can be matched."""
    rng = np.random.default_rng(seed)
    n = seconds * SR
    mix, vox = 0.01 * rng.standard_normal(n), np.zeros(n)
    for t in np.sort(rng.uniform(1, seconds - 1, 70)):
        i = int(t * SR)
        hit = np.exp(-np.arange(800) / 120.0) * rng.standard_normal(800)
        mix[i:i + 800] += hit
        if t > 12:   # the vocal comes in 12 s into the song
            vox[i:i + 800] += 0.7 * hit
    return np.stack([mix, mix]).astype(np.float32), np.stack([vox, vox]).astype(np.float32)


def test_a_bounce_that_only_ends_early_or_late_is_fixed():
    mix, vox = _song()
    n = mix.shape[-1]
    short = vox[:, : n - 5 * SR]                                       # stopped when the last clip ended
    long_ = np.pad(vox, ((0, 0), (0, 20 * SR)))                         # ran on in silence
    out = check_alignment({"mix": mix, "vox_dry": short, "vox_wet": long_}, tolerance_samples=80, sr=SR)
    assert {k: v.shape[-1] for k, v in out.items()} == {"mix": n, "vox_dry": n, "vox_wet": n}
    assert np.array_equal(out["vox_dry"][:, : short.shape[-1]], short)


def test_a_bounce_from_the_wrong_start_says_where_it_started():
    mix, vox = _song()
    late = vox[:, 12 * SR:]                                             # bounced from the vocal's first clip
    with pytest.raises(ValueError, match=r"`vox_dry` is 28\.0 s: its sound belongs 12\.0 s into the song"):
        check_alignment({"mix": mix, "vox_dry": late}, tolerance_samples=80, sr=SR)


def test_sound_running_well_past_the_mix_isnt_cut_off_silently():
    mix, vox = _song()
    loud_tail = np.concatenate([vox, mix[:, : 10 * SR]], axis=1)
    with pytest.raises(ValueError, match="keeps playing 10.0 s past its end"):
        check_alignment({"mix": mix, "vox_wet": loud_tail}, tolerance_samples=80, sr=SR)


def test_matching_lengths_pass_through_untouched():
    mix, vox = _song()
    stems = {"mix": mix, "vox_dry": vox}
    assert check_alignment(stems, tolerance_samples=0, sr=SR) is stems

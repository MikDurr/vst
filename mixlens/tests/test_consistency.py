"""Consistency across your own songs: what should match, what should differ."""
import numpy as np
import pandas as pd

from mixlens.compare.consistency import (ALIKE, CONSISTENT, NOT_COMPARED, SPREAD, STANDS_OUT, build_consistency, derived)

ELEMENTS = ("bass", "guitar", "hats", "kick", "other", "perc", "piano", "vocals")


def song(lufs=-8.0, plr=9.0, top=15.0, vocal=-4.0, tempo=120.0, lift=3.0, hats=3.0, layers=None, seed=0):
    rng = np.random.default_rng(seed)
    v = {("lufs_i", ""): lufs, ("plr", ""): plr, ("presence_ratio", ""): -5.0, ("vir_med", ""): vocal,
         ("vox_tail_level", ""): -2.0, ("kick_bass_ratio", ""): 0.0, ("stem_level", "drums"): -7.0,
         ("side_mid", "mid"): -5.0, ("side_mid", "high"): -6.0,
         ("ltas", "50.1Hz"): 30.0, ("ltas", "10000.0Hz"): top, ("ltas", "1000.0Hz"): 0.0,
         ("arr_tempo", ""): tempo, ("arr_lift", "loud"): lift, ("arr_growth", "loud"): 0.5, ("arr_first_lift", ""): 30.0,
         ("hat_rate", "lift"): hats, ("perc_rate", "lift"): 4.0, ("harm_density", "lift"): 4.5,
         ("arr_events", ""): 12.0, ("spectral_motion", ""): 10.0}
    for i, e in enumerate(ELEMENTS):
        v[("layer_presence", f"{e}|lift")] = (layers or {}).get(e, float(rng.uniform(0.2, 1.0)))
    return v


def bank(n=12):
    rows = []
    rng = np.random.default_rng(42)
    for rid in range(n):
        vals = song(lufs=rng.normal(-8, 1.5), plr=rng.normal(10, 1.2), top=rng.normal(16, 4), vocal=rng.normal(-4, 2),
                    tempo=rng.normal(125, 20), lift=rng.normal(3, 0.8), hats=rng.normal(3, 1.5), seed=rid + 100)
        rows += [{"entity_id": rid, "feature": f, "band": b, "value": v} for (f, b), v in vals.items()]
    return pd.DataFrame(rows)


def verdict(report, key):
    return next(r for r in report.match + report.differ if r.aspect.key == key)


def test_one_bright_song_stands_out_and_the_rest_match():
    songs = {"a": song(seed=1), "b": song(top=15.5, seed=2), "c": song(top=14.6, seed=3), "d": song(top=22.0, seed=4)}
    r = build_consistency(songs, bank())
    top = verdict(r, "top_end")
    assert top.verdict == STANDS_OUT and [p.song for p in top.points if p.stands_out] == ["d"]
    assert "brighter" in top.summary and top.fixes
    assert verdict(r, "loudness").verdict == CONSISTENT
    assert "d stands out on top end" in r.headline


def test_everyone_different_is_spread_not_an_outlier():
    songs = {"a": song(vocal=-8, seed=1), "b": song(vocal=-4, seed=2), "c": song(vocal=0, seed=3)}
    res = verdict(build_consistency(songs, bank()), "vocal_level")
    assert res.verdict == SPREAD and not any(p.stands_out for p in res.points)


def test_unmastered_mixes_are_left_out_of_loudness_only():
    songs = {"a": song(seed=1), "b": song(lufs=-15, plr=15, seed=2), "c": song(lufs=-16, plr=16, seed=3)}
    r = build_consistency(songs, bank())
    assert r.unmastered == ["b", "c"]
    assert verdict(r, "loudness").verdict == NOT_COMPARED
    assert verdict(r, "top_end").verdict == CONSISTENT  # tone still compares before mastering


def test_near_identical_arrangements_are_flagged_too_alike():
    same = {e: 0.8 for e in ELEMENTS}
    songs = {"a": song(tempo=120, layers=same), "b": song(tempo=121, layers=same), "c": song(tempo=160, lift=1.0, hats=7.0, seed=9)}
    r = build_consistency(songs, bank())
    assert r.too_alike and r.too_alike[0][:2] == ("a", "b")
    assert r.similarity.loc["a", "b"] > r.similarity.loc["a", "c"]
    assert verdict(r, "tempo").verdict != ALIKE  # c is far away, so tempo as a whole varies


def test_derived_low_and_top_end():
    d = derived({("ltas", "50.1Hz"): 30.0, ("ltas", "63.1Hz"): 32.0, ("ltas", "10000.0Hz"): 12.0, ("side_mid", "mid"): -4.0})
    assert d["low_end"] == 31.0 and d["top_end"] == 12.0 and d["width"] == -4.0

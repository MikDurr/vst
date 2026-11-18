"""The mix plan gathers every tab's findings, and the depth verdict agrees with its chart."""
from mixlens.compare.balance import A_BIT_FLAT, GOOD_DEPTH, _row, is_finding, summarize_depth
from mixlens.compare.deviation import DeviationResult
from mixlens.compare.envelope import Envelope
from mixlens.compare.plan import VOCAL, SPACE, build_plan, depth_item, vocal_items
from mixlens.compare.recommend import CHECK, Recommendation, _deviations
from mixlens.compare.vocalchain import build_vocal_chain


def env(feature, band="", med=0.0, p10=-1.0, p90=1.0, iqr=1.0, n=10):
    return Envelope("song:x", feature, band, med, p10, p90, iqr, n)


def test_depth_is_never_good_while_a_part_sits_below_the_band():
    # width_motion far below its band but with a wide spread, so its z-score alone is mild
    envs = {("width_motion", ""): env("width_motion", med=10, p10=4, p90=24, iqr=10),
            ("spectral_motion", ""): env("spectral_motion", med=12, p10=8, p90=20, iqr=6),
            ("stem_width", "other"): env("stem_width", "other", med=-3, p10=-7, p90=0, iqr=3),
            ("lra", ""): env("lra", med=6, p10=4, p90=11, iqr=3)}
    values = {("width_motion", ""): 2.6, ("spectral_motion", ""): 12.5, ("stem_width", "other"): -3.0, ("lra", ""): 6.0}
    d = summarize_depth(values, envs)
    assert d.label == A_BIT_FLAT
    assert d.flat_parts == ["width_motion"]
    assert any("stereo image" in x for x in d.drivers)
    # and with it back inside the band, it's good depth again
    values[("width_motion", "")] = 9.0
    assert summarize_depth(values, envs).label == GOOD_DEPTH


def test_row_status_follows_the_drawn_band():
    e = env("stem_level", "bass", med=0, p10=-1, p90=1, iqr=4)
    assert _row("Bass", "stem_level", "bass", {("stem_level", "bass"): 0.9}, {("stem_level", "bass"): e}).status == "in range"
    near = _row("Bass", "stem_level", "bass", {("stem_level", "bass"): 1.5}, {("stem_level", "bass"): e})
    assert near.status == "a little louder" and not is_finding(near)
    far = _row("Bass", "stem_level", "bass", {("stem_level", "bass"): 9.0}, {("stem_level", "bass"): e})
    assert far.status == "louder" and is_finding(far)


def test_flat_mix_becomes_one_plan_card_in_place_of_its_parts():
    envs = {("width_motion", ""): env("width_motion", med=10, p10=6, p90=14, iqr=3),
            ("spectral_motion", ""): env("spectral_motion", med=12, p10=8, p90=16, iqr=3)}
    d = summarize_depth({("width_motion", ""): 1.0, ("spectral_motion", ""): 2.0}, envs)
    card, covered = depth_item(d)
    assert card.stage == SPACE and ("width_motion", "") in covered
    static = Recommendation(CHECK, "The stereo image is static", "", "", stage=SPACE, feature="width_motion")
    plan = build_plan([static], None, extra=[card], covered=covered)
    titles = [i.title for s in plan.stages for i in s.items]
    assert card.title in titles and "The stereo image is static" not in titles


def _vc(**over):
    base = {"vc_tune_dev": 5.0, "vc_tune_snap": 0.9, "vc_level_spread": 4.0, "vc_crest": 12.0,
            "vc_sib": 8.0, "vc_grit": 0.2, "vc_width": -12.0, "vc_chordal": 0.3}
    base.update(over)
    return {(f, ""): v for f, v in base.items()}


def test_vocal_chain_differences_reach_the_plan_but_pinned_stages_dont():
    refs = [_vc(), _vc(vc_level_spread=3.5), _vc(vc_level_spread=4.5)]
    mine = _vc(vc_level_spread=12.0, vc_tune_dev=40.0, vc_tune_snap=0.1)
    report = build_vocal_chain(mine, refs, pins={"tuning", "vocoder"})
    items, covered = vocal_items(report)
    assert items and all(i.stage == VOCAL for i in items)
    assert any("compression" in i.title.lower() for i in items)
    assert not any("tuning" in i.title.lower() for i in items)          # your style: never flagged
    assert ("vox_crest", "") in covered                                  # the vocal chain speaks for it now


def test_vocal_chain_numbers_never_show_as_raw_cards_and_eq_bands_merge():
    def dev(feature, band, value, z, level="flag"):
        return DeviationResult(feature, band, value, z, level, "low" if z < 0 else "high", -1.0, 1.0)
    results = [dev("vc_tune_dev", "", 40, 9), dev("ltas", "50.1Hz", -6, -5), dev("ltas", "63.1Hz", -5, -4.5),
               dev("ltas", "79.4Hz", -4, -3), dev("ltas", "100.0Hz", 0, 0, "ok"), dev("ltas", "125.9Hz", -4, -3)]
    recs, _ = _deviations(results, [], {})
    titles = [r.title for r in recs]
    assert not any("vc_" in t or "tune" in t.lower() for t in titles)
    assert "Tonal balance (50 Hz to 79 Hz) is much lower than your references" in titles
    assert sum("Tonal balance" in t for t in titles) == 2                # the 126 Hz band is its own run


def test_a_quiet_dynamic_master_isnt_called_unmastered():
    import numpy as np
    from mixlens.checks.peaks import ceiling_share
    from mixlens.compare.consistency import looks_unmastered

    sr, rng = 44100, np.random.default_rng(0)
    t = np.arange(sr * 20) / sr
    # a mix: noisy body with a few hits of varying size, nothing holding the peaks
    raw = 0.05 * rng.standard_normal(len(t))
    for k, at in enumerate(range(1, 19, 2)):
        raw[at * sr: at * sr + 200] += 0.3 + 0.07 * k
    # the same, limited: everything over the ceiling is held at it
    ceiling = 0.1
    limited = np.clip(raw * 4, -ceiling, ceiling) * 8.9   # about -1 dBFS
    mix, master = np.stack([raw, raw]), np.stack([limited, limited])
    assert ceiling_share(mix, sr=sr) < 0.02 < ceiling_share(master, sr=sr)

    quiet = {("lufs_i", ""): -13.1, ("plr", ""): 12.1}
    assert looks_unmastered(quiet)                                        # not measured yet: as before
    assert not looks_unmastered({**quiet, ("ceiling_share", ""): 0.146})  # Currents v3: peaks on a -1 dBTP ceiling
    assert looks_unmastered({**quiet, ("ceiling_share", ""): 0.003})      # a raw bounce
    assert not looks_unmastered({("lufs_i", ""): -9.0, ("plr", ""): 8.0, ("ceiling_share", ""): 0.0})

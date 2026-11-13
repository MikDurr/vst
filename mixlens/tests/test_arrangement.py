"""The advisor: fires only when references back it, and says how sure it is."""
import pandas as pd

from mixlens.compare.arrangement import ADD, HIGH, LOW, RAISE, THIN, RefTable, build_arrangement, closest_references
from mixlens.compare.envelope import Envelope
from mixlens.compare.plan import ARRANGEMENT, SAFETY, build_plan, progress_since, write_brief
from mixlens.compare.recommend import FIX, Recommendation
from mixlens.db.repo import Repo


def refs(data: dict) -> RefTable:
    """{(feature, band): [one value per reference]} -> RefTable."""
    rows = [{"entity_id": i, "feature": f, "band": b, "value": v} for (f, b), vals in data.items() for i, v in enumerate(vals)]
    n = max(len(v) for v in data.values())
    return RefTable(pd.DataFrame(rows), {i: f"Song {i}" for i in range(n)})


MINE = {("layer_presence", "hats|lift"): 10.0, ("layer_level", "hats|lift"): -30.0, ("hat_rate", "lift"): 0.5}
HATS = {("layer_presence", "hats|lift"): [100.0] * 8, ("layer_level", "hats|lift"): [-20.0] * 8,
        ("hat_rate", "lift"): [3.9, 4.0, 3.8, 4.1, 3.7, 4.0, 3.9, 4.2]}


def titles(report):
    return [s.title for s in report.suggestions]


def only(report, element):
    return [s for s in report.suggestions if s.element == element]


def test_missing_hats_get_an_add_with_high_confidence_and_a_count():
    s = only(build_arrangement(MINE, refs(HATS)), "hats")[0]
    assert s.kind == ADD and "hi-hat" in s.title and s.confidence == HIGH and s.support == "8 of 8 references"


def test_matching_the_references_says_nothing():
    mine = {("layer_presence", "hats|lift"): 100.0, ("layer_level", "hats|lift"): -20.0, ("hat_rate", "lift"): 4.0}
    assert only(build_arrangement(mine, refs(HATS)), "hats") == []


def test_differences_smaller_than_the_separator_can_resolve_stay_quiet():
    mine = {("layer_presence", "hats|lift"): 100.0, ("layer_level", "hats|lift"): -20.0, ("hat_rate", "lift"): 3.5}
    assert only(build_arrangement(mine, refs(HATS)), "hats") == []


def test_divided_references_dont_produce_a_suggestion():
    split = {("layer_presence", "hats|lift"): [100.0] * 4 + [0.0] * 4, ("layer_level", "hats|lift"): [-20.0] * 8,
             ("hat_rate", "lift"): [4.0] * 4 + [0.5] * 4}
    assert only(build_arrangement({**MINE, ("hat_rate", "lift"): 0.5}, refs(split)), "hats") == []


def test_one_reference_is_always_low_confidence():
    one = {k: [v[0]] for k, v in HATS.items()}
    s = only(build_arrangement(MINE, refs(one)), "hats")[0]
    assert s.confidence == LOW and "one reference" in s.support


def test_right_pattern_but_too_quiet_says_bring_up_not_add():
    mine = {("layer_presence", "hats|lift"): 100.0, ("layer_level", "hats|lift"): -30.0, ("hat_rate", "lift"): 4.0}
    s = only(build_arrangement(mine, refs(HATS)), "hats")[0]
    assert s.kind == RAISE


def test_too_busy_says_thin():
    mine = {("layer_presence", "hats|lift"): 100.0, ("layer_level", "hats|lift"): -20.0, ("hat_rate", "lift"): 7.0}
    assert only(build_arrangement(mine, refs(HATS)), "hats")[0].kind == THIN


GUITARS = {("layer_presence", "guitar|lift"): [80.0] * 6 + [0.0] * 2, ("layer_level", "guitar|lift"): [-12.0] * 6 + [-50.0] * 2}


def test_guitar_is_suggested_when_most_references_have_one_but_never_with_high_confidence():
    mine = {("layer_presence", "guitar|lift"): 2.0, ("layer_level", "guitar|lift"): -45.0}
    s = only(build_arrangement(mine, refs(GUITARS)), "guitar")[0]
    assert s.kind == ADD and "guitar" in s.title and s.support == "6 of 8 references" and s.confidence != HIGH


def test_split_references_become_a_note_not_a_suggestion():
    table = refs({("layer_presence", "guitar|lift"): [80.0] * 5 + [0.0] * 5, ("layer_level", "guitar|lift"): [-12.0] * 5 + [-50.0] * 5})
    r = build_arrangement({("layer_presence", "guitar|lift"): 2.0, ("layer_level", "guitar|lift"): -45.0}, table)
    assert only(r, "guitar") == [] and "split" in r.notes[0]


def test_hit_rates_compare_per_beat_at_the_nearest_pulse():
    # the same 8ths at 128 and at 174 BPM, stored as hits per second
    table = refs({("layer_presence", "hats|lift"): [100.0] * 5, ("layer_level", "hats|lift"): [-20.0] * 5,
                  ("hat_rate", "lift"): [128 / 60] * 5, ("arr_tempo", ""): [128.0] * 5})
    mine = {("layer_presence", "hats|lift"): 100.0, ("layer_level", "hats|lift"): -20.0, ("hat_rate", "lift"): 174 / 60, ("arr_tempo", ""): 174.0}
    assert only(build_arrangement(mine, table), "hats") == []


def test_references_without_a_tempo_are_left_out_of_rate_comparisons():
    table = refs({("layer_presence", "hats|lift"): [100.0] * 5, ("layer_level", "hats|lift"): [-20.0] * 5, ("hat_rate", "lift"): [4.0] * 5})
    table.by_key[("arr_tempo", "")] = {}
    mine = {("layer_presence", "hats|lift"): 100.0, ("layer_level", "hats|lift"): -20.0, ("hat_rate", "lift"): 6.0, ("arr_tempo", ""): 120.0}
    assert only(build_arrangement(mine, table), "hats") == []


def test_too_many_parts_replaces_add_suggestions_with_take_away_first():
    table = refs({**HATS, ("arr_layers", "lift"): [5.0] * 8})
    r = build_arrangement({**MINE, ("arr_layers", "lift"): 7.5}, table)
    assert only(r, "hats") == [] and only(r, "crowded")[0].kind == THIN


def test_a_track_that_never_drops_gets_the_root_cause_not_the_symptoms():
    table = refs({("layer_presence", "hats|lift"): [100.0] * 6, ("arr_drops", ""): [4.0] * 6, ("arr_lift_share", ""): [55.0] * 6,
                  ("arr_lift", "loud"): [6.0] * 6, ("arr_events", ""): [18.0] * 6})
    mine = {("layer_presence", "hats|lift"): 100.0, ("arr_drops", ""): 0.0, ("arr_lift_share", ""): 95.0, ("arr_lift", "loud"): 1.0, ("arr_events", ""): 6.0}
    r = build_arrangement(mine, table)
    assert only(r, "form") and not only(r, "contrast") and not only(r, "motion")


def test_a_mix_with_no_drums_against_drummed_references_is_warned_and_capped():
    table = refs({("layer_presence", f"{k}|lift"): [100.0] * 8 for k in ("kick", "perc", "hats")})
    mine = {("layer_presence", f"{k}|lift"): 0.0 for k in ("kick", "perc", "hats")}
    r = build_arrangement(mine, table)
    assert "no drums" in r.fit_warning and r.suggestions and all(s.confidence == LOW for s in r.suggestions)


def test_instrumental_wording_doesnt_mention_a_vocal():
    table = refs({("layer_presence", "hats|lift"): [100.0] * 6, ("layer_level", "hats|lift"): [-20.0] * 6, ("hat_rate", "lift"): [1.0] * 6,
                  ("perc_rate", "lift"): [1.0] * 6, ("arr_growth", "layers"): [2.0] * 6})
    mine = {("layer_presence", "hats|lift"): 100.0, ("layer_level", "hats|lift"): -20.0, ("hat_rate", "lift"): 4.0, ("perc_rate", "lift"): 4.0, ("arr_growth", "layers"): 0.0}
    text = " ".join(s.why + s.action for s in build_arrangement(mine, table, instrumental=True).suggestions).lower()
    assert "vocal" not in text


def test_guitar_isnt_suggested_when_references_mostly_dont_have_one():
    table = refs({("layer_presence", "guitar|lift"): [80.0] * 2 + [0.0] * 6, ("layer_level", "guitar|lift"): [-50.0] * 8})
    mine = {("layer_presence", "guitar|lift"): 2.0, ("layer_level", "guitar|lift"): -45.0}
    assert only(build_arrangement(mine, table), "guitar") == []


def test_no_guitar_measurement_means_no_guitar_advice():
    r = build_arrangement({**MINE}, refs(GUITARS))
    assert only(r, "guitar") == [] and not r.guitar_checked


def test_adding_into_a_crowded_range_warns_and_lowers_confidence():
    mine = {("layer_presence", "guitar|lift"): 2.0, ("layer_level", "guitar|lift"): -45.0, ("masking", "other~drums|mid"): 0.9}
    guitars = {k: [80.0] * 8 if k[0] == "layer_presence" else [-12.0] * 8 for k in GUITARS}
    env = {("masking", "other~drums|mid"): Envelope("pop", "masking", "other~drums|mid", 0.2, 0.1, 0.3, 0.1, 8)}
    s = only(build_arrangement(mine, refs(guitars), env), "guitar")[0]
    assert s.caveat and s.confidence != HIGH


def test_vocal_stack_advice_is_skipped_for_instrumentals():
    table = refs({("layer_presence", "hats|lift"): [100.0] * 5, ("layer_width", "vocals|lift"): [-8.0] * 5})
    mine = {("layer_presence", "hats|lift"): 100.0, ("layer_width", "vocals|lift"): -25.0}
    assert only(build_arrangement(mine, table), "vocals")
    assert only(build_arrangement(mine, table, instrumental=True), "vocals") == []


def test_a_flat_song_is_told_to_build_contrast():
    table = refs({("layer_presence", "hats|lift"): [100.0] * 6, ("arr_lift", "loud"): [6.0, 5.0, 7.0, 6.0, 5.5, 6.5]})
    mine = {("layer_presence", "hats|lift"): 100.0, ("arr_lift", "loud"): 0.5}
    assert any(s.kind == "arrange" and "step up" in s.title for s in build_arrangement(mine, table).suggestions)


def test_aiming_at_one_reference_uses_only_that_one():
    table = refs({("layer_presence", "hats|lift"): [100.0] * 4 + [0.0], ("layer_level", "hats|lift"): [-20.0] * 4 + [-50.0],
                  ("hat_rate", "lift"): [4.0] * 4 + [0.4]})
    mine = {("layer_presence", "hats|lift"): 0.0, ("layer_level", "hats|lift"): -50.0, ("hat_rate", "lift"): 0.4}
    assert only(build_arrangement(mine, table), "hats")
    r = build_arrangement(mine, table, target_ref=4)
    assert r.target == "Song 4" and r.n_set == 5 and only(r, "hats") == []
    assert "Song 1" in only(build_arrangement(mine, table, target_ref=1), "hats")[0].support


def test_not_measured_yet_gives_nothing_rather_than_crashing():
    r = build_arrangement({("lufs_i", ""): -12.0}, refs(HATS))
    assert not r.measured and r.suggestions == []


def test_where_uses_your_section_names_when_you_have_them():
    timeline = {"bpm": 120.0, "named_sections": {"hook1": [32.0, 64.0]},
                "sections": [{"start": 32.0, "end": 64.0, "tier": "lift", "level": 0.0, "playing": {"hats": 0.0}, "hats_per_beat": 0.0}]}
    r = build_arrangement(MINE, refs(HATS), timeline=timeline)
    assert only(r, "hats")[0].where == "hook1"
    assert r.sections[0].name == "hook1" and r.sections[0].missing == ["hats"]


def test_closest_reference_ranks_the_nearest_first():
    table = refs({("hat_rate", "lift"): [4.0, 0.5], ("stem_level", "bass|"): [-8.0, -20.0]})
    closest = closest_references({("hat_rate", "lift"): 3.9, ("stem_level", "bass|"): -8.5}, table)
    assert closest[0].title == "Song 0" and closest[0].similarity > closest[1].similarity


def test_headline_doesnt_claim_much_with_one_or_no_references():
    one = {k: [v[0]] for k, v in HATS.items()}
    report = build_arrangement(MINE, refs(one))
    assert "ideas to try" in build_plan([], report).headline
    empty = build_arrangement(MINE, RefTable(None))
    assert "references" in build_plan([], empty, has_range=False).headline and "Nothing stands out" not in build_plan([], empty, has_range=False).headline


def test_plan_runs_safety_then_arrangement_and_brief_includes_them():
    recs = [Recommendation("check", "Very bright", "w", "a", "", "tone"), Recommendation(FIX, "Clips", "w", "a", "", SAFETY)]
    report = build_arrangement(MINE, refs(HATS))
    plan = build_plan(recs, report)
    assert [s.key for s in plan.stages][:2] == [SAFETY, ARRANGEMENT]
    assert "Try: Try" not in write_brief("Song", "v1", "pop", plan, report, [])
    text = write_brief("Song", "v1", "pop", plan, report, [])
    assert "hi-hat" in text and text.index("Clips") < text.index("hi-hat") < text.index("Very bright")


def test_progress_lists_what_got_sorted():
    p = progress_since("v1", {"a", "b"}, {"b", "c"})
    assert p.resolved == ["a"] and p.new == ["c"] and p.remaining == ["b"]


def test_reanalysis_replaces_checks_and_timelines_are_stored(tmp_path):
    from mixlens.checks.peaks import CheckResult

    repo = Repo(tmp_path / "x.db")
    repo.upsert_song("s", "pop", 120.0)
    vid = repo.upsert_version("s", "v1", "h", "c")
    check = CheckResult("true_peak", "ok", -1.0, None, None, "mix")
    repo.insert_checks(vid, [check])
    repo.clear_version_results(vid)
    repo.insert_checks(vid, [check])
    assert len(repo.get_checks(vid)) == 1
    repo.set_timeline("version", vid, {"a": 1})
    assert repo.get_timeline("version", vid) == {"a": 1}
    repo.delete_version("s", "v1")
    assert repo.get_timeline("version", vid) is None

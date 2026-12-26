"""Suggestions you've chosen to ignore stay out of the plan, for one song or all of them."""
from mixlens.compare.arrangement import Suggestion
from mixlens.compare.plan import BALANCE, MASTER, build_plan, item_key, write_brief
from mixlens.compare.recommend import CHECK, FIX, Recommendation
from mixlens.db.repo import Repo


def rec(title, feature="", band="", severity=CHECK, stage=BALANCE):
    return Recommendation(severity, title, "why", "Try this", "", stage=stage, feature=feature, band=band)


def test_the_key_is_what_it_is_about_not_its_numbers():
    a = rec("The vocal is 4.1 dB quieter than your references", "vir_med")
    b = rec("The vocal is 7.9 dB quieter than your references", "vir_med")
    assert item_key(a) == item_key(b) != item_key(rec("x", "vir_med", "chorus"))
    assert item_key(rec("Very loud master (-7.1 LUFS)")) == item_key(rec("Very loud master (-6.4 LUFS)"))
    s = Suggestion("add", "pad", "Add a pad", "", "", "", "high", "7 of 8")
    assert item_key(s) == "arr|add|pad|lift"


def test_ignored_cards_leave_the_plan_and_the_fix_first_label_moves_on():
    vocal = rec("The vocal is quieter than your references", "vir_med", severity=FIX)
    clarity = rec("Lyrics are less clear than your references", "csi", severity=FIX)
    loud = rec("Loudness is lower than your references", "lufs_i", severity=FIX, stage=MASTER)
    extra = [rec(f"Other {i}", f"f{i}", severity=FIX) for i in range(3)]
    plan = build_plan([vocal, clarity, *extra, loud], None, ignored={item_key(vocal), item_key(clarity)})
    titles = [i.title for s in plan.stages for i in s.items]
    assert vocal.title not in titles and clarity.title not in titles
    assert [i.title for i in plan.ignored] == [vocal.title, clarity.title]
    fixes = [i.title for s in plan.stages for i in s.items if i.severity == FIX]
    assert fixes == ["Other 0", "Other 1", "Other 2"]          # the three fix-first slots go to what's left
    notes = write_brief("Song", "v2", "pop", plan, None, [])
    assert vocal.title not in notes and "Left out: 2 suggestions you've chosen to ignore" in notes


def test_ignore_for_one_song_or_all_and_bring_it_back(tmp_path):
    repo = Repo(tmp_path / "x.db")
    repo.ignore_suggestion("Currents", "vir_med|", "The vocal is quieter")
    repo.ignore_suggestion("Currents", "csi|", "Lyrics are less clear", all_songs=True)
    assert set(repo.ignored_suggestions("Currents")) == {"vir_med|", "csi|"}
    assert repo.ignored_suggestions("bttw") == {"csi|": {"title": "Lyrics are less clear", "all_songs": True}}
    repo.unignore_suggestion("bttw", "csi|")                     # ignored everywhere: bringing it back ends that
    assert set(repo.ignored_suggestions("Currents")) == {"vir_med|"} and not repo.ignored_suggestions("bttw")
    repo.unignore_suggestion("Currents", "vir_med|")
    assert not repo.ignored_suggestions("Currents")

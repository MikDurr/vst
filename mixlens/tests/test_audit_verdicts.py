import pandas as pd

from mixlens.compare.envelope import DIFFERENT, FITS, ODD, add_verdicts


def test_only_the_standout_is_odd():
    audit = pd.DataFrame({"entity_id": range(8), "n_areas": [10, 11, 12, 12, 13, 14, 16, 25]})
    v = add_verdicts(audit).set_index("entity_id")["verdict"]
    assert v[7] == ODD and v[6] == DIFFERENT and (v[:6] == FITS).all()


def test_too_few_refs_never_judged():
    audit = pd.DataFrame({"entity_id": [1, 2, 3], "n_areas": [1, 2, 30]})
    assert (add_verdicts(audit)["verdict"] == FITS).all()

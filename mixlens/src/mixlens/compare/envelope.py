"""Build/load style envelopes (per feature/band: median, p10, p90, IQR, n) and
run the leave-one-out reference audit (spec section 1.2)."""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd


MIN_REFERENCES = 3  # fewer than this and a reference 'range' is nearly a single point


@dataclass(frozen=True)
class Envelope:
    style: str
    feature: str
    band: str
    med: float
    p10: float
    p90: float
    iqr: float
    n: int


def build_envelopes(features_df: pd.DataFrame) -> list[Envelope]:
    """`features_df` columns: style, feature, band, value (one row per ref x feature x band)."""
    envelopes = []
    group_cols = ["style", "feature", "band"]
    for (style, feature, band), group in features_df.groupby(group_cols):
        vals = group["value"].to_numpy()
        if len(vals) == 0:
            continue
        med = float(np.median(vals))
        p10, p25, p75, p90 = np.percentile(vals, [10, 25, 75, 90])
        envelopes.append(
            Envelope(style=style, feature=feature, band=band, med=med, p10=float(p10), p90=float(p90), iqr=float(p75 - p25), n=len(vals))
        )
    return envelopes


def reference_count(envelopes: dict) -> int:
    """How many references a range is built from. The most any measurement has: some only apply to some
    songs (a guitar's width needs a guitar), and those mustn't make the whole set look too small."""
    return max((e.n for e in envelopes.values()), default=0)


def drop_thin(envelopes: dict) -> dict:
    """Leave out measurements too few of the references have, when the set itself is big enough to trust."""
    if reference_count(envelopes) < MIN_REFERENCES:
        return envelopes
    return {k: e for k, e in envelopes.items() if e.n >= MIN_REFERENCES}


def envelopes_to_df(envelopes: list[Envelope]) -> pd.DataFrame:
    return pd.DataFrame([e.__dict__ for e in envelopes])


def leave_one_out_audit(features_df: pd.DataFrame, style: str, deviation_fn) -> pd.DataFrame:
    """For each reference in `style`, build an envelope from the OTHER references
    and score this one against it. `deviation_fn(value, envelope) -> level` from
    compare.deviation. Returns a DataFrame with ref_id, n_flags, flagged features.
    """
    style_df = features_df[features_df["style"] == style]
    ref_ids = style_df["entity_id"].unique()
    results = []
    for ref_id in ref_ids:
        held_out = style_df[style_df["entity_id"] == ref_id]
        others = style_df[style_df["entity_id"] != ref_id]
        env = build_envelopes(others.assign(style=style))
        env_lookup = {(e.feature, e.band): e for e in env}

        flags = []
        for _idx, row in held_out.iterrows():
            key = (row["feature"], row["band"])
            if key not in env_lookup:
                continue
            level = deviation_fn(row["value"], env_lookup[key])
            if level == "flag":
                flags.append(f"{row['feature']}[{row['band']}]" if row["band"] else row["feature"])
        areas = sorted({f.split("[")[0] for f in flags}, key=lambda a: -sum(f.split("[")[0] == a for f in flags))
        results.append({"entity_id": ref_id, "n_flags": len(flags), "flagged": flags, "areas": areas, "n_areas": len(areas)})
    return add_verdicts(pd.DataFrame(results))


ODD, DIFFERENT, FITS = "odd one out", "a bit different", "fits"


def add_verdicts(audit: pd.DataFrame) -> pd.DataFrame:
    """Judge each reference against how different the others are, not a fixed count.

    Every song sits outside the others' range on some of its ~190 measurements: with
    9 or 10 references the p10-p90 range is close to the second-lowest and
    second-highest value, so a fixed "more than 3" bar flags every song. What marks
    an odd one out is standing out far more than the rest of the set does. Areas
    (a measurement with all its bands) are counted rather than single bands, so one
    tonal difference doesn't count ten times."""
    if audit.empty:
        return audit.assign(verdict=[])
    typical = float(np.median(audit["n_areas"]))
    odd_at, different_at = max(1.5 * typical, typical + 5), typical + 3

    def verdict(n: int) -> str:
        if len(audit) < 4:
            return FITS
        return ODD if n >= odd_at else DIFFERENT if n >= different_at else FITS

    return audit.assign(verdict=audit["n_areas"].apply(verdict))

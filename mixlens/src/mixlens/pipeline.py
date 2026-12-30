"""Top-level orchestration: analyze_version() and analyze_reference()."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import numpy as np

from mixlens.checks.peaks import ceiling_share, flat_top_ratio, run_peak_checks
from mixlens.compare.deviation import DeviationResult, evaluate, match_hints
from mixlens.compare.envelope import MIN_REFERENCES, reference_count
from mixlens.config import Config
from mixlens.db.repo import ACCOMPANIMENT_TAG, INSTRUMENTAL_SUFFIX, Repo, song_range_key
from mixlens.features.microdynamics import extract_section_dynamics
from mixlens.features.registry import extract_all, extract_vocal_inst_pair, extract_whole_mix
from mixlens.io.loader import audio_hash, load_wav, stems_hash
from mixlens.features.layers import LayerAnalysis, extract_layers
from mixlens.features.mixbalance import extract_mix_balance
from mixlens.features.vocalchain import extract_vocal_chain
from mixlens.features.vocalsound import return_rows, sound_rows
from mixlens.io.separate import guitar_piano_array, separate4_array
from mixlens.io.sidecar import RefEntry, SongInfo, load_song_yaml
from mixlens.io.stems import StemSet, find_stem_set, load_stem_set
from mixlens.types import FeatureRow

CEILING_FEATURE = "ceiling_share"   # how often peaks sit on a limiter ceiling: says a mix is mastered

DEMUCS_CACHE_DIRNAME = ".demucs_cache"

# Reference tracks usually have vocals. To compare an instrumental against them
# fairly, each reference also gets a derived row measured on its Demucs
# accompaniment (vocals removed): path + ACCOMPANIMENT_TAG, style + INSTRUMENTAL_SUFFIX.


def _demucs_stems(mix: np.ndarray, sr: int, cache_dir: Path, tag: str) -> dict[str, np.ndarray]:
    """drums / bass / other / vocals, each shape (channels, samples)."""
    return separate4_array(mix, sr, cache_dir, tag)


def _guitar_piano(mix: np.ndarray, sr: int, cache_dir: Path, tag: str, cfg: Config) -> dict[str, np.ndarray]:
    """Guitar and piano stems, or nothing if the 6-stem model can't run (first use downloads
    it). Those two checks are then skipped; the rest of the analysis still works."""
    if not cfg.get("layers.six_stem", True):
        return {}
    try:
        return guitar_piano_array(mix, sr, cache_dir, tag)
    except (subprocess.SubprocessError, OSError, RuntimeError) as e:
        print(f"mixlens: skipping guitar/piano detection for {tag}: {e}", file=sys.stderr)
        return {}


def _accompaniment_stems(stems: dict[str, np.ndarray]) -> dict[str, np.ndarray]:
    return {k: stems[k] for k in ("drums", "bass", "other")}


def _split_vocal_accompaniment(stems: dict[str, np.ndarray]) -> tuple[np.ndarray, np.ndarray]:
    """(vocals, everything else) from the 4-stem split."""
    return stems["vocals"], stems["drums"] + stems["bass"] + stems["other"]


def run_checks_only(mix_dir: str | Path, version: str, cfg: Config) -> tuple[list, SongInfo]:
    """`mixlens check`: peak safety only, fast -- no Demucs, no feature extraction."""
    mix_dir = Path(mix_dir)
    song = load_song_yaml(mix_dir)
    paths = find_stem_set(mix_dir, version, required=("mix",))
    mix, sr = load_wav(paths["mix"], target_sr=cfg.sample_rate)
    results = run_peak_checks(mix, sr, cfg, song.bpm)
    return results, song


def _detect_bpm(mix_dir: Path, stems: StemSet) -> SongInfo:
    """No BPM typed in: detect it, write it to song.yaml (marked as detected, so the UI can say
    so), and turn any sections entered in bars into seconds now that there's a tempo."""
    import yaml

    from mixlens.dsp.structure import estimate_tempo
    from mixlens.io.loader import to_mono
    from mixlens.io.sidecar import seconds_from_bars

    bpm = estimate_tempo(to_mono(stems.mix), stems.sr) or 120.0
    yml = Path(mix_dir) / "song.yaml"
    data = yaml.safe_load(yml.read_text()) or {}
    data.update({"bpm": round(float(bpm), 1), "bpm_detected": True})
    bars = data.get("section_bars") or {}
    if bars:
        data["sections"] = {k: [round(s, 3) for s in seconds_from_bars(int(a), int(b), bpm)] for k, (a, b) in bars.items()}
    yml.write_text(yaml.dump(data, sort_keys=False))
    return load_song_yaml(mix_dir)


def _no_vocal(split: dict[str, np.ndarray]) -> bool:
    """The separator found next to no vocal: the song is an instrumental."""
    vocal = float(np.sqrt(np.mean(np.square(split["vocals"]))) + 1e-12)
    rest = float(np.sqrt(np.mean(np.square(split["drums"] + split["bass"] + split["other"]))) + 1e-12)
    return 20 * np.log10(vocal / rest) < -30


def _mark_instrumental(mix_dir: Path) -> SongInfo:
    import yaml

    yml = Path(mix_dir) / "song.yaml"
    data = yaml.safe_load(yml.read_text()) or {}
    data.update({"instrumental": True, "instrumental_detected": True})
    yml.write_text(yaml.dump(data, sort_keys=False))
    return load_song_yaml(mix_dir)


def _named_sections(timeline: dict, song: SongInfo) -> dict:
    """Keep the song's own section names and BPM with its timeline, for saying 'hook1'
    rather than 'bars 33 to 48'."""
    return {**timeline, "bpm": song.bpm, "named_sections": {k: list(v) for k, v in song.sections.items()}}


def analyze_version(
    mix_dir: str | Path,
    version: str,
    cfg: Config,
    repo: Repo,
    cache_root: str | Path,
    force: bool = False,
) -> dict:
    """Full analysis: peak checks + all features (reference path via Demucs +
    internal path from your true stems). Skips re-analysis when the stem
    content hash is unchanged from what's stored (unless `force`)."""
    mix_dir = Path(mix_dir)
    cache_root = Path(cache_root)
    song = load_song_yaml(mix_dir)
    stems = load_stem_set(mix_dir, version, target_sr=cfg.sample_rate, instrumental=song.instrumental)
    if not song.bpm:
        song = _detect_bpm(mix_dir, stems)

    current_hash = stems_hash(stems.paths)
    stored_hash = repo.get_version_stem_hash(song.song, version)
    if not force and stored_hash == current_hash:
        return {"skipped": True, "reason": "unchanged stems", "song": song.song, "version": version}

    repo.upsert_song(song.song, song.style, song.bpm, instrumental=song.instrumental)
    version_id = repo.upsert_version(song.song, version, current_hash, cfg.text_hash)

    check_results = run_peak_checks(mix=stems.mix, sr=stems.sr, cfg=cfg, bpm=song.bpm, extra_stems=stems.as_dict())
    repo.clear_version_results(version_id)
    repo.insert_checks(version_id, check_results)

    demucs_cache = cache_root / DEMUCS_CACHE_DIRNAME
    tag = f"{song.song}__{version}__mix"
    split = _demucs_stems(stems.mix, stems.sr, demucs_cache, tag)
    extra = _guitar_piano(stems.mix, stems.sr, demucs_cache, tag, cfg)
    if not song.instrumental and not stems.has_vocal_stems and _no_vocal(split):
        song = _mark_instrumental(mix_dir)
        repo.upsert_song(song.song, song.style, song.bpm, instrumental=True)
    if song.instrumental:
        # No vocal anywhere: whole-mix measurements, plus how the drums, bass
        # and everything else sit together. Measured exactly like a reference's
        # vocals-removed version so the two are comparable.
        accompaniment = _accompaniment_stems(split)
        feature_rows = extract_whole_mix(stems.mix, stems.sr, cfg)
        feature_rows += extract_section_dynamics(stems.mix, stems.sr, cfg, song.sections)
        feature_rows += extract_mix_balance(sum(accompaniment.values()), accompaniment, stems.sr, cfg)
        layers = extract_layers(sum(accompaniment.values()), accompaniment, stems.sr, cfg, bpm=song.bpm, extra=extra)
    else:
        vocal_demucs, inst_demucs = _split_vocal_accompaniment(split)
        if stems.has_vocal_stems:
            feature_rows = extract_all(
                stems, cfg, vocal_demucs=vocal_demucs, inst_demucs=inst_demucs, sections=song.sections
            )
            feature_rows += _own_vocal_rows(stems, cfg)
        else:
            # Just the mix: everything measured from the separated vocal and instrumental, the
            # same way references are. Only the exact reverb readings need the vocal stems.
            feature_rows = extract_whole_mix(stems.mix, stems.sr, cfg)
            feature_rows += extract_vocal_inst_pair(vocal_demucs, inst_demucs, stems.sr, cfg, sections=song.sections)
        feature_rows += extract_mix_balance(stems.mix, split, stems.sr, cfg)
        # Measured on the separated vocal, exactly like the references', so the two compare fairly.
        feature_rows += extract_vocal_chain(vocal_demucs, stems.sr, cfg)
        layers = extract_layers(stems.mix, split, stems.sr, cfg, bpm=song.bpm, extra=extra)
    feature_rows += layers.rows
    flat_top = flat_top_ratio(stems.mix, cfg)
    if not song.instrumental:
        feature_rows += extract_section_dynamics(stems.mix, stems.sr, cfg, song.sections)
    feature_rows = feature_rows + [FeatureRow(feature="flat_top_ratio", value=flat_top), _ceiling_row(stems.mix, stems.sr, cfg)]

    repo.insert_features("version", version_id, feature_rows)
    repo.set_timeline("version", version_id, _named_sections(layers.timeline, song))

    return {
        "skipped": False,
        "song": song.song,
        "version": version,
        "version_id": version_id,
        "n_checks": len(check_results),
        "n_features": len(feature_rows),
    }


def analyze_reference(ref: RefEntry, references_dir: str | Path, cfg: Config, repo: Repo, cache_root: str | Path) -> dict:
    """Split a reference track and extract its reference-path features."""
    references_dir = Path(references_dir)
    cache_root = Path(cache_root)
    audio_path = references_dir / ref.path
    if not audio_path.exists():
        raise FileNotFoundError(f"Reference audio not found: {audio_path}")

    h = audio_hash(audio_path)
    tags = list(ref.all_tags)
    ref_id = repo.upsert_ref(ref.path, ref.style, ref.artist, ref.title, h, ref.note, tags)

    mix, sr = load_wav(audio_path, target_sr=cfg.sample_rate)
    demucs_cache = cache_root / DEMUCS_CACHE_DIRNAME
    tag = f"ref__{Path(ref.path).stem}__{h[:8]}"
    split = _demucs_stems(mix, sr, demucs_cache, tag)
    extra = _guitar_piano(mix, sr, demucs_cache, tag, cfg)
    vocal, inst = _split_vocal_accompaniment(split)

    rows = extract_whole_mix(mix, sr, cfg)
    rows += extract_vocal_inst_pair(vocal, inst, sr, cfg, include_translation=False)
    rows += extract_mix_balance(mix, split, sr, cfg)
    full_layers: LayerAnalysis = extract_layers(mix, split, sr, cfg, extra=extra)
    rows += full_layers.rows
    rows += extract_vocal_chain(split["vocals"], sr, cfg)
    repo.replace_features("ref", ref_id, rows)
    repo.set_timeline("ref", ref_id, full_layers.timeline)

    # The same measurements on the vocals-removed accompaniment (drums, bass and
    # everything else), for comparing instrumentals against this reference.
    accompaniment = _accompaniment_stems(split)
    acc_id = repo.upsert_ref(
        ref.path + ACCOMPANIMENT_TAG, ref.style + INSTRUMENTAL_SUFFIX, ref.artist, ref.title, h, ref.note, tags
    )
    acc_mix = sum(accompaniment.values())
    acc_layers = extract_layers(acc_mix, accompaniment, sr, cfg, extra=extra)
    repo.replace_features(
        "ref", acc_id,
        extract_whole_mix(inst, sr, cfg) + extract_mix_balance(acc_mix, accompaniment, sr, cfg) + acc_layers.rows,
    )
    repo.set_timeline("ref", acc_id, acc_layers.timeline)
    return {"ref_id": ref_id, "path": ref.path, "style": ref.style, "n_features": len(rows)}


def build_style_envelopes(repo: Repo, style: str) -> dict[str, int]:
    """(Re)build the envelope for `style` and its accompaniment variant.
    Returns {envelope style key: number of entries} for whatever got built."""
    from mixlens.compare.envelope import build_envelopes

    built: dict[str, int] = {}
    for key in (style, style + INSTRUMENTAL_SUFFIX):
        df = repo.get_features_for_style(key, entity="ref")
        if df.empty:
            repo.replace_envelopes(key, [])  # last reference removed: don't keep a stale range
            continue
        envelopes = build_envelopes(df)
        repo.replace_envelopes(key, envelopes)
        built[key] = len(envelopes)
    return built


def score_version_against_envelopes(
    repo: Repo, version_id: int, style: str, cfg: Config
) -> list[DeviationResult]:
    """Compare a version's stored features against its style's envelopes."""
    envelopes = repo.get_envelopes(style)
    features = repo.get_features(entity="version", entity_id=version_id)
    results = []
    for _idx, row in features.iterrows():
        key = (row["feature"], row["band"])
        env = envelopes.get(key)
        if env is None:
            continue
        results.append(evaluate(row["value"], env, cfg))
    return results


def build_hints(results: list[DeviationResult], repo: Repo, version_id: int, cfg: Config) -> list[dict]:
    hint_rules = cfg.get("hints", [])
    features = repo.get_features(entity="version", entity_id=version_id)
    extra_values = {row["feature"]: row["value"] for _i, row in features.iterrows() if row["band"] == ""}
    return match_hints(results, hint_rules, extra_values=extra_values)


def reference_range_key(style: str, instrumental: bool, refs_have_vocals: bool = True, song: str | None = None) -> str:
    """Which reference range a song is compared against: the references ticked for it
    in the bank.
    Instrumentals use the references measured with vocals removed, unless the
    references are themselves instrumentals."""
    vocals_removed = instrumental and refs_have_vocals
    if song:
        return song_range_key(song, vocals_removed)
    return style + INSTRUMENTAL_SUFFIX if vocals_removed else style


def trusted_song_range(repo: Repo, song: str, instrumental: bool, refs_have_vocals: bool = True) -> dict | None:
    """The song's reference range, or None when too few of its references are measured to lean on."""
    env = repo.get_envelopes(reference_range_key("", instrumental, refs_have_vocals, song=song))
    return env if reference_count(env) >= MIN_REFERENCES else None


def recommendations_for(repo: Repo, cfg: Config, version_id: int, range_key: str):
    """(recommendations, deviation results, has a reference range) for one analyzed version."""
    from mixlens.compare.recommend import recommend

    features = repo.get_features(entity="version", entity_id=version_id)
    values = {(r["feature"], r["band"]): float(r["value"]) for _i, r in features.iterrows()}
    envelopes = repo.get_envelopes(range_key)
    results = [evaluate(v, envelopes[k], cfg) for k, v in values.items() if k in envelopes]
    rules = {r["id"]: r for r in cfg.get("hints", [])}
    scalars = {f: v for (f, b), v in values.items() if b == ""}
    hints = match_hints(results, list(rules.values()), extra_values=scalars)
    recs = recommend(repo.get_checks(version_id), values, results, hints, rules, bool(envelopes))
    n_refs = reference_count(envelopes)
    if envelopes and n_refs < MIN_REFERENCES:
        from mixlens.compare.recommend import NOTE, Recommendation

        recs.append(Recommendation(
            NOTE, f"Only {n_refs} reference{'s' if n_refs != 1 else ''} in this set",
            "With so few, the 'normal range' is almost a single point, so most things can't show up as out of range and "
            "these comparisons can't be trusted yet.",
            f"Tick more references for this song on the References page (at least {MIN_REFERENCES}, ideally 8 to 20)."))
    return recs, results, bool(envelopes)


def arrangement_for(repo: Repo, version_id: int, range_key: str, instrumental: bool = False, target_ref: int | None = None):
    """The arrangement report for one analyzed version, against every reference in the
    set or just `target_ref`."""
    from mixlens.compare.arrangement import RefTable, build_arrangement

    features = repo.get_features(entity="version", entity_id=version_id)
    values = {(r["feature"], r["band"]): float(r["value"]) for _i, r in features.iterrows()}
    table = RefTable(repo.get_features_for_style(range_key, entity="ref"), repo.get_ref_titles(range_key))
    return build_arrangement(values, table, repo.get_envelopes(range_key), repo.get_timeline("version", version_id),
                             instrumental=instrumental, target_ref=target_ref)


def mix_plan_for(repo: Repo, cfg: Config, song: str, version: str, version_id: int, range_key: str, instrumental: bool = False,
                 target_ref: int | None = None) -> dict:
    """Everything the assistant says about one version: plan, arrangement report, and
    what changed since the version before it. The plan gathers every tab's findings:
    safety, arrangement, balance, the vocal chain, tone, depth and dynamics."""
    from mixlens.compare.plan import plan_titles, progress_since

    out = _plan_one(repo, cfg, song, version_id, range_key, instrumental, target_ref)
    out["progress"] = None
    versions = repo.get_versions_for_song(song)
    earlier = versions[versions["version_id"] < version_id]
    if not earlier.empty:
        prev = earlier.iloc[-1]
        before = _plan_one(repo, cfg, song, int(prev["version_id"]), range_key, instrumental, target_ref)
        out["progress"] = progress_since(str(prev["version"]), plan_titles(before["plan"]), plan_titles(out["plan"]))
    return out


def _plan_one(repo: Repo, cfg: Config, song: str, version_id: int, range_key: str, instrumental: bool,
              target_ref: int | None) -> dict:
    from mixlens.compare.balance import build_balance
    from mixlens.compare.consistency import looks_unmastered
    from mixlens.compare.plan import build_plan, depth_item, vocal_items

    recs, results, has_range = recommendations_for(repo, cfg, version_id, range_key)
    report = arrangement_for(repo, version_id, range_key, instrumental, target_ref)
    feats = repo.get_features(entity="version", entity_id=version_id)
    values = {(r["feature"], r["band"]): float(r["value"]) for _i, r in feats.iterrows()}
    unmastered = looks_unmastered(values)
    envelopes = repo.get_envelopes(range_key)
    extra, covered = [], set()
    if reference_count(envelopes) >= MIN_REFERENCES:
        balance = build_balance(values, envelopes)
        card, what = depth_item(balance.depth if balance else None)
        if card:
            extra.append(card)
            covered |= what
    if not instrumental:
        cards, what = vocal_items(vocal_chain_for(repo, version_id, song))
        extra += cards
        covered |= what
    plan = build_plan(recs, report, has_range, unmastered=unmastered, extra=extra, covered=covered,
                      ignored=set(repo.ignored_suggestions(song)))
    return {"recs": recs, "results": results, "has_range": has_range, "report": report, "plan": plan, "unmastered": unmastered}


# ---------------------------------------------------------------- vocal chain
VOCAL_FEATURE = "vc_steady"   # the newest vocal-chain reading: missing means it needs measuring


def _missing_vocal_rows(repo: Repo, entity: str, entity_id: int, vocal: np.ndarray, sr: int, cfg: Config) -> list[FeatureRow]:
    """Everything the vocal chain needs, or only the newest readings when the slower ones are already there."""
    have = set(repo.get_features(entity=entity, entity_id=entity_id)["feature"])
    return sound_rows(vocal, sr) if "vc_ltas" in have else extract_vocal_chain(vocal, sr, cfg)


def _own_vocal_rows(stems: StemSet, cfg: Config) -> list[FeatureRow]:
    """The vocal chain read from your own dry and wet files ("_true"), to check the separated vocal's readings
    against, plus the reverb readings only your own files can give."""
    own = extract_vocal_chain(stems.vox_dry + stems.vox_wet, stems.sr, cfg)
    return [FeatureRow(r.feature + "_true", r.value, r.band) for r in own] + return_rows(stems.vox_dry, stems.vox_wet, stems.sr)


def add_vocal_chain_to_reference(ref: RefEntry, references_dir: str | Path, cfg: Config, repo: Repo, cache_root: str | Path) -> bool:
    """Measure the vocal chain of an already-measured reference. Quick: the separation is
    cached from when it was measured. Returns False when the audio is missing."""
    audio_path = Path(references_dir) / ref.path
    if not audio_path.exists():
        return False
    refs = repo.list_refs()
    row = refs[refs["path"] == ref.path]
    if row.empty:
        return False
    mix, sr = load_wav(audio_path, target_sr=cfg.sample_rate)
    tag = f"ref__{Path(ref.path).stem}__{audio_hash(audio_path)[:8]}"
    split = _demucs_stems(mix, sr, Path(cache_root) / DEMUCS_CACHE_DIRNAME, tag)
    ref_id = int(row.iloc[0]["ref_id"])
    repo.insert_features("ref", ref_id, _missing_vocal_rows(repo, "ref", ref_id, split["vocals"], sr, cfg))
    return True


def _ceiling_row(mix: np.ndarray, sr: int, cfg: Config) -> FeatureRow:
    return FeatureRow(feature=CEILING_FEATURE, value=ceiling_share(mix, oversample=cfg.get("peaks.oversample_factor", 4), sr=sr))


def add_ceiling_share_to_version(mix_dir: str | Path, version: str, cfg: Config, repo: Repo) -> bool:
    """Measure how often an already-analyzed version's peaks sit on a limiter ceiling (a second or two)."""
    mix_dir = Path(mix_dir)
    song = load_song_yaml(mix_dir)
    versions = repo.get_versions_for_song(song.song)
    row = versions[versions["version"] == version]
    if row.empty:
        return False
    mix, sr = load_wav(find_stem_set(mix_dir, version, required=("mix",))["mix"], target_sr=cfg.sample_rate)
    repo.insert_features("version", int(row.iloc[0]["version_id"]), [_ceiling_row(mix, sr, cfg)])
    return True


def add_vocal_chain_to_version(mix_dir: str | Path, version: str, cfg: Config, repo: Repo, cache_root: str | Path) -> bool:
    """Measure the vocal chain of an already-analyzed version of a song with vocals."""
    mix_dir = Path(mix_dir)
    song = load_song_yaml(mix_dir)
    if song.instrumental:
        return False
    versions = repo.get_versions_for_song(song.song)
    row = versions[versions["version"] == version]
    if row.empty:
        return False
    stems = load_stem_set(mix_dir, version, target_sr=cfg.sample_rate, instrumental=song.instrumental)
    split = _demucs_stems(stems.mix, stems.sr, Path(cache_root) / DEMUCS_CACHE_DIRNAME, f"{song.song}__{version}__mix")
    version_id = int(row.iloc[0]["version_id"])
    rows = _missing_vocal_rows(repo, "version", version_id, split["vocals"], stems.sr, cfg)
    if stems.has_vocal_stems:
        rows += _own_vocal_rows(stems, cfg)
    repo.insert_features("version", version_id, rows)
    return True


def vocal_chain_for(repo: Repo, version_id: int, song: str):
    """Your vocal chain against this song's vocal references (its mix references unless you
    picked different ones), and against the sound you're after where you've named one."""
    from mixlens.compare.vocalchain import build_vocal_chain
    from mixlens.compare.vocalsound import LIBRARY_FEATURES, Sound

    feats = repo.get_features(entity="version", entity_id=version_id)
    yours = {(r["feature"], r["band"]): float(r["value"]) for _i, r in feats.iterrows()}
    paths = repo.vocal_ref_paths(song)
    refs = repo.features_for_paths(paths)
    per_ref = [{(r["feature"], r["band"]): float(r["value"]) for _i, r in g.iterrows()} for _rid, g in refs.groupby("entity_id")]
    info = repo.get_song(song) or {}
    sound = Sound(repo.vocal_sound(song), repo.reference_values(LIBRARY_FEATURES))
    return build_vocal_chain(yours, per_ref, set(repo.vocal_pins()), info.get("bpm"), sound)

"""Parse song.yaml and references/references.yaml sidecar files."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml


@dataclass(frozen=True)
class SongInfo:
    song: str
    style: str
    bpm: float | None  # None until typed in or detected at analysis
    sections: dict[str, tuple[float, float]]
    instrumental: bool = False
    section_bars: dict[str, tuple[int, int]] = field(default_factory=dict)  # as typed: first and last bar, from 1


@dataclass(frozen=True)
class RefEntry:
    path: str
    style: str  # the first tag; kept so older files and per-style tools still work
    artist: str
    title: str
    note: str = ""
    tags: tuple[str, ...] = ()

    @property
    def all_tags(self) -> tuple[str, ...]:
        return self.tags or ((self.style,) if self.style else ())


def clean_tags(tags) -> list[str]:
    """Lower-case, trimmed, no blanks or repeats, in the order given."""
    if isinstance(tags, str):
        tags = tags.split(",")
    return list(dict.fromkeys(t.strip().lower() for t in (tags or []) if t and t.strip()))


def load_song_yaml(directory: str | Path) -> SongInfo:
    p = Path(directory) / "song.yaml"
    if not p.exists():
        raise FileNotFoundError(f"No song.yaml in {directory}")
    data = yaml.safe_load(p.read_text()) or {}
    sections_raw = data.get("sections", {}) or {}
    sections = {name: (float(rng[0]), float(rng[1])) for name, rng in sections_raw.items()}
    return SongInfo(
        song=data["song"],
        style=str(data.get("style") or ""),
        bpm=float(data["bpm"]) if data.get("bpm") else None,
        sections=sections,
        instrumental=bool(data.get("instrumental", False)),
        section_bars={n: (int(r[0]), int(r[1])) for n, r in (data.get("section_bars") or {}).items()},
    )


def load_references_yaml(references_dir: str | Path) -> list[RefEntry]:
    p = Path(references_dir) / "references.yaml"
    if not p.exists():
        return []
    data = yaml.safe_load(p.read_text()) or []
    entries = []
    for row in data:
        tags = clean_tags(row.get("tags") or [row.get("style", "")])
        entries.append(
            RefEntry(
                path=row["path"],
                style=(tags[0] if tags else str(row.get("style", "") or "")),
                artist=row.get("artist", "") or "",
                title=row.get("title", "") or "",
                note=row.get("note", "") or "",
                tags=tuple(tags),
            )
        )
    return entries


def _row(e: RefEntry) -> dict:
    return {"path": e.path, "style": e.style, "tags": list(e.all_tags), "artist": e.artist, "title": e.title, "note": e.note}


def seconds_from_bars(first_bar: int, last_bar: int, bpm: float) -> tuple[float, float]:
    """Bars as shown in Logic's ruler (counted from 1, 4/4) -> (start, end) in seconds.
    `last_bar` is inclusive, so a section running bars 9 to 24 ends where bar 25 begins."""
    bar = 240.0 / bpm
    return (first_bar - 1) * bar, last_bar * bar


def bar_from_seconds(t_sec: float, bpm: float | None) -> float | None:
    """4/4 bar number, per spec section 2: bar = t * bpm / 240 + 1."""
    if not bpm:
        return None
    return t_sec * bpm / 240.0 + 1.0


def register_paths(paths: list[Path], style, references_dir: str | Path) -> list[RefEntry]:
    """Append any of `paths` (files under `references_dir`) not already in
    references.yaml. Returns just the newly added entries. Doesn't analyze
    anything -- `build-envelopes` picks registered files up later."""
    references_dir = Path(references_dir)
    refs_yaml_path = references_dir / "references.yaml"
    existing_paths = {e.path for e in load_references_yaml(references_dir)}
    tags = clean_tags(style)  # a single style or a list of tags

    new_entries: list[RefEntry] = []
    for p in paths:
        try:
            rel = p.resolve().relative_to(references_dir.resolve())
        except ValueError:
            continue
        rel_str = str(rel)
        if rel_str in existing_paths:
            continue
        new_entries.append(RefEntry(path=rel_str, style=tags[0] if tags else "", artist="", title=p.stem, note="", tags=tuple(tags)))
        existing_paths.add(rel_str)

    if new_entries:
        data = yaml.safe_load(refs_yaml_path.read_text()) if refs_yaml_path.exists() else []
        data = (data or []) + [_row(e) for e in new_entries]
        refs_yaml_path.write_text(yaml.dump(data, sort_keys=False, allow_unicode=True))
    return new_entries


def register_references(patterns: list[str], style: str, references_dir: str | Path) -> list[RefEntry]:
    """Glob `patterns` (relative to the cwd) and register the matches. Used by
    `mixlens ref add`."""
    paths = [p for pattern in patterns for p in sorted(Path().glob(pattern))]
    return register_paths(paths, style, references_dir)


def update_reference_meta(references_dir: str | Path, path: str, artist: str, title: str, note: str, tags=None) -> None:
    """Edit artist/title/note (and tags, when given) for one registered reference."""
    refs_yaml_path = Path(references_dir) / "references.yaml"
    data = yaml.safe_load(refs_yaml_path.read_text()) or []
    for row in data:
        if row["path"] == path:
            row.update({"artist": artist, "title": title, "note": note})
            if tags is not None:
                cleaned = clean_tags(tags)
                row["tags"] = cleaned
                row["style"] = cleaned[0] if cleaned else ""
    refs_yaml_path.write_text(yaml.dump(data, sort_keys=False, allow_unicode=True))


def remove_reference(references_dir: str | Path, path: str, delete_file: bool = True) -> None:
    """Drop one reference from references.yaml (and its copied audio file)."""
    references_dir = Path(references_dir)
    yml = references_dir / "references.yaml"
    data = yaml.safe_load(yml.read_text()) or []
    yml.write_text(yaml.dump([r for r in data if r["path"] != path], sort_keys=False, allow_unicode=True))
    if delete_file:
        (references_dir / path).unlink(missing_ok=True)

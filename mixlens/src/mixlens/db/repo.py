"""SQLite repository: insert/query helpers returning DataFrames or dataclasses."""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from mixlens.compare.envelope import Envelope, build_envelopes, drop_thin
from mixlens.compare.vocalsound import DEFAULT_SOUND
from mixlens.checks.peaks import CheckResult
from mixlens.types import FeatureRow

SCHEMA_PATH = Path(__file__).parent / "schema.sql"

# A reference range is named by a key. "<style>" (and "<style>::instrumental") are the old
# per-style ranges; "song:<song_id>" (and "song:<song_id>::instrumental") are the references
# ticked for one song in the bank, worked out fresh each time so they're never stale. Tags
# only help find songs: a song is compared with exactly the references ticked for it.
SONG_KEY = "song:"
INSTRUMENTAL_SUFFIX = "::instrumental"
ACCOMPANIMENT_TAG = "#accompaniment"


def song_range_key(song_id: str, instrumental: bool = False) -> str:
    return SONG_KEY + song_id + (INSTRUMENTAL_SUFFIX if instrumental else "")


def _parse_song_key(key: str) -> tuple[str, bool] | None:
    if not key.startswith(SONG_KEY):
        return None
    rest = key[len(SONG_KEY):]
    instrumental = rest.endswith(INSTRUMENTAL_SUFFIX)
    return (rest[: -len(INSTRUMENTAL_SUFFIX)] if instrumental else rest), instrumental


def _tags(raw, style) -> list[str]:
    try:
        tags = json.loads(raw) if raw else []
    except (TypeError, ValueError):
        tags = []
    return tags or ([style.split(INSTRUMENTAL_SUFFIX)[0]] if style else [])


IGNORED = "ignored_suggestions"

class Repo:
    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        # check_same_thread=False: the UI (Streamlit) reruns the script on a
        # different worker thread each time and reuses one cached Repo across
        # reruns, so the connection must be usable from more than the thread
        # that created it. The lock below is what actually keeps access safe,
        # since sqlite3 connections still aren't safe for concurrent use.
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._lock = threading.Lock()
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.executescript(SCHEMA_PATH.read_text())
        # Databases created before instrumental mode lack this column.
        cols = {row[1] for row in self._conn.execute("PRAGMA table_info(songs)")}
        if "instrumental" not in cols:
            self._conn.execute("ALTER TABLE songs ADD COLUMN instrumental INTEGER DEFAULT 0")
        # ...and databases from before the tagged song bank lack this one.
        if "tags" not in {row[1] for row in self._conn.execute("PRAGMA table_info(refs)")}:
            self._conn.execute("ALTER TABLE refs ADD COLUMN tags TEXT")
        self._conn.commit()
        self._inode = self.db_path.stat().st_ino

    def _ensure_connected(self) -> None:
        """If the database file was deleted or replaced while we held it open
        (reset script, restore from backup), reconnect instead of failing with
        'disk I/O error' on a file that no longer exists."""
        try:
            same = self.db_path.exists() and self._inode == self.db_path.stat().st_ino
        except OSError:
            same = False
        if same:
            return
        try:
            self._conn.close()
        except sqlite3.Error:
            pass
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._init_schema()

    @contextmanager
    def cursor(self):
        with self._lock:
            self._ensure_connected()
            cur = self._conn.cursor()
            try:
                yield cur
                self._conn.commit()
            finally:
                cur.close()

    def _read_sql(self, query: str, params=()) -> pd.DataFrame:
        with self._lock:
            self._ensure_connected()
            return pd.read_sql_query(query, self._conn, params=params)

    def close(self) -> None:
        self._conn.close()

    # -- songs / versions -----------------------------------------------

    def upsert_song(self, song_id: str, style: str, bpm: float, instrumental: bool = False) -> None:
        with self.cursor() as cur:
            cur.execute(
                "INSERT INTO songs (song_id, style, bpm, instrumental) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(song_id) DO UPDATE SET style=excluded.style, bpm=excluded.bpm, "
                "instrumental=excluded.instrumental",
                (song_id, style, bpm, int(instrumental)),
            )

    def list_styles(self) -> list[str]:
        with self.cursor() as cur:
            cur.execute("SELECT DISTINCT style FROM songs WHERE style IS NOT NULL")
            return [r[0] for r in cur.fetchall()]

    def get_song(self, song_id: str) -> dict | None:
        with self.cursor() as cur:
            cur.execute("SELECT style, bpm, instrumental FROM songs WHERE song_id=?", (song_id,))
            row = cur.fetchone()
        if not row:
            return None
        return {"style": row[0], "bpm": row[1], "instrumental": bool(row[2])}

    def upsert_version(self, song_id: str, version: str, stem_hash: str, config_hash: str) -> int:
        now = datetime.now(timezone.utc).isoformat()
        with self.cursor() as cur:
            cur.execute(
                "INSERT INTO versions (song_id, version, analyzed_at, stem_hash, config_hash) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(song_id, version) DO UPDATE SET "
                "analyzed_at=excluded.analyzed_at, stem_hash=excluded.stem_hash, config_hash=excluded.config_hash",
                (song_id, version, now, stem_hash, config_hash),
            )
            cur.execute("SELECT version_id FROM versions WHERE song_id=? AND version=?", (song_id, version))
            return cur.fetchone()[0]

    def get_version_stem_hash(self, song_id: str, version: str) -> str | None:
        with self.cursor() as cur:
            cur.execute("SELECT stem_hash FROM versions WHERE song_id=? AND version=?", (song_id, version))
            row = cur.fetchone()
            return row[0] if row else None

    # -- refs -------------------------------------------------------------

    def upsert_ref(self, path: str, style: str, artist: str, title: str, audio_hash: str, note: str,
                   tags: list[str] | None = None) -> int:
        with self.cursor() as cur:
            cur.execute(
                "INSERT INTO refs (path, style, artist, title, audio_hash, note, tags) VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(path) DO UPDATE SET style=excluded.style, artist=excluded.artist, "
                "title=excluded.title, audio_hash=excluded.audio_hash, note=excluded.note, tags=excluded.tags",
                (path, style, artist, title, audio_hash, note, json.dumps(list(tags or [style]))),
            )
            cur.execute("SELECT ref_id FROM refs WHERE path=?", (path,))
            return cur.fetchone()[0]

    def list_refs(self, style: str | None = None) -> pd.DataFrame:
        q = "SELECT * FROM refs"
        params = ()
        if style:
            q += " WHERE style=?"
            params = (style,)
        return self._read_sql(q, params)

    # -- features / checks --------------------------------------------------

    def insert_features(self, entity: str, entity_id: int, rows: list[FeatureRow]) -> None:
        with self.cursor() as cur:
            cur.executemany(
                "INSERT INTO features (entity, entity_id, feature, band, value) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(entity, entity_id, feature, band) DO UPDATE SET value=excluded.value",
                [(entity, entity_id, r.feature, r.band, r.value) for r in rows],
            )

    def replace_features(self, entity: str, entity_id: int, rows: list[FeatureRow]) -> None:
        """Measuring again starts clean, so a reading that no longer applies doesn't linger."""
        with self.cursor() as cur:
            cur.execute("DELETE FROM features WHERE entity=? AND entity_id=?", (entity, entity_id))
        self.insert_features(entity, entity_id, rows)

    def insert_checks(self, version_id: int, results: list[CheckResult]) -> None:
        with self.cursor() as cur:
            cur.executemany(
                "INSERT INTO checks (version_id, check_name, level, value, t_sec, bar, stem) VALUES (?, ?, ?, ?, ?, ?, ?)",
                [(version_id, r.check, r.level, r.value, r.t_sec, r.bar, r.stem) for r in results],
            )

    def get_features(self, entity: str | None = None, entity_id: int | None = None) -> pd.DataFrame:
        q = "SELECT * FROM features WHERE 1=1"
        params: list = []
        if entity:
            q += " AND entity=?"
            params.append(entity)
        if entity_id is not None:
            q += " AND entity_id=?"
            params.append(entity_id)
        return self._read_sql(q, params)

    def get_features_for_style(self, style: str, entity: str = "ref") -> pd.DataFrame:
        song = _parse_song_key(style)
        if song and entity == "ref":
            ids = self._song_ref_ids(*song)
            if not ids:
                return pd.DataFrame(columns=["entity", "entity_id", "feature", "band", "value", "style"])
            q = f"SELECT f.* FROM features f WHERE f.entity='ref' AND f.entity_id IN ({','.join('?' * len(ids))})"
            return self._read_sql(q, tuple(ids)).assign(style=style)
        if entity == "ref":
            q = (
                "SELECT f.*, r.style AS style FROM features f "
                "JOIN refs r ON f.entity_id = r.ref_id AND f.entity='ref' "
                "WHERE r.style = ?"
            )
        else:
            q = (
                "SELECT f.*, s.style AS style FROM features f "
                "JOIN versions v ON f.entity_id = v.version_id AND f.entity='version' "
                "JOIN songs s ON v.song_id = s.song_id "
                "WHERE s.style = ?"
            )
        return self._read_sql(q, (style,))

    def get_ref_titles(self, style: str) -> dict[int, str]:
        song = _parse_song_key(style)
        if song:
            ids = self._song_ref_ids(*song)
            df = self._read_sql(f"SELECT ref_id, artist, title, path FROM refs WHERE ref_id IN ({','.join('?' * len(ids))})", tuple(ids)) \
                if ids else pd.DataFrame(columns=["ref_id", "artist", "title", "path"])
        else:
            df = self._read_sql("SELECT ref_id, artist, title, path FROM refs WHERE style=?", (style,))
        out: dict[int, str] = {}
        for _i, r in df.iterrows():
            title = r["title"] or str(r["path"]).split("/")[-1].split("#")[0]
            out[int(r["ref_id"])] = f"{r['artist']} - {title}" if r["artist"] else title
        return out

    def get_checks(self, version_id: int) -> pd.DataFrame:
        return self._read_sql("SELECT * FROM checks WHERE version_id=?", (version_id,))

    def clear_version_results(self, version_id: int) -> None:
        """Forget a version's old checks and features before re-analyzing it, so results
        don't pile up and a measurement that no longer applies doesn't linger."""
        with self.cursor() as cur:
            cur.execute("DELETE FROM checks WHERE version_id=?", (version_id,))
            cur.execute("DELETE FROM features WHERE entity='version' AND entity_id=?", (version_id,))

    # -- timelines ------------------------------------------------------

    def set_timeline(self, entity: str, entity_id: int, timeline: dict) -> None:
        with self.cursor() as cur:
            cur.execute(
                "INSERT INTO timelines (entity, entity_id, payload) VALUES (?, ?, ?) "
                "ON CONFLICT(entity, entity_id) DO UPDATE SET payload=excluded.payload",
                (entity, entity_id, json.dumps(timeline)),
            )

    def get_timeline(self, entity: str, entity_id: int) -> dict | None:
        with self.cursor() as cur:
            cur.execute("SELECT payload FROM timelines WHERE entity=? AND entity_id=?", (entity, entity_id))
            row = cur.fetchone()
        return json.loads(row[0]) if row else None

    # -- envelopes ------------------------------------------------------

    def replace_envelopes(self, style: str, envelopes: list[Envelope]) -> None:
        with self.cursor() as cur:
            cur.execute("DELETE FROM envelopes WHERE style=?", (style,))
            cur.executemany(
                "INSERT INTO envelopes (style, feature, band, med, p10, p90, iqr, n) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [(e.style, e.feature, e.band, e.med, e.p10, e.p90, e.iqr, e.n) for e in envelopes],
            )

    def get_envelopes(self, style: str) -> dict[tuple[str, str], Envelope]:
        if _parse_song_key(style):
            features = self.get_features_for_style(style, entity="ref")
            return drop_thin({(e.feature, e.band): e for e in build_envelopes(features)}) if not features.empty else {}
        df = self._read_sql("SELECT * FROM envelopes WHERE style=?", (style,))
        out = {}
        for _idx, row in df.iterrows():
            out[(row["feature"], row["band"])] = Envelope(
                style=row["style"], feature=row["feature"], band=row["band"],
                med=row["med"], p10=row["p10"], p90=row["p90"], iqr=row["iqr"], n=int(row["n"]),
            )
        return out

    # -- the song bank: tags and each song's picked references --------------

    def list_songs(self) -> pd.DataFrame:
        return self._read_sql("SELECT * FROM songs ORDER BY song_id")

    def set_ref_meta(self, path: str, artist: str, title: str, note: str, tags: list[str]) -> None:
        """Keep a measured reference's details in step with the bank (both its rows)."""
        with self.cursor() as cur:
            style = tags[0] if tags else ""   # the first tag, as in references.yaml
            for p, s in ((path, style), (path + ACCOMPANIMENT_TAG, style + INSTRUMENTAL_SUFFIX)):
                cur.execute("UPDATE refs SET style=?, artist=?, title=?, note=?, tags=? WHERE path=?",
                            (s, artist, title, note, json.dumps(list(tags)), p))

    def ref_tags(self) -> dict[str, list[str]]:
        """{path: tags} for measured references (full-mix rows)."""
        df = self._read_sql("SELECT path, style, tags FROM refs")
        return {r["path"]: _tags(r["tags"], r["style"]) for _i, r in df.iterrows() if not str(r["path"]).endswith(ACCOMPANIMENT_TAG)}

    def bank_features(self, instrumental: bool = False) -> pd.DataFrame:
        """Every measured reference in the bank: the full mixes, or the vocals-removed rows for an instrumental."""
        return self._read_sql(
            "SELECT f.entity_id, f.feature, f.band, f.value FROM features f JOIN refs r "
            f"ON f.entity='ref' AND f.entity_id=r.ref_id WHERE r.path {'' if instrumental else 'NOT '}LIKE ?", ("%" + ACCOMPANIMENT_TAG,))

    def features_for_paths(self, paths: list[str]) -> pd.DataFrame:
        """Feature rows of the bank references at `paths` (full mix)."""
        if not paths:
            return pd.DataFrame(columns=["entity_id", "feature", "band", "value"])
        q = (f"SELECT f.entity_id, f.feature, f.band, f.value FROM features f JOIN refs r ON f.entity='ref' AND f.entity_id=r.ref_id "
             f"WHERE r.path IN ({','.join('?' * len(paths))})")
        return self._read_sql(q, tuple(paths))

    def reference_values(self, features: list[str]) -> dict[str, list[float]]:
        """{feature: its value in every measured reference} (full mixes), to say what's a lot and what's a little."""
        df = self._read_sql(f"SELECT f.feature, f.value FROM features f JOIN refs r ON f.entity='ref' AND f.entity_id=r.ref_id "
                            f"WHERE r.path NOT LIKE '%#accompaniment' AND f.band='' AND f.feature IN ({','.join('?' * len(features))})",
                            tuple(features))
        return {f: g["value"].tolist() for f, g in df.groupby("feature")}

    # Per-song and app-wide preferences (song_id '*'), stored as JSON.
    def get_pref(self, song_id: str, key: str, default=None):
        with self.cursor() as cur:
            cur.execute("SELECT value FROM prefs WHERE song_id=? AND key=?", (song_id, key))
            row = cur.fetchone()
        return json.loads(row[0]) if row else default

    def set_pref(self, song_id: str, key: str, value) -> None:
        with self.cursor() as cur:
            cur.execute("INSERT INTO prefs (song_id, key, value) VALUES (?, ?, ?) "
                        "ON CONFLICT(song_id, key) DO UPDATE SET value=excluded.value", (song_id, key, json.dumps(value)))

    def vocal_ref_paths(self, song_id: str) -> list[str]:
        """The references a song's vocal chain is compared with: its own vocal picks, or its
        mix references when none are picked."""
        return self.get_pref(song_id, "vocal_refs") or self.get_song_refs(song_id)

    # ---- suggestions you've chosen to ignore: {item_key: title}, per song or for every song ("*")
    def ignored_suggestions(self, song_id: str) -> dict[str, dict]:
        """{key: {"title", "all_songs"}} for everything ignored on this song, including what's ignored everywhere."""
        out = {k: {"title": t, "all_songs": True} for k, t in self.get_pref("*", IGNORED, {}).items()}
        out.update({k: {"title": t, "all_songs": False} for k, t in self.get_pref(song_id, IGNORED, {}).items() if k not in out})
        return out

    def ignore_suggestion(self, song_id: str, key: str, title: str, all_songs: bool = False) -> None:
        scope = "*" if all_songs else song_id
        current = self.get_pref(scope, IGNORED, {})
        current[key] = title
        self.set_pref(scope, IGNORED, current)

    def unignore_suggestion(self, song_id: str, key: str) -> None:
        """Bring it back on this song. If it was ignored for every song, that ends too."""
        for scope in (song_id, "*"):
            current = self.get_pref(scope, IGNORED, {})
            if current.pop(key, None) is not None:
                self.set_pref(scope, IGNORED, current)

    def vocal_pins(self) -> list[str]:
        """Vocal-chain stages that are never flagged, in any song."""
        return self.get_pref("*", "vocal_pins", [])

    def vocal_sound(self, song_id: str) -> dict[str, str]:
        """The vocal you're after, per dial: this song's own settings, or your usual ones."""
        return {**DEFAULT_SOUND, **self.get_pref("*", "vocal_sound", {}), **self.get_pref(song_id, "vocal_sound", {})}

    def get_song_refs(self, song_id: str) -> list[str]:
        df = self._read_sql("SELECT path FROM song_refs WHERE song_id=? ORDER BY path", (song_id,))
        return df["path"].tolist()

    def set_song_refs(self, song_id: str, paths: list[str]) -> None:
        with self.cursor() as cur:
            cur.execute("DELETE FROM song_refs WHERE song_id=?", (song_id,))
            cur.executemany("INSERT OR IGNORE INTO song_refs (song_id, path) VALUES (?, ?)", [(song_id, p) for p in paths])

    def songs_using(self, paths) -> list[str]:
        """Every song with any of these references ticked, analyzed yet or not."""
        paths = list(paths)
        df = self._read_sql(f"SELECT DISTINCT song_id FROM song_refs WHERE path IN ({','.join('?' * len(paths))}) ORDER BY song_id", tuple(paths))
        return df["song_id"].tolist()

    def _song_ref_ids(self, song_id: str, instrumental: bool) -> list[int]:
        paths = self.get_song_refs(song_id)
        if not paths:
            return []
        wanted = [p + ACCOMPANIMENT_TAG for p in paths] if instrumental else paths
        df = self._read_sql(f"SELECT ref_id FROM refs WHERE path IN ({','.join('?' * len(wanted))})", tuple(wanted))
        return [int(i) for i in df["ref_id"]]

    # -- labels -----------------------------------------------------------

    def set_label(self, version_id: int, rating: str, tag: str = "", note: str = "") -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self.cursor() as cur:
            cur.execute(
                "INSERT INTO labels (version_id, rating, tag, note, labeled_at) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(version_id) DO UPDATE SET rating=excluded.rating, tag=excluded.tag, "
                "note=excluded.note, labeled_at=excluded.labeled_at",
                (version_id, rating, tag, note, now),
            )

    def get_label(self, version_id: int) -> dict | None:
        df = self._read_sql("SELECT * FROM labels WHERE version_id=?", (version_id,))
        return None if df.empty else df.iloc[0].to_dict()

    def get_labels(self) -> pd.DataFrame:
        return self._read_sql("SELECT * FROM labels")

    def get_versions_for_song(self, song_id: str) -> pd.DataFrame:
        return self._read_sql("SELECT * FROM versions WHERE song_id=? ORDER BY version_id", (song_id,))

    def get_all_versions(self) -> pd.DataFrame:
        return self._read_sql("SELECT * FROM versions")

    def data_revision(self) -> tuple:
        """Changes whenever anything is saved, here or by another program: a cheap key for caching
        summaries. Counting rows isn't enough, as measuring again replaces values one for one."""
        with self.cursor() as cur:
            n = cur.execute("SELECT COUNT(*) FROM features").fetchone()[0]
            return n, self._conn.total_changes, cur.execute("PRAGMA data_version").fetchone()[0]

    # -- deleting -----------------------------------------------------------

    def refs_missing_feature(self, style: str, feature: str) -> set[str]:
        """Paths of a style's references (and their vocals-removed rows) that have no `feature` yet,
        e.g. references measured before a new analysis existed."""
        with self.cursor() as cur:
            cur.execute(
                "SELECT r.path FROM refs r WHERE r.style IN (?, ?) AND NOT EXISTS "
                "(SELECT 1 FROM features f WHERE f.entity='ref' AND f.entity_id=r.ref_id AND f.feature=?)",
                (style, style + "::instrumental", feature),
            )
            return {row[0] for row in cur.fetchall()}

    def delete_version(self, song_id: str, version: str) -> None:
        with self.cursor() as cur:
            cur.execute("SELECT version_id FROM versions WHERE song_id=? AND version=?", (song_id, version))
            row = cur.fetchone()
            if not row:
                return
            vid = row[0]
            cur.execute("DELETE FROM features WHERE entity='version' AND entity_id=?", (vid,))
            cur.execute("DELETE FROM checks WHERE version_id=?", (vid,))
            cur.execute("DELETE FROM labels WHERE version_id=?", (vid,))
            cur.execute("DELETE FROM timelines WHERE entity='version' AND entity_id=?", (vid,))
            cur.execute("DELETE FROM versions WHERE version_id=?", (vid,))
            cur.execute("SELECT COUNT(*) FROM versions WHERE song_id=?", (song_id,))
            if cur.fetchone()[0] == 0:
                cur.execute("DELETE FROM songs WHERE song_id=?", (song_id,))

    def delete_ref(self, path: str) -> None:
        """Remove a reference and its derived accompaniment row."""
        with self.cursor() as cur:
            for p in (path, path + ACCOMPANIMENT_TAG):
                cur.execute("SELECT ref_id FROM refs WHERE path=?", (p,))
                row = cur.fetchone()
                if row:
                    cur.execute("DELETE FROM features WHERE entity='ref' AND entity_id=?", (row[0],))
                    cur.execute("DELETE FROM timelines WHERE entity='ref' AND entity_id=?", (row[0],))
                    cur.execute("DELETE FROM refs WHERE ref_id=?", (row[0],))
            cur.execute("DELETE FROM song_refs WHERE path=?", (path,))
            cur.execute("SELECT song_id, value FROM prefs WHERE key='vocal_refs'")
            for song_id, value in cur.fetchall():
                kept = [p for p in json.loads(value) if p != path]
                cur.execute("UPDATE prefs SET value=? WHERE song_id=? AND key='vocal_refs'", (json.dumps(kept), song_id))

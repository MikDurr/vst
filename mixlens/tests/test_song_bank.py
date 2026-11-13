"""The tagged song bank: each song is compared with exactly the references ticked for it."""
import yaml

from mixlens.db.repo import Repo, song_range_key
from mixlens.io.sidecar import load_references_yaml, register_paths, update_reference_meta
from mixlens.pipeline import ACCOMPANIMENT_TAG, INSTRUMENTAL_SUFFIX, reference_range_key
from mixlens.types import FeatureRow


def _ref(repo, path, style, tags, value):
    rid = repo.upsert_ref(path, style, "", path, "h", "", tags)
    repo.insert_features("ref", rid, [FeatureRow("lufs_i", value)])
    acc = repo.upsert_ref(path + ACCOMPANIMENT_TAG, style + INSTRUMENTAL_SUFFIX, "", path, "h", "", tags)
    repo.insert_features("ref", acc, [FeatureRow("lufs_i", value - 1)])


def _bank(tmp_path):
    repo = Repo(tmp_path / "t.db")
    _ref(repo, "a.mp3", "dream", ["dream"], -8.0)
    _ref(repo, "b.mp3", "dream", ["dream", "airy"], -9.0)
    _ref(repo, "c.mp3", "pop", ["pop", "airy"], -6.0)
    repo.upsert_song("song1", "dream", 120)
    return repo


def test_tags_never_pick_references(tmp_path):
    repo = _bank(tmp_path)  # song1's style is 'dream' and two references are tagged 'dream'
    assert repo.get_song_refs("song1") == []
    assert repo.get_envelopes(song_range_key("song1")) == {}
    repo.set_song_refs("song1", ["a.mp3", "b.mp3"])
    env = repo.get_envelopes(song_range_key("song1"))
    assert env[("lufs_i", "")].n == 2 and env[("lufs_i", "")].med == -8.5


def test_picked_refs_cross_styles_and_shared_between_songs(tmp_path):
    repo = _bank(tmp_path)
    repo.upsert_song("song2", "pop", 100)
    repo.set_song_refs("song1", ["b.mp3", "c.mp3"])
    repo.set_song_refs("song2", ["c.mp3"])
    assert repo.get_envelopes(song_range_key("song1"))[("lufs_i", "")].med == -7.5
    assert repo.get_envelopes(song_range_key("song1", True))[("lufs_i", "")].med == -8.5  # vocals removed
    assert repo.get_envelopes(song_range_key("song2"))[("lufs_i", "")].n == 1
    assert sorted(repo.get_ref_titles(song_range_key("song1")).values()) == ["b.mp3", "c.mp3"]
    assert reference_range_key("dream", True, True, song="song1") == "song:song1::instrumental"


def test_deleting_a_ref_drops_it_from_every_song(tmp_path):
    repo = _bank(tmp_path)
    repo.set_song_refs("song1", ["a.mp3", "c.mp3"])
    repo.delete_ref("c.mp3")
    assert repo.get_song_refs("song1") == ["a.mp3"]


def test_tags_round_trip_and_old_files_get_their_style_as_a_tag(tmp_path):
    (tmp_path / "references.yaml").write_text(yaml.dump([{"path": "x.mp3", "style": "dream", "artist": "", "title": "X", "note": ""}]))
    (tmp_path / "y.mp3").write_bytes(b"")
    [old] = load_references_yaml(tmp_path)
    assert old.all_tags == ("dream",)
    register_paths([tmp_path / "y.mp3"], ["Airy ", "dream", "airy"], tmp_path)
    update_reference_meta(tmp_path, "x.mp3", "Artist", "X", "", "pop, 2010s")
    by_path = {e.path: e for e in load_references_yaml(tmp_path)}
    assert by_path["y.mp3"].all_tags == ("airy", "dream") and by_path["y.mp3"].style == "airy"
    assert by_path["x.mp3"].all_tags == ("pop", "2010s") and by_path["x.mp3"].artist == "Artist"

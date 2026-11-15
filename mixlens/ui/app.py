"""Streamlit entry point. `mixlens ui` runs this."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import streamlit as st

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from mixlens.config import load_config
from mixlens.db.repo import Repo

import jobs
import theme
import upkeep
import widgets

PROJECT_ROOT = Path(__file__).resolve().parents[1]

st.set_page_config(page_title="MixLens", page_icon="🎚️", layout="wide", initial_sidebar_state="collapsed")


@st.cache_resource
def get_repo() -> Repo:
    # MIXLENS_DB lets a second instance (testing, a demo) use its own database
    return Repo(Path(os.environ.get("MIXLENS_DB", PROJECT_ROOT / "mixlens.db")))


@st.cache_resource
def get_config():
    return load_config(PROJECT_ROOT / "config.yaml")


def main() -> None:
    theme.apply()
    widgets.keep_state()
    repo = get_repo()
    cfg = get_config()
    pages = ["Library", "Analyze", "Song", "Consistency", "References"]
    if not repo.get_labels().empty or st.session_state.get("page") == "Regret":
        pages.append("Regret")  # appears once you've labeled a version (on a song's page)
    # Other pages request navigation via nav_target; it has to be applied
    # before the radio is created, since a widget's state can't change after.
    old = {"Compare": "Song", "History": "Song"}   # pages that were folded into a song's page
    if st.session_state.get("page") not in pages:
        st.session_state["page"] = old.get(st.session_state.get("page"), "Library")
    target = st.session_state.pop("nav_target", None)
    target = old.get(target, target)
    if target in pages:
        st.session_state["page"] = target
    n_mixes = len(repo.get_all_versions())
    n_refs = int((~repo.list_refs()['path'].str.endswith('#accompaniment')).sum())  # derived rows don't count
    page = theme.topbar(pages, f"{n_mixes} mix{'es' if n_mixes != 1 else ''} · {n_refs} ref{'s' if n_refs != 1 else ''}")
    upkeep.run(repo, cfg, PROJECT_ROOT)  # once per session: bring older mixes and references up to date
    jobs.render_banner()
    changed = st.session_state.get("_last_page") != page
    st.session_state["_last_page"] = page
    theme.scroll_to_top(changed)

    if page == "Library":
        from views import library

        library.render(repo, cfg, PROJECT_ROOT)
    elif page == "Analyze":
        from views import analyze

        analyze.render(repo, cfg, PROJECT_ROOT)
    elif page == "Song":
        from views import compare

        compare.render(repo, cfg, PROJECT_ROOT)
    elif page == "Consistency":
        from views import consistency

        consistency.render(repo, cfg, PROJECT_ROOT)
    elif page == "References":
        from views import references

        references.render(repo, cfg, PROJECT_ROOT)
    elif page == "Regret":
        from views import regret

        regret.render(repo, cfg)


if __name__ == "__main__":
    main()

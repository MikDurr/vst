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
import nav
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
    tabs = [nav.HOME, nav.STUCK, nav.CONSISTENCY, nav.REFERENCES]
    if not repo.get_labels().empty or st.session_state.get("page") == nav.REGRET:
        tabs.append(nav.REGRET)  # appears once you've labeled a version (on a song's page)
    screen = nav.resolve(tabs)
    n_mixes = len(repo.get_all_versions())
    n_refs = int((~repo.list_refs()['path'].str.endswith('#accompaniment')).sum())  # derived rows don't count
    theme.topbar(tabs, f"{n_mixes} mix{'es' if n_mixes != 1 else ''} · {n_refs} ref{'s' if n_refs != 1 else ''}", inside=screen in nav.INSIDE)
    upkeep.run(repo, cfg, PROJECT_ROOT)  # once per session: bring older mixes and references up to date
    jobs.render_banner()
    changed = st.session_state.get("_last_screen") != screen
    st.session_state["_last_screen"] = screen
    theme.scroll_to_top(changed)

    from views import analyze, compare, consistency, library, references, regret, stuck

    render = {nav.HOME: library, nav.SONG: compare, nav.ADD: analyze, nav.STUCK: stuck, nav.CONSISTENCY: consistency,
              nav.REFERENCES: references}.get(screen)
    if render:
        render.render(repo, cfg, PROJECT_ROOT)
    else:
        regret.render(repo, cfg)


if __name__ == "__main__":
    main()

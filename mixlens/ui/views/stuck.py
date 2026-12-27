"""Stuck? page: real bounces of a song's instrument groups, compared with each other, to find out whether
a crowded range is one part or everything piling up. At most three findings, each with one fix."""
from __future__ import annotations

import html
from pathlib import Path

import streamlit as st

import theme
import widgets
from mixlens.pipeline import trusted_song_range
from mixlens.stems.loader import DRY, FULL, VERB, scan_folder
from mixlens.stems.report import CLASH, NOTHING, Finding, Report, Settings, parse_bars, read_settings, run
from mixlens.stems.zones import BUILDUP, CULPRIT, MIXED, PAIR
from views.analyze import _discover_songs
from views.compare import _refs_have_vocals

OTHER = "(a song that isn't in MixLens)"
CHIPS = {CULPRIT: ("fix", "One culprit"), BUILDUP: ("check", "Buildup"), PAIR: ("note", "Two parts"),
         CLASH: ("note", "Two parts"), MIXED: ("check", "No clear pattern")}

BOUNCE_HELP = """\
Make a few bounces from Logic, one per group of instruments, over the **same bar range**, with the **master chain
(Ozone and anything else on Stereo Out) bypassed**:

| File | What's playing |
|---|---|
| `kick.wav` | Only the kick |
| `drums.wav` | All other drums and percussion |
| `bass.wav` | Bass |
| `synths.wav` | Synths, pads, keys |
| `guitars.wav` | Guitars |
| `vocals.wav` | Lead and backing vocals |
| `dry.wav` | **Everything**, with the reverb and delay returns muted (needed) |
| `full.wav` | **Everything**, with the returns on (optional, adds the reverb to the results) |

1. Mute the reverb and delay returns for every group bounce and for `dry`. Reverb sitting directly on a track is fine.
2. Skip groups your song doesn't have, and split or name them however you like (`pads.wav`, `lead.wav`). Every part has
   to be in exactly one group, because the groups are checked against `dry`.
3. Bounce as WAV with Normalize off, and put them all in one folder with nothing else in it.
   Names like `Fantasy__v2__kick.wav` work too.
"""

READ_HELP = """\
- **One culprit:** most of the energy in that range comes from one part. Fix that part.
- **Buildup:** several parts each add a bit. No single one is wrong, so take a little off two of them.
- **Two parts:** two parts are about equally loud in the same place, so neither comes through. One makes room for the other.
- **Mute test:** how much quieter the range gets with a part taken out. It's the same test as muting the part in Logic.
- **Confidence:** how clear-cut it is. If your ears disagree with a finding, trust your ears.

"Too much" means more than this song usually has in that range, or more than your references have. A problem that runs
through the whole song only shows up if the song has at least 3 measured references.
"""


def render(repo, cfg, project_root: Path) -> None:
    theme.page_header("Stuck?", "Something sounds crowded and you can't tell why. Find out if it's one part or everything "
                                "piling up, and the smallest fix.")
    _explain()

    songs = _discover_songs(project_root)
    options = sorted(songs) + [OTHER]
    widgets.follow_current_song("stk_song", options)
    song = st.selectbox("Which song?", options, key="stk_song", help="Uses its tempo, sections and references.")
    if song != OTHER:
        widgets.set_current_song(song, "stk_song")
    folder = widgets.folder_picker("stk", "/Users/you/Music/bounces/fantasy-groups")
    folder = str(Path(folder).expanduser()) if folder else ""
    files, version = _files(folder)
    if not files:
        return

    settings = _settings(Path(folder), songs.get(song))
    c1, c2, c3 = st.columns(3)
    # one set of boxes per song and folder, so another song's tempo is never left in them
    where = f"{song}_{folder}"
    st.session_state.setdefault(f"stk_bpm_{where}", f"{settings.bpm:g}" if settings.bpm else "")
    st.session_state.setdefault(f"stk_first_{where}", settings.first_bar)
    bpm_text = c1.text_input("BPM", key=f"stk_bpm_{where}", placeholder="detected automatically")
    first_bar = c2.number_input("Bounces start at bar", min_value=1, step=1, key=f"stk_first_{where}",
                                help="1 if you bounced from the start. If you only bounced bars 61 to 76, put 61, so the bar numbers match Logic.")
    bars_text = c3.text_input("Only look at bars (optional)", key="stk_bars", placeholder="e.g. 61-76",
                              help="They're still judged against the rest of what you bounced.")
    try:
        bars = parse_bars(bars_text)
        bpm = float(bpm_text) if bpm_text.strip() else None
        if bpm is not None and not 40 <= bpm <= 260:
            raise ValueError("BPM should be between 40 and 260, or blank to detect it.")
    except ValueError as e:
        st.warning(str(e) if "should" in str(e) else "BPM should be a number, or blank to detect it.")
        return

    groups = [n for n in files if n not in (DRY, FULL, VERB)]
    inputs = (song, folder, version, bpm, int(first_bar), bars, tuple((p.name, p.stat().st_mtime) for p in files.values()))
    if st.button("Find what's crowding it", type="primary", key="btn_stk_go", disabled=DRY not in files or len(groups) < 2):
        settings.bpm, settings.first_bar = bpm, int(first_bar)
        st.session_state.pop("_stuck_result", None)
        try:
            with st.spinner("Checking the bounces, then listening to each part against the others…"):
                known = song != OTHER
                refs = trusted_song_range(repo, song, settings.instrumental, _refs_have_vocals(repo, song)) if known else None
                rep = run(folder, cfg, version, bars, refs, settings=settings)
        except (OSError, ValueError, RuntimeError) as e:   # RuntimeError: a file that isn't readable audio
            st.error(str(e))
            return
        st.session_state["_stuck_result"] = (inputs, rep)
    if "_stuck_result" in st.session_state:
        was, rep = st.session_state["_stuck_result"]
        if was == inputs:
            _results(rep, "" if song == OTHER else song)


def _explain() -> None:
    theme.callout("A song's page compares your <b>finished mix with your references</b>, and has to guess the instruments by "
                  "splitting the mix with AI. This compares <b>your own parts with each other</b>, from bounces you make, so it "
                  "knows exactly which sound is which. Use it when you can hear that something's wrong but can't find it.")
    st.markdown('<ol class="steps"><li><b>Bounce your groups</b>Kick, drums, bass, synths, vocals and so on, plus one of everything.</li>'
                "<li><b>Pick the folder</b>MixLens checks that they line up and add up to the whole mix.</li>"
                "<li><b>Get up to three findings</b>Each says who's responsible, where, and one thing to try.</li></ol>",
                unsafe_allow_html=True)
    with st.container(key="help_stuck"):
        with st.expander("How to bounce the groups from Logic"):
            st.markdown(BOUNCE_HELP)
        with st.expander("What the results mean"):
            st.markdown(READ_HELP)


def _files(folder: str) -> tuple[dict[str, Path], str]:
    """The bounces in the folder for one version, saying what was found and what's missing."""
    if not folder:
        return {}, ""
    path = Path(folder)
    if not path.is_dir():
        st.warning("There's no folder there.")
        return {}, ""
    found, _songs = scan_folder(path)
    if not found:
        st.warning("No group bounces in that folder. They need to be WAV files named after what's in them, like kick.wav and dry.wav.")
        return {}, ""
    versions = sorted(found)
    widgets.guard("stk_version", versions)
    version = st.selectbox("Version", versions, index=len(versions) - 1, key="stk_version",
                           format_func=lambda v: v or "(no version in the name)") if len(versions) > 1 else versions[0]
    files = found[version]
    groups = [n.replace("_", " ") for n in files if n not in (DRY, FULL, VERB)]
    st.caption(f"Found {len(groups)} group{'s' if len(groups) != 1 else ''}: {', '.join(groups) or 'none'}. "
               + ("The whole mix without reverb (dry) is there. " if DRY in files else "")
               + ("Reverb is included." if FULL in files or VERB in files else "There's no full bounce, so the reverb isn't part of the results."))
    if DRY not in files:
        st.warning("dry.wav is missing: a bounce of everything playing, with the reverb and delay returns muted. The groups are checked against it.")
    elif len(groups) < 2:
        st.warning("Bounce at least two groups, so there's something to compare.")
    return files, version


def _settings(folder: Path, song_dir: Path | None) -> Settings:
    """The bounce folder's own song.yaml if it has one, or the song's in MixLens."""
    own = read_settings(folder)
    return own if own.song or own.bpm or song_dir is None else read_settings(song_dir)


def _results(rep: Report, song: str) -> None:
    n = len(rep.findings)
    name = " ".join(x for x in (rep.song or song, rep.version) if x) or "This mix"
    st.subheader(f"{name}, bars {rep.first_bar} to {rep.last_bar}")
    for note in rep.notes:
        st.caption(note)
    if not n:
        theme.callout(f"<b>{NOTHING}</b> No range is stronger than usual for this song, and no two parts are fighting over the same spot.")
        return
    st.markdown(f'<p class="summary-line">{"One thing" if n == 1 else f"{n} things"} to try, biggest first. '
                "Do one, listen, then run it again.</p>", unsafe_allow_html=True)
    for f in rep.findings:
        _card(f)


def _card(f: Finding) -> None:
    kind, label = CHIPS[f.kind]
    esc = html.escape
    st.markdown(
        f'<div class="rec"><div class="top"><span class="chip {kind}">{label}</span><h4>{esc(f.title)}</h4></div>'
        f'<p class="where">{esc(f.where[0].upper() + f.where[1:])} <span class="conf">· {esc(f.confidence)} confidence</span></p>'
        f'<p>{esc(f.verdict)}{" " + esc(f.mute) if f.mute else ""}</p>'
        f'<p class="try"><b>Try:</b> {esc(f.fix.text)}</p><p><b>Listen for:</b> {esc(f.fix.listen)}</p></div>', unsafe_allow_html=True)
    with st.container(key=f"help_stk_{f.first}_{f.low:.0f}_{'_'.join(f.groups)}"):
        with st.expander("Show the numbers"):
            st.markdown("\n".join(f"- {d}" for d in f.details))

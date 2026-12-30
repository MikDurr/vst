"""Stuck? page: real bounces of a song's instrument groups, compared with each other, to find out whether
a crowded range is one part or everything piling up. At most three findings, each with one fix, then where the
vocal drifts from its own usual distance to the music."""
from __future__ import annotations

import html
from pathlib import Path

import streamlit as st

import theme
import widgets
from mixlens.pipeline import trusted_song_range
from mixlens.stems.background import is_background
from mixlens.stems.loader import DRY, FULL, VERB, scan_folder
from mixlens.stems.report import CLASH, NOTHING, Finding, Report, Settings, parse_bars, read_settings, run, update_rides
from mixlens.stems.rides import HOW, LISTEN, NO_REVERB, STEADY, Ride, bar_list, save_ride_settings
from mixlens.stems.zones import BUILDUP, CULPRIT, MIXED, PAIR
from views.analyze import _discover_songs
from views.compare import _refs_have_vocals

OTHER = "(a song that isn't in MixLens)"
CHIPS = {CULPRIT: ("fix", "One culprit"), BUILDUP: ("check", "Buildup"), PAIR: ("note", "Two parts"),
         CLASH: ("note", "Two parts"), MIXED: ("check", "No clear pattern")}

BOUNCE_HELP = """\
**Quickest:** the MixLens Bouncer app makes all of these for you. Open your song in Logic, pick **Stuck?** in the app and press
Start (setup is in the README).

**By hand:** make a few bounces from Logic, one per group of instruments, over the **same bar range**, with the **master chain
(Ozone and anything else on Stereo Out) bypassed**:

| File | What's playing |
|---|---|
| `kick.wav` | Only the kick |
| `drums.wav` | All other drums and percussion |
| `bass.wav` | Bass |
| `sub bass.wav` | A sub, 808 or tuned sub kick, if you have one. Keep it apart from the kick and bass to see if they fight |
| `synths.wav` | Synths, pads, keys |
| `guitars.wav` | Guitars |
| `strings.wav` | Strings, real or sampled |
| `brass.wav` | Brass, real or sampled |
| `vocals.wav` | Lead and backing vocals, vocoder included |
| `background.wav` | White noise, a ding, a door slam: anything that isn't an instrument (`misc.wav` and `noise.wav` work too) |
| `dry.wav` | **Everything**, with the reverb and delay returns muted (needed) |
| `full.wav` | **Everything**, with the returns on (optional, adds the reverb to the results) |

1. Mute the reverb and delay returns for every group bounce and for `dry`. Reverb sitting directly on a track is fine.
2. Skip groups your song doesn't have, and split or name them however you like (`pads.wav`, `lead.wav`). Every part has
   to be in exactly one group, because the groups are checked against `dry`.
   **Kick stuck inside a drum loop?** Skip `kick.wav` and put the whole loop in `drums.wav`.
   Put all your background sounds in one file. MixLens never blames them for anything or tells you to change their EQ.
3. Bounce as WAV with Normalize off, and put them all in one folder with nothing else in it.
   Names like `Fantasy__v2__kick.wav` work too.

**Only want the vocal rides?** Three files are enough: `vocals.wav`, `music.wav` (everything else, not named `inst`) and
`dry.wav`. The crowding checks are skipped, because they need the music in separate groups.
"""

READ_HELP = """\
- **One culprit:** most of the energy in that range comes from one part. Fix that part.
- **Buildup:** several parts each add a bit. No single one is wrong, so take a little off two of them.
- **Two parts:** two parts are about equally loud in the same place, so neither comes through. One makes room for the other.
- **Mute test:** how much quieter the range gets with a part taken out. It's the same test as muting the part in Logic.
- **Confidence:** how clear-cut it is. If your ears disagree with a finding, trust your ears.

"Too much" means more than this song usually has in that range, or more than your references have. A problem that runs
through the whole song only shows up if the song has at least 3 measured references.

**Vocal rides** are bars where the vocal drifts from its own usual distance to the music in this song. They never compare
it with your references or say it's too quiet, so a tucked-in vocal stays tucked in.

- Quieter vocal parts are left alone, and a ride never goes over 3 dB.
- **Where does the vocal sit best?** Give the bars where it already feels right, and the rest is matched to those.
- **This is on purpose** drops a ride and stops those bars counting towards what's usual, so other rides can shift a little.
- **Wait** means the vocal clashes with another part there. Fix that first, as it may be all it needs.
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
    files, version = _files(folder, cfg)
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

    groups = [n for n in files if n not in (DRY, FULL, VERB) and not is_background(n, cfg)]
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
            if rep.rides:
                _rides(rep, settings, settings.file or Path(folder) / "song.yaml", cfg, bars)


def _explain() -> None:
    theme.callout("A song's page compares your <b>finished mix with your references</b>, and has to guess the instruments by "
                  "splitting the mix with AI. This compares <b>your own parts with each other</b>, from bounces you make, so it "
                  "knows exactly which sound is which. Use it when you can hear that something's wrong but can't find it.")
    st.markdown('<ol class="steps"><li><b>Bounce your groups</b>Kick, drums, bass, synths, vocals and so on, plus one of everything.</li>'
                "<li><b>Pick the folder</b>MixLens checks that they line up and add up to the whole mix.</li>"
                "<li><b>Get up to three findings</b>Each says who's responsible, where, and one thing to try. With a vocal bounce, you also get the bars where it drifts.</li></ol>",
                unsafe_allow_html=True)
    with st.container(key="help_stuck"):
        with st.expander("How to bounce the groups from Logic"):
            st.markdown(BOUNCE_HELP)
        with st.expander("What the results mean"):
            st.markdown(READ_HELP)


def _files(folder: str, cfg) -> tuple[dict[str, Path], str]:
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
    behind = [n.replace("_", " ") for n in files if is_background(n, cfg)]
    groups = [n.replace("_", " ") for n in files if n not in (DRY, FULL, VERB) and not is_background(n, cfg)]
    st.caption(f"Found {len(groups)} group{'s' if len(groups) != 1 else ''}: {', '.join(groups) or 'none'}. "
               + (f"Background sounds, which won't be judged: {', '.join(behind)}. " if behind else "")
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
    if rep.skipped:      # one vocal file and one music file: only the rides
        st.caption(rep.skipped)
        return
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


# ---------------------------------------------------------------- vocal rides
def _save(yml: Path, target, leave_alone, said: str) -> None:
    """Keep a choice in song.yaml. The rides are worked out again from it on this same click."""
    try:
        save_ride_settings(yml, target, leave_alone)
        st.toast(said)
    except OSError as e:
        st.session_state["_stuck_ride_error"] = f"Couldn't save that to {yml.name}: {e.strerror}."


def _save_target(yml: Path, key: str, want) -> None:
    try:
        target = parse_bars(st.session_state[key])
        if target and target[0] < 1:
            raise ValueError("Bars are counted from 1.")
    except ValueError as e:
        st.session_state["_stuck_ride_error"] = str(e)
        return
    _save(yml, target, want.leave_alone, "Saved.")


def _rides(rep: Report, settings: Settings, yml: Path, cfg, bars) -> None:
    """Where the vocal drifts, with the two things that change the answer: where it sits best, and what's on purpose."""
    want = settings.rides
    update_rides(rep, want, cfg, bars)
    r = rep.rides
    theme.stage_header("Vocal rides", r.compared)
    key = f"stuck_target_{yml}"
    st.session_state[key] = "{}-{}".format(*want.target_bars) if want.target_bars else ""      # what's saved, always
    st.columns([2, 3])[0].text_input("Where does the vocal sit best? (bars, optional)", key=key, placeholder="e.g. 13-28", on_change=_save_target,
                    args=(yml, key, want), help="Bars where the vocal already feels right. Leave it blank to use the song's own usual distance.")
    if error := st.session_state.pop("_stuck_ride_error", None):
        st.warning(error)
    for note in r.notes:
        st.caption(note)
    if r.message:
        theme.callout(f"<b>{html.escape(r.message)}</b>")
    for ride in r.rides:
        _ride_card(ride, yml, want)
    if r.more:
        st.caption(f"{r.more} smaller one{'s' if r.more > 1 else ''} not shown.")
    if r.quiet:
        st.caption(f"Left alone: {bar_list(r.quiet)} (a quieter vocal part).")
    for span in want.leave_alone:
        c1, c2 = st.columns([4, 1], vertical_alignment="center")
        c1.caption(f"Left alone: {bar_list([span])} (on purpose).")
        c2.button("Undo", key=f"btn_ride_undo_{span[0]}_{span[1]}", on_click=_save,
                  args=(yml, want.target_bars, [s for s in want.leave_alone if s != span], "Those bars count again."))
    if any(not x.wait for x in r.rides):
        st.markdown(f"**How:** {HOW}\n\n**Listen for:** {LISTEN}")
    if r.rides or r.message == STEADY:
        st.caption(NO_REVERB)
    if r.target:
        with st.container(key="help_stk_rides"):
            with st.expander("Show the numbers"):
                st.markdown(f"- Vocal: {', '.join(r.drift.vocals)}. Usual distance from the music: {r.target.gap:+.1f} LU, {r.target.mid:+.1f} LU in the mids\n"
                            + "\n".join(f"- {bar_list([(x.first, x.last)])}: {x.off:+.1f} dB from usual, {x.mid_off:+.1f} dB in the mids, "
                                        f"spread {x.spread:.1f} dB" for x in r.rides))


def _ride_card(r: Ride, yml: Path, want) -> None:
    esc, move = html.escape, "Wait" if r.wait else f"{'Up' if r.move > 0 else 'Down'} {abs(r.move):g} dB"
    where = bar_list([(r.first, r.last)])
    notes = "".join(f'<p class="caveat">{esc(n)}</p>' for n in ([] if r.wait else r.notes))
    conf = "" if r.wait else f'<p class="conf">{esc(r.confidence.capitalize())} confidence</p>'
    st.markdown(f'<div class="rec"><div class="top"><span class="chip {"note" if r.wait else "raise" if r.move > 0 else "thin"}">{move}</span>'
                f"<h4>{where[0].upper() + where[1:]}</h4></div>{conf}<p>{esc(r.wait or r.why)}</p>{notes}</div>", unsafe_allow_html=True)
    st.button("This is on purpose", key=f"ignore_ride_{r.whole[0]}_{r.whole[1]}", on_click=_save,
              args=(yml, want.target_bars, [*want.leave_alone, r.whole], f"{where[0].upper() + where[1:]} left alone."))

# mixlens

Measures your mix against reference tracks you choose, one reference set per
style, and flags where you drift outside that range. Runs hard safety checks
for clipping and over-peaking, stores every mix version, and, once you label
old mixes as "held up" or "regret", finds the features that predict your
regret.

See [`SPEC.md`](SPEC.md) for the full feature and comparison-logic
reference; this README covers day-to-day use.

Target aesthetic: electronic-inspired, blended and reverb-heavy vocals over
drier instrumentals, hyperpop-style top-end sheen. The reference sets you
build define the actual targets — the features only describe the dimensions
this sound varies along.

## Setup

Python 3.9-3.12 (3.9 matches the other tools in this repo, which need it for
PyTorch/numba wheels on this Mac):

```bash
cd mixlens
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
```

`ffmpeg` on PATH is only needed for the optional codec-overs check
(`peaks.codec_check_enabled: true` in `config.yaml`).

## Inputs

For each song version, export four WAVs from Logic (48kHz/24-bit, same
length, all starting at bar 1) named `{song}__{version}__{stem}.wav`:

| Stem | Contents |
|---|---|
| `mix` | Full bounce, master chain on |
| `vox_dry` | Vocal bus, inline processing, sends muted, master bypassed |
| `vox_wet` | Vocal reverb/delay aux returns only, master bypassed |
| `inst` | Everything except vocals and vocal auxes, master bypassed |

with a sidecar `song.yaml` next to them (`mixes/{song}/`):

```yaml
song: neon_altar
style: dream        # dream | hyperpop | electroclash
bpm: 140
sections:
  intro: [0, 14]
  verse1: [14, 48]
  hook1: [48, 70]
```

Reference tracks (12-20 per style, full songs, untouched) go under
`references/{style}/` and get registered in `references/references.yaml` —
see `mixlens ref add`.

## Instrumental songs

Tick **"This song is an instrumental"** when uploading (or set `instrumental: true` in `song.yaml`). Then:

- Only `mix` is required. Nothing is split with Demucs, and the vocal measurements (vocal level, consonant
  clarity, reverb space, ducking, wet/dry) are skipped, leaving the whole-mix ones: loudness, dynamics, tonal
  balance, stereo width, top end, punch, pumping.
- Every reference is also measured on its Demucs **accompaniment** (vocals removed), filed under the style key
  `<style>::instrumental`. A song's page uses that set by default, so an instrumental is judged against references
  without a vocal sitting in their midrange. It is approximate (Demucs leaves a little vocal bleed); pick
  "References' full mix" instead if your references are themselves instrumentals.
- CLI: `mixlens report <song> <version>` does the same; add `--refs-full-mix` for the full-mix basis.
- Re-run **Build envelopes** once after upgrading so existing references get their accompaniment measurements.

## Usage

Everything below has a UI equivalent (`mixlens ui`) — see the next section.
The CLI is there for scripting or when you'd rather not open a browser tab:

```bash
mixlens ref add references/dream/*.flac --style dream
mixlens ref build-envelopes
mixlens ref audit                             # leave-one-out outliers

mixlens check mixes/neon_altar --version v3   # peak safety only, fast
mixlens analyze mixes/neon_altar --version v3 # checks + all features
mixlens report neon_altar v3                  # safety table, flag table, hints
mixlens diff neon_altar v2 v3

mixlens brief neon_altar v3 -o notes.md       # full mix notes, in working order
mixlens brief neon_altar v3 -r "song title"   # aim the suggestions at one reference

mixlens label neon_altar v1 regret --tag buried --note "hook vocal vanished"
mixlens regret                                # needs >=5 labeled held_up + regret

mixlens ui
```

All commands run from the `mixlens/` project root (they read `config.yaml`
and write `mixlens.db` there).

## What you have to do

Only two things: drop in your mix and name the song. Everything else is optional or automatic:

- **Stems:** the full mix is enough, vocals or not. vox_dry / vox_wet / inst add exact reverb and wet/dry readings.
- **BPM:** detected from the mix when left blank (marked "detected"). Songs with no vocal are spotted automatically.
- **References:** tick them per song on References, or press "Tick the N closest" to start from the ones that sound
  most like your mix. References a song uses are measured automatically.
- **Keeping up to date:** when the app opens, older mixes and references are brought up to the latest analysis in the
  background. Your own mixes run in their own lane, so they never wait behind reference measuring.

## UI

```bash
mixlens ui
```

opens a Streamlit app with these pages (Regret appears once you've labeled a version on a song's page):

| Page | Does |
|---|---|
| Songs | Home: every song as a card with its first fix, how many fixes and ideas are open, peak status and what changed since the last version. Add a song here, or open one |
| Songs → a song | One song's page: pick a version, add a new one, re-analyze or delete. Overview leads with the mix plan, which gathers every tab's findings in working order (safety, arrangement, balance, vocal chain, tone, space and depth, dynamics). Tabs: Arrangement, Vocal chain, Instruments, Space & depth, Tone, History (trends across versions and a two-version diff), All numbers |
| Stuck? | For when something sounds crowded and you can't tell why. Point it at a folder of instrument-group bounces and it says whether it's one part, a buildup or two parts clashing, with the smallest fix. Same analysis as `mixlens stuck FOLDER` |
| Consistency | Your finished songs side by side: what should match across a project (loudness, tone, width, vocal treatment, balance) and what should differ (tempo, energy shape, instrumentation, groove, harmony) |
| References | One tagged song bank. Each song ticks its own references; tags are only for searching. Measure, edit, delete, odd-one-out check per song |
| Regret | Label a version held_up/neutral/regret, and once you have 5+ of each, the effect-size ranking |

The Songs and References pages call the same `pipeline`/`io` functions the
CLI does — nothing needs to be re-run afterward to pick up what you did in
the UI, and vice versa; both read and write the same `mixlens.db`.

## Arrangement suggestions

MixLens cuts your mix and every reference into big sections and quieter sections, then measures what plays in
each: kick, snare and percussion, hi-hats (hits per beat), bass, guitar, keys, harmonic fullness and register,
and how much the song steps up into its big sections. That produces suggestions like "your biggest sections could
use another hi-hat layer", with the bars, the numbers and how many references back it up.

- A suggestion appears only when your references actually do the thing, so its quality depends on your set. With
  fewer than 3 references, everything is marked low confidence.
- The instrument split is from an AI separator and can mistake one sound for another. Guitar and piano use the
  6-stem model (`layers.six_stem` in `config.yaml`), which downloads on first use and about doubles analysis time.
- Re-measure references and re-analyze mixes once after upgrading, or the Arrangement tab has nothing to compare.

## Vocal chain

A song's **Vocal chain** tab lays your lead vocal against your vocal references stage by stage, in chain order: tuning
(how hard and how fast it snaps to notes), EQ (with concrete cut/boost moves), compression, de-essing, saturation,
reverb and delay (including delay repeats and their note value), width, and vocoder/harmony stacks. Both your vocal and
the references' are separated out of the full mix by the same model, so they compare like for like.

- Each song's vocal references default to its mix references; pick different ones in the tab.
- **My style** pins stages that are your sound (hard tuning and vocoder by default): shown, never flagged.
- Measured automatically in the background (a few seconds per song, since separations are cached).
- Stages that differ also land in the mix plan's Vocal chain stage, standing in for the older whole-vocal
  measurements of the same things so nothing is said twice.

## Consistency

Pick your songs (the latest version of each by default) and the page compares them with each other, not with
references:

- **Should match:** each song is compared with the median of the others. A song *stands out* when it's far from
  the rest while the rest agree; when every song is far from every other, the set is *spread out* instead.
- **Should differ:** pairs of songs are scored 0-100% alike on each aspect. 50% is about as alike as two random
  songs from your reference bank; two of your songs well above that are flagged as too alike.
- How big a difference has to be comes from your reference bank: each measurement is scaled by how much it varies
  across your references. Mixes that look unmastered (quiet, lots of headroom) are left out of loudness and squash.

## Calibration

Four thresholds in `config.yaml` are educated guesses: the CSI margin, the
active-frame loudness threshold, the phrase-end drop, and the strong-onset
percentile. Before trusting flags, run M2/M3 features on 3 songs you know
well, tune `config.yaml` until the flagged sections match what you hear, then
freeze it — each analysis records the config's hash.

## Build order (from the design spec)

| Milestone | Scope |
|---|---|
| M1 | Loader, loudness, peak safety checks, tonal, dynamics, envelopes, text report |
| M2 | Demucs caching, segments, vocal features, CSI, masking |
| M3 | Space, sheen, and micro-dynamics features, leave-one-out audit |
| M4 | Database, versions, `diff`, `check` |
| M5 | Wet/dry internal features, translation |
| M6 | Streamlit UI |
| M7 | Labels and regret analysis |

This build includes all seven milestones' code; M6/M7 need real analyzed
data (references built, several versions analyzed, 10+ labels) to be useful
end to end.

## Tests

```bash
.venv/bin/pytest tests/ -v
```

Synthetic-signal tests for loudness (vs `pyloudnorm`), peak checks (clipped
sine, inter-sample overs), CSI (clicks over noise at known SNRs), space
(exponential tail decay recovery), sheen (shaped-noise band ratios), and
micro-dynamics (compression, transients, sidechain-style pumping).

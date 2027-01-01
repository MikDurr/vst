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

## MixLens Bouncer

A small Mac app that bounces everything MixLens needs from the song open in Logic, one file after the other, so you can
walk away. Build and install it with `bouncer/build.sh` (needs Xcode); it lands in `~/Applications`. It works by pressing
Logic's own buttons, so macOS asks for Accessibility permission once, and the mouse and keyboard have to be left alone
while it runs.

1. Close your stacks in Logic, open the app and pick a mode: **Mix analysis**, **Stuck?**, or **Both** to do one after the
   other in one go. Both puts the Stuck files in a folder of their own, next to the first.
2. Press **Read my Mixer**, then fill in what that mode asks for (below).
3. Check the folder and press Start. It suggests a new one next to your Logic project, like `My song bounces` or `My song stuck`
   (with a number if that one already has files in it), and makes it when you start. **Choose…** picks another.
4. Stay for the first half minute: the first time for each song it asks whether the length is right, and every run it asks
   you to pick that folder once in Logic's save window. Then you can walk away.

It says how long the run should take before you start, and what's left while it runs. That comes from how long a file took
last time, so the first estimate for a song is a guess (about 2 minutes a file).

**Mix analysis** makes four files. Tick the vocal, then whatever adds its reverb and delay: a bus, a plugin, or both. To
pick a plugin on a track inside a stack, open that stack in Logic and read again. Ticking a plugin on a bus
marks the whole bus. The app can't see where tracks inside a closed stack send to, so then it lists every bus.

| File | How it's bounced |
|---|---|
| `mix` | Everything as it is, solos off |
| `inst` | Vocal muted, plugins on Stereo Out bypassed |
| `vox_dry` | Vocal soloed, its reverb and delay muted or bypassed, Stereo Out bypassed |
| `vox_wet` | Only the reverb and delay buses soloed, Stereo Out bypassed. If one is shared, the instruments are muted too |

If a reverb or delay is a plugin on the vocal itself, it can't be soloed, so the last file is `vox_full` instead: the vocal
with everything on. MixLens subtracts `vox_dry` from it, which only works if the vocal sounds the same in every bounce. A
chorus, doubler or vocoder that moves at random makes the reverb look much too loud, so put the reverb on a bus then.

**Stuck?** makes one file for every stack and loose track, for the Stuck? page, all with Stereo Out bypassed. Check the
file names (two parts with the same name share a file; noise and one-off sounds go in `background`) and tick the reverb and delay buses.

| File | How it's bounced |
|---|---|
| `full` | Everything, with the reverb and delay buses on. Skipped if you ticked none |
| `dry` | Everything, with those buses muted |
| one per part | That part soloed, those buses muted. Parts you've muted in Logic are skipped |

The app doesn't change where tracks are sent. If you set the vocal to No Output to bounce its reverb by hand, set it back to
Stereo Out first, or the dry vocal is missing from the files; the app warns you when it sees this.

Mutes, solos and bypasses are put back at the end, after an error and after Stop; if the app is cut off, it offers to do
it next time. It never replaces a file, and it checks the finished files for silence and for two with the same audio.
A solo on a track inside a closed stack isn't seen, so clear those first. Built against Logic 13.0: after a Logic update,
`open -n ~/Applications/"MixLens Bouncer.app" --args --look FILE` writes down what it can still read.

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
| Stuck? | For when something sounds crowded and you can't tell why. Point it at a folder of instrument-group bounces and it says whether it's one part, a buildup or two parts clashing, with the smallest fix. White noise and one-off sounds go in `background.wav`, which is never judged. Same analysis as `mixlens stuck FOLDER`, which also lists vocal rides (below) |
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

A song's **Vocal chain** tab starts from the vocal you're after and works out the few moves that get you there.

- **The vocal you're after**: five dials for vocoder, place in the mix, reverb, tuning and width. They start at heavy,
  understated, drenched and hard-tuned, with width following your references. Set them once; any song can differ.
  "Heavy" means more than two thirds of your own measured references.
- **Do these first**: up to three moves, in chain order, each with what to do and what to listen for. They keep the
  sound you picked and fix what it usually costs: words lost in the vocoder, quiet turning into buried, and reverb that
  is boomy, has no pre-delay, or sits on top of the words.
- **Every stage**: tuning, EQ, compression, de-essing, saturation, reverb and delay, width, vocoder, level and clear
  words. Stages without a dial are compared with your vocal references, which you can pick separately from the song's
  mix references. Any of those can be left alone for good.
- References' vocals are separated from their mixes. Yours is read that way and from your own dry and wet files, and
  nothing is flagged unless both agree. Separation strips reverb, so reverb is read only from your own files.
- The vocoder reading is rough: it measures how still the pitch holds, and singers differ. It can't read plugin
  settings, pick a preset or judge a performance.
- Measured automatically in the background. The moves also land in the mix plan's Vocal chain stage.

## Vocal rides

The **Stuck?** page and `mixlens stuck FOLDER` also list where the vocal is harder or easier to hear than usual in this song, and how
many dB to move it. "Heard" is the Speech Intelligibility Index: how far the vocal stands above the music in each range, with the ranges
that carry words counting most. Every spot is matched to the song's own usual, so a tucked-in vocal stays tucked in, with two limits:

- If the song's usual is under 35% (the tucked-in references sit at 31-39%, the rest around 53%), the whole vocal goes up first.
- A ride down never takes the vocal below its own usual level, so quieter music is never a reason to turn it down.

- The vocal is every bounce with `vocal`, `vocals`, `vox`, `voice`, `vocoder`, `bgv` or `bgvs` in its name. The music is everything else.
- **Only want rides?** Three files are enough: `vocals.wav`, `music.wav` (everything else) and `dry.wav`. Not `inst.wav`,
  which stuck mode ignores. The clash checks are skipped, as they need the music in separate groups.
- Keep the master chain off. A limiter changes the levels being measured.
- A ride up names the part that covers the vocal and the range, and how much to cut there if 4 dB up isn't enough. Down is 3 dB at most.
- Quieter vocal parts are left alone, unless less than 22% gets through.
- On the page, type the bars where the vocal sits best, or click **This is on purpose** on a ride. Both are saved in
  the song's `song.yaml`, where you can also set them by hand:

```yaml
vocal_rides:
  target_bars: [13, 28]        # where the vocal sits best; without it, how well you usually hear it
  leave_alone: [[89, 108]]     # drifts on purpose
  vocal_groups: [vocals, chops]
```

The thresholds are in `config.yaml` under `stuck.rides`.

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

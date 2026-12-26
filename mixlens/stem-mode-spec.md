# MixLens: "Stuck" mode (stem group analysis)

## 1. What it does

It answers one question when I'm stuck on a mix: is this problem one specific part, or everything piling up, and what is the smallest fix?

I bounce a few instrument groups from Logic. MixLens uses those real files instead of the AI separator, finds where they fight, and shows at most three findings, each with one fix.

Why it is needed: on "Fantasy" the separator labelled an unusual kick as hi-hats, so the hat notes couldn't be trusted. With real groups, the file name says what the sound is.

Not in scope: scoring the mix, changing audio in Logic, analysing every single track, or comparing my groups with separated reference stems (they aren't comparable). Reference comparison stays as it is, on the full mix.

## 2. Input

WAVs, same start point, same length, same sample rate, Ozone / master chain bypassed.

| File | Contents |
|---|---|
| kick | Kick only |
| drums | All other drums and percussion |
| bass | Bass |
| synths | Synths, pads, keys |
| guitars | Guitars |
| vocals | Lead and backing vocals |
| dry | Everything playing, reverb and delay aux returns muted |
| full | Everything playing, aux returns on |

- Bounce the group files with the aux returns muted too. Reverb inserted directly on a track stays part of its group.
- Reuse the repo's existing file naming if there is one. Otherwise: `{song}__{version}__{group}.wav`.
- Groups are optional. A song with no guitars just has no guitars file.
- Allow extra group names. Don't hard-code the list; read it from the files.
- The reverb is worked out, not bounced: verb = full - dry. If a verb file is supplied, use that instead.

### Safety checks before any analysis

- Same sample rate, length and start. Stop with a clear message if not.
- Sum check: dry - sum(groups) should be close to silent. Default: warn above -30 dB relative to dry, and stop above -15 dB. The message should list likely causes: a missing group, the master chain left on, a bus compressor reacting differently, or sidechain ducking that didn't trigger while the group was soloed.
- If full - dry is almost silent, say that no reverb was found rather than reporting on it.

## 3. Song settings (song.yaml)

Extend the existing sidecar if there is one.

```yaml
song: fantasy
bpm: 108
beats_per_bar: 4
first_bar: 1              # bar number where the bounces start
sections:                 # bar ranges, inclusive
  verse1: [5, 12]
  chorus1: [13, 28]
  verse2: [29, 44]
  transition: [45, 60]
  chorus2: [61, 76]
  outro: [77, 108]
protect:                  # parts that keep their tone; cut the others instead
  - {group: synths, bars: [1, 44]}
  - {group: guitars, bars: [61, 108]}
on_purpose:               # never reported as a problem
  - vocal_quiet           # the vocal is just another instrument
  - reverb_growth         # electronic at the start, shoegaze by the end
```

If the bounces start mid-song (for example, only bars 61-68), first_bar keeps the reported bar numbers right.

## 4. Analysis

Use the repo's existing band and loudness helpers if they fit. Otherwise use 1/3-octave bands from 31.5 Hz to 16 kHz, from an STFT with a 4096 window and 1024 hop at 48 kHz. Work in power, per group, per band, per frame, then average by bar.

All thresholds below are starting guesses. Keep them in config, not in the code.

### 4.1 One culprit or buildup?

For each zone and bar range, measure two things:

- share[g] = the group's power / the total power of all groups plus verb
- n_eff = 1 / sum(share ** 2), roughly how many parts really contribute

| Result | Rule |
|---|---|
| One culprit | the largest share is at least 0.6 |
| Buildup | n_eff is at least 3 and no share is above 0.45 |
| Pair clash | the top two shares together are at least 0.75, and neither is above 0.6 |
| Mixed | anything else; report with low confidence |

Zones: sub 30-60, bass 60-150, mud 150-500, mids 500-2k, presence 2k-6k, air 6k-16k (Hz).

Only call a zone a problem if it is also too strong: above the existing reference tone range for full, or at least 2 dB above that zone's own median across the song, relative to total loudness. A crowded zone that isn't too strong is just an arrangement.

### 4.2 Digital mute test

For each zone, remove one group at a time from the summed audio and measure how many dB the zone drops. This is the same test I would do by ear in Logic, so show it as a small table. It must use the summed audio, not only the shares, so phase between parts counts.

### 4.3 Pair clashes

For groups a and b, per band and frame:

- overlap = 2 * min(Pa, Pb) / (Pa + Pb): 1 when equally loud, about 0.18 when 10 dB apart
- prominence: 0 to 1, from how close the band is to the loudest band in that frame (0 at 30 dB below, 1 at the top)
- clash = mean(overlap * prominence) over frames where both parts are active

Merge neighbouring bands and bars into one finding, such as "synths and guitars, 250-630 Hz, bars 61-76".

For kick against bass, only use the 100 ms after each kick onset.

### 4.4 Choosing the fix

- Never suggest cutting a protected group while it is protected. Cut the other one.
- If neither is protected, cut the part with less of its own energy in that range, so it loses less of its character.
- One culprit: one cut, 2-4 dB, on that group.
- Buildup: 2 dB cuts on the two biggest unprotected contributors. If verb is one of them, suggest a high-pass on the reverb return first.
- Kick against bass: suggest 2-3 dB of ducking on the bass, keyed from the kick.
- Never suggest a boost, a cut over 4 dB, or raising the vocal when vocal_quiet is set.
- Test each fix before showing it. Apply the cut to that group offline, sum everything again and measure the zone. Drop the fix if the zone improves by less than 1 dB.

## 5. Output

At most three findings, ranked by amount over range * share of the song affected * confidence. "Nothing stands out, trust your ears" is a valid result, and should be shown when nothing passes the thresholds.

```
1. Buildup in the mud range, bars 61-76 (medium confidence)
   No single culprit. Guitars 34%, reverb 31%, synths 22%.
   Try: high-pass the reverb return at 250 Hz, then cut the synths 2 dB around 315 Hz.
   Expected: 2.6 dB less in 150-500 Hz.
   Listen for: the guitars should still sound warm. If they don't, undo it.
```

Every finding needs: bars, frequency range, groups, verdict, one fix, expected change, confidence, and what to listen for. Use plain language, and name moves that work in Logic or Neutron 4. Put raw numbers behind a "details" toggle.

### Before/after preview

For each finding, write before.wav and after.wav for the affected bars, matched in loudness, so I can judge by ear and not by the number.

## 6. Structure

Match the repo's layout. If there is no obvious place, use:

```
src/mixlens/stems/
├── loader.py      # find group files, safety checks, work out verb
├── zones.py       # shares, n_eff, digital mute test
├── clashes.py     # pair clashes, merging bands and bars
├── fixes.py       # rules, offline EQ test, previews
└── report.py      # ranking, top three, text and markdown output
ui/                # a "Stuck?" page in the existing UI
tests/stems/
```

Code style: PEP 8, type hints, one or two comment lines per function, condensed code, no module over 500 lines. Reuse before adding, and ask before adding a new dependency.

## 7. Milestones

- **M1: command line.** Loader, safety checks, zones, digital mute test, pair clashes, top three findings as text. `mixlens stuck path/to/folder [--bars 61-76]` (adapt to the existing CLI)
- **M2: fixes you can hear.** Offline EQ test, loudness-matched previews, protect and on_purpose rules.
- **M3: UI.** A "Stuck?" page: pick a folder, see three cards with before/after players, a details toggle, and a "this is on purpose" button that saves to song.yaml.
- **Later, not now:** note clashes (semitone rubs between synths and guitars), and comparing versions.

## 8. Tests

Use short synthetic audio, not real songs:

- One loud noise band at 300 Hz in guitars, quiet elsewhere: verdict is one culprit, guitars.
- Equal 300 Hz noise in four groups: verdict is buildup.
- Two groups sharing 400 Hz, others elsewhere: verdict is a pair clash, with the right band and bars.
- A clicky kick with lots of energy at 8 kHz: always reported as kick, never as hats.
- A missing group: the sum check stops with a helpful message.
- full - dry returns the added reverb to within rounding error.
- A protected group is never the one being cut.
- A clean, well-separated mix: no findings.

## 9. Real check

Run it on the muddy section of Fantasy. Separately, do the mute test by ear in Logic and write down which group clears the mud before looking at the result. If they disagree, look at the thresholds first. If they still disagree, trust the ears.

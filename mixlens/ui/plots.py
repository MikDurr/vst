"""Plotly figures shared across UI pages."""
from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go

import theme
from mixlens.compare.glossary import UNITS, feature_name


def ltas_vs_envelope_figure(version_ltas: pd.DataFrame, envelope_df: pd.DataFrame) -> go.Figure:
    """LTAS band values (x = band center Hz) vs style p10-p90 shaded band."""
    env = envelope_df[envelope_df["feature"] == "ltas"].copy()
    env["hz"] = env["band"].str.replace("Hz", "", regex=False).astype(float)
    env = env.sort_values("hz")

    mix = version_ltas[version_ltas["feature"] == "ltas"].copy()
    mix["hz"] = mix["band"].str.replace("Hz", "", regex=False).astype(float)
    mix = mix.sort_values("hz")

    fig = go.Figure()
    fig.add_trace(go.Scatter(x=env["hz"], y=env["p90"], mode="lines", line=dict(width=0), showlegend=False))
    fig.add_trace(
        go.Scatter(
            x=env["hz"], y=env["p10"], mode="lines", fill="tonexty", line=dict(width=0),
            fillcolor="rgba(28,243,243,0.20)", name="style p10-p90",
        )
    )
    fig.add_trace(go.Scatter(x=env["hz"], y=env["med"], mode="lines", name="style median", line=dict(dash="dot", color="#FFFFFF", width=2)))
    fig.add_trace(go.Scatter(x=mix["hz"], y=mix["value"], mode="lines+markers", name="your mix", line=dict(color=theme.LIME, width=4), marker=dict(size=8, color=theme.LIME, line=dict(color=theme.BG, width=2))))
    fig.update_layout(xaxis_type="log", xaxis_title="Hz", yaxis_title="dB (250Hz-4kHz = 0)", title="Tonal balance vs references")
    return theme.style_figure(fig)


def csi_timeline_figure(times: list[float], scores: list[float], sections: dict[str, tuple[float, float]] | None = None) -> go.Figure:
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=times, y=scores, mode="lines+markers", name="CSI per onset", line=dict(color=theme.LIME, width=3), marker=dict(color=theme.CYAN, size=9)))
    if sections:
        for name, (start, end) in sections.items():
            fig.add_vrect(x0=start, x1=end, annotation_text=name, fillcolor="white", opacity=0.07, line_width=0)
    fig.update_layout(title="Consonant Survival Index timeline", xaxis_title="time (s)", yaxis_title="CSI (fraction of bands surviving)")
    return theme.style_figure(fig)


def space_sheen_scatter(rows: pd.DataFrame) -> go.Figure:
    """rows: columns entity ('yours'/'ref'), space_contrast, air_ratio, label."""
    fig = go.Figure()
    for entity, group in rows.groupby("entity"):
        fig.add_trace(
            go.Scatter(
                x=group["space_contrast"], y=group["air_ratio"], mode="markers",
                name=entity, text=group.get("label", None),
                marker=dict(size=22 if entity == "yours" else 11, symbol="star" if entity == "yours" else "circle",
                            color=theme.LIME if entity == "yours" else "rgba(155,61,255,0.85)",
                            line=dict(color="#fff" if entity == "yours" else theme.LAVENDER, width=2 if entity == "yours" else 1)),
            )
        )
    fig.update_layout(title="Space vs sheen", xaxis_title="Vocal wetness vs instrumental (dB/s)", yaxis_title="High-end shine (dB)")
    fig.for_each_trace(lambda t: t.update(name={"yours": "this mix", "ref": "your references"}.get(t.name, t.name)))
    return theme.style_figure(fig)


def history_line_figure(df: pd.DataFrame, feature: str) -> go.Figure:
    """df: columns version (ordered), value."""
    sub = df[df["feature"] == feature]
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=sub["version"], y=sub["value"], mode="lines+markers", name=feature, line=dict(color=theme.LIME, width=4), marker=dict(size=11, color=theme.CYAN, line=dict(color=theme.BG, width=2))))
    unit = UNITS.get(feature, "")
    fig.update_layout(title=feature_name(feature), xaxis_title="version", yaxis_title=f"{feature_name(feature)}" + (f" ({unit})" if unit else ""))
    return theme.style_figure(fig)


def effect_size_bar_figure(regret_df: pd.DataFrame, top_n: int = 20) -> go.Figure:
    sub = regret_df.head(top_n).iloc[::-1]
    colors = [theme.PINK if d > 0 else theme.CYAN for d in sub["delta"]]
    labels = [feature_name(f) + (f" [{b}]" if b else "") for f, b in zip(sub["feature"], sub["band"])]
    fig = go.Figure(go.Bar(x=sub["delta"], y=labels, orientation="h", marker_color=colors))
    fig.update_layout(title="Regret signature: Cliff's delta (regret vs held_up)", xaxis_title="delta")
    return theme.style_figure(fig)


def range_figure(rows, title: str, formatter, height: int | None = None) -> go.Figure:
    """One line per row: the shaded band is where your references sit (their middle 80%),
    the lime marker is you. Without references only the markers show."""
    fig = go.Figure()
    labels = [r.label for r in rows][::-1]
    for i, r in enumerate(rows[::-1]):
        if r.lo is not None and r.hi is not None:
            fig.add_shape(type="rect", x0=r.lo, x1=r.hi, y0=i - 0.32, y1=i + 0.32, line_width=0,
                          fillcolor="rgba(28,243,243,0.28)", layer="below")
    fig.add_trace(go.Scatter(
        x=[r.value for r in rows[::-1]], y=labels, mode="markers", name="you",
        marker=dict(size=16, color=theme.LIME, line=dict(color=theme.BG, width=3)),
        customdata=[formatter(r) for r in rows[::-1]],
        hovertemplate="%{y}<br>you: %{customdata}<extra></extra>",
    ))
    if any(r.med is not None for r in rows):
        fig.add_trace(go.Scatter(
            x=[r.med for r in rows[::-1]], y=labels, mode="markers", name="references (typical)",
            marker=dict(size=9, color="#FFFFFF", symbol="line-ns-open", line=dict(width=3, color="#FFFFFF")),
        ))
    fig.update_layout(title=title, yaxis=dict(automargin=True), showlegend=any(r.med is not None for r in rows))
    return theme.style_figure(fig, height=height or max(220, 70 + 52 * len(rows)))


def share_figure(share: dict) -> go.Figure:
    """Who owns each frequency range: a stacked bar for you, and one for your references' typical."""
    from mixlens.compare.balance import ORDER, STEM_LABEL

    ranges = ["sub", "bass", "low-mid", "mid", "high"]
    ranges = [r for r in ranges if r in share][::-1]
    colours = {"drums": theme.CORAL, "bass": theme.VIOLET, "other": theme.CYAN, "vocals": theme.LIME}
    fig = go.Figure()
    cats = []
    for r in ranges:
        cats += [f"{r} · references", f"{r} · you"] if any(v[1] is not None for v in share[r].values()) else [f"{r} · you"]
    for stem in ORDER:
        xs, ys = [], []
        for r in ranges:
            if stem not in share[r]:
                continue
            you, ref = share[r][stem]
            if ref is not None:
                ys.append(f"{r} · references"); xs.append(ref)
            ys.append(f"{r} · you"); xs.append(you)
        if xs:
            fig.add_trace(go.Bar(x=xs, y=ys, orientation="h", name=STEM_LABEL[stem], marker_color=colours[stem],
                                 hovertemplate="%{y}<br>" + STEM_LABEL[stem] + ": %{x:.0f}%<extra></extra>"))
    fig.update_layout(barmode="stack", title="Who owns each frequency range", xaxis_title="share of the range's energy (%)",
                      yaxis=dict(categoryorder="array", categoryarray=cats))
    return theme.style_figure(fig, height=max(320, 60 * len(cats) + 120))


TIMELINE_LABELS = {"kick": "Kick", "perc": "Snare & perc", "hats": "Hi-hats", "bass": "Bass", "guitar": "Guitar",
                   "piano": "Keys", "other": "Synths & pads", "vocals": "Vocals"}


def arrangement_figure(timeline: dict, title: str, height: int = 330, x_max: float | None = None, bar_bpm: float | None = None) -> go.Figure:
    """What plays when: one row per element, brighter means louder, with the big sections marked.
    Pass the same `x_max` to line two songs up on one time scale."""
    levels = timeline.get("levels") or {}
    names = [k for k in TIMELINE_LABELS if k in levels][::-1]
    hop = timeline.get("hop_s", 2.0)
    n = max((len(levels[k]) for k in names), default=0)
    xs = [(i + 0.5) * hop for i in range(n)]   # each cell covers its two seconds
    fig = go.Figure(go.Heatmap(
        z=[levels[k] for k in names], x=xs, y=[TIMELINE_LABELS[k] for k in names], zmin=-45, zmax=-3,
        colorscale=[[0, theme.BG_DEEP], [0.35, theme.VIOLET], [0.7, theme.PINK], [1, theme.LIME]],
        colorbar=dict(title="dB", thickness=10), hovertemplate="%{y}, %{x:.0f}s: %{z:.0f} dB<extra></extra>",
    ))
    for s in timeline.get("sections", []):
        if s["tier"] == "lift":
            fig.add_vrect(x0=s["start"], x1=s["end"], line=dict(color="#FFFFFF", width=2), fillcolor="rgba(0,0,0,0)", layer="above")
    span = x_max or n * hop
    # References have only an estimated tempo, so a shared scale in bars needs yours.
    bpm = bar_bpm or timeline.get("bpm")
    xaxis = dict(range=[0, span], title="Seconds (outlined: the big sections)")
    if bpm:
        bar = 240.0 / bpm
        step = next((b for b in (4, 8, 16, 32) if span / (b * bar) <= 10), 64)
        ticks = [i * step * bar for i in range(int(span / (step * bar)) + 1)]
        xaxis = dict(range=[0, span], tickvals=ticks, ticktext=[str(i * step + 1) for i in range(len(ticks))], title="Bar (outlined: the big sections)")
    fig.update_layout(title=dict(text=title), xaxis=xaxis)
    return theme.style_figure(fig, height=height)


# ---------------------------------------------------------------- consistency
OFFSET_CLIP = 10.0


def song_colours(songs: list[str]) -> dict[str, str]:
    return {s: theme.CATEGORICAL[i % len(theme.CATEGORICAL)] for i, s in enumerate(songs)}


def consistency_offsets_figure(results, songs: list[str]) -> go.Figure:
    """One row per thing that should match. Each dot is a song, placed by how far it sits from
    the rest of your songs; the shaded strip is close enough to count as matching. Dots past
    the edge are pinned there, with the real difference in the hover."""
    colours = song_colours(songs)
    rows = [r for r in results if r.verdict != "not compared" and any(p.offset == p.offset and not p.left_out for p in r.points)][::-1]
    labels = [r.aspect.title for r in rows]
    fig = go.Figure()
    for i, r in enumerate(rows):
        floor = r.aspect.components[0][1]
        fig.add_shape(type="rect", x0=-floor, x1=floor, y0=i - 0.34, y1=i + 0.34, line_width=0,
                      fillcolor="rgba(43,214,123,0.22)", layer="below")
    for song in songs:
        xs, ys, text, sizes = [], [], [], []
        for r in rows:
            p = next((p for p in r.points if p.song == song and not p.left_out and p.offset == p.offset), None)
            if p is None:
                continue
            xs.append(max(-OFFSET_CLIP, min(OFFSET_CLIP, p.offset)))
            ys.append(r.aspect.title)
            text.append(f"{p.offset:+.1f} {r.aspect.unit} from the rest")
            sizes.append(18 if p.stands_out else 13)
        fig.add_trace(go.Scatter(
            x=xs, y=ys, mode="markers", name=song, customdata=text,
            marker=dict(size=sizes, color=colours[song], line=dict(color=theme.BG, width=2)),
            hovertemplate=f"<b>{song}</b><br>%{{y}}: %{{customdata}}<extra></extra>",
        ))
    fig.update_layout(title="How far each song sits from the rest", yaxis=dict(categoryorder="array", categoryarray=labels, automargin=True),
                      xaxis=dict(range=[-OFFSET_CLIP - 0.8, OFFSET_CLIP + 0.8], title="dB from the other songs (green = matching)"))
    return theme.style_figure(fig, height=max(260, 90 + 46 * len(rows)))


def similarity_heatmap(sim: pd.DataFrame, title: str) -> go.Figure:
    labels = list(sim.index)
    z = sim.values.copy()
    text = [[("" if i == j else f"{z[i][j]:.0f}%") for j in range(len(labels))] for i in range(len(labels))]
    for i in range(len(labels)):
        z[i][i] = None
    fig = go.Figure(go.Heatmap(
        z=z, x=labels, y=labels, text=text, texttemplate="%{text}", zmin=20, zmax=90,
        colorscale=[[0, theme.BG_DEEP], [0.55, theme.VIOLET], [1, theme.PINK]], showscale=False,
        hovertemplate="%{y} and %{x}: %{z:.0f}% alike<extra></extra>",
    ))
    fig.update_layout(title=title, yaxis=dict(autorange="reversed", automargin=True), xaxis=dict(automargin=True))
    return theme.style_figure(fig, height=max(280, 120 + 56 * len(labels)))


def tone_overlay_figure(curves: dict[str, pd.Series]) -> go.Figure:
    """Each song's tonal balance minus the average of all of them: lines hugging zero match."""
    colours = song_colours(list(curves))
    avg = pd.concat(curves.values(), axis=1).mean(axis=1)
    fig = go.Figure()
    fig.add_hrect(y0=-1.5, y1=1.5, line_width=0, fillcolor="rgba(43,214,123,0.14)", layer="below")
    for song, curve in curves.items():
        diff = (curve - avg).dropna()
        fig.add_trace(go.Scatter(x=diff.index, y=diff.values, mode="lines+markers", name=song,
                                 line=dict(color=colours[song], width=3), marker=dict(size=6),
                                 hovertemplate=f"<b>{song}</b><br>%{{x:.0f}} Hz: %{{y:+.1f}} dB vs the average<extra></extra>"))
    fig.update_layout(xaxis_type="log", xaxis_title="Hz", yaxis_title="dB vs the average of these songs",
                      title="Tonal balance, each song against the average")
    return theme.style_figure(fig, height=420)

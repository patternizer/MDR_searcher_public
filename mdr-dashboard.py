#!/usr/bin/env python3
# ==============================================================
# MDR Dashboard – v3.5
#
# - Colour-consistent dashboard for MDR-searcher-batch-extents.py
# - Small-multiple maps (one per keyword)
# - Small-multiple histograms (duration)
# - Violin + swarm plot (duration comparison)
# - Timeline scatter (start year vs duration)
#   * colour = keyword
#   * symbol = spatial_layer
#
# michael.taylor@cefas.gov.uk
# 01-Dec-2025
#
# $ python mdr-dashboard.py --json mdr_metadata_YYYYMMDD_HHMM.json
# $ python mdr-dashboard.py --json mdr_metadata_YYYYMMDD_HHMM.json --top 40
# ==============================================================

import json
import argparse
import math

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
from plotly.subplots import make_subplots


# ==============================================================
# LOADING & COLOUR MAP
# ==============================================================

def load_json(path: str) -> pd.DataFrame:
    df = pd.read_json(path)
    df["keyword"] = df["keyword"].astype(str)

    # deterministic colour map across all plots
    kws = sorted(df["keyword"].unique())
    palette = px.colors.qualitative.Dark24

    colour_map = {}
    for i, kw in enumerate(kws):
        colour_map[kw] = palette[i % len(palette)]

    return df, colour_map


# ==============================================================
# SMALL-MULTIPLE MAPS
# ==============================================================

def keyword_maps(df, colour_map):
    """Produce one map per keyword as a grid of subplots."""
    if any(c not in df.columns for c in ["lat_min", "lat_max", "lon_min", "lon_max"]):
        print("⚠ Spatial columns missing – maps skipped.")
        return

    kws = sorted(df["keyword"].unique())
    n = len(kws)
    cols = 3
    rows = math.ceil(n / cols)

    fig = make_subplots(
        rows=rows,
        cols=cols,
        specs=[[{"type": "geo"} for _ in range(cols)] for _ in range(rows)],
        subplot_titles=kws,
    )

    for idx, kw in enumerate(kws):
        r = idx // cols + 1
        c = idx % cols + 1

        sub = df[df["keyword"] == kw].dropna(
            subset=["lat_min", "lat_max", "lon_min", "lon_max"]
        )

        for _, rec in sub.iterrows():
            la1, la2 = rec["lat_min"], rec["lat_max"]
            lo1, lo2 = rec["lon_min"], rec["lon_max"]

            lats = [la1, la1, la2, la2, la1]
            lons = [lo1, lo2, lo2, lo1, lo1]

            fig.add_trace(
                go.Scattergeo(
                    lat=lats,
                    lon=lons,
                    mode="lines",
                    line=dict(color=colour_map[kw], width=1.5),
                    showlegend=False,
                ),
                row=r, col=c
            )

        fig.update_geos(
            showcountries=True,
            showcoastlines=True,
            projection_type="natural earth",
            lataxis_showgrid=True,
            lonaxis_showgrid=True,
            row=r, col=c,
        )

    fig.update_layout(title="Spatial footprint maps (one per keyword)")
    fig.show()


# ==============================================================
# SMALL-MULTIPLE HISTOGRAMS
# ==============================================================

def duration_hist_smallmultiples(df, colour_map):
    if "duration_years" not in df.columns:
        print("⚠ duration_years missing – histogram skipped.")
        return

    kws = sorted(df["keyword"].unique())
    n = len(kws)
    cols = 3
    rows = math.ceil(n / cols)

    fig = make_subplots(
        rows=rows,
        cols=cols,
        subplot_titles=kws,
    )

    for idx, kw in enumerate(kws):
        r = idx // cols + 1
        c = idx % cols + 1

        sub = df[df["keyword"] == kw].dropna(subset=["duration_years"])

        fig.add_trace(
            go.Histogram(
                x=sub["duration_years"],
                marker=dict(color=colour_map[kw]),
                opacity=0.6,
                nbinsx=30,
                showlegend=False,
            ),
            row=r, col=c,
        )

    fig.update_layout(
        title="Duration histograms (separate by keyword)",
        height=300 * rows,
    )
    fig.show()


# ==============================================================
# VIOLIN + SWARM (duration comparison by keyword)
# ==============================================================

def duration_violin(df, colour_map):
    if "duration_years" not in df.columns:
        print("⚠ duration_years missing – violin skipped.")
        return

    sub = df.dropna(subset=["duration_years"])
    if sub.empty:
        print("⚠ No duration data.")
        return

    fig = px.violin(
        sub,
        x="keyword",
        y="duration_years",
        points="all",
        box=True,
        color="keyword",
        color_discrete_map=colour_map,
        title="Duration comparison by keyword (violin + points)",
    )
    fig.update_yaxes(title="Duration (years)")
    fig.update_xaxes(title="Keyword")
    fig.show()


# ==============================================================
# TIMELINE SCATTER (start-year vs duration)
# ==============================================================

SYMBOL_MAP = {
    "In Situ": "circle",
    "Sensor": "square",
    "Satellite": "diamond",
    "Model": "triangle-up",
    None: "x",
}

def timeline_scatter(df, colour_map):
    needed = ["year_start_final", "duration_years"]
    if any(c not in df.columns for c in needed):
        print("⚠ year_start_final/duration_years missing – skipping timeline scatter")
        return

    sub = df.dropna(subset=needed)
    if sub.empty:
        print("⚠ No valid data – timeline skipped.")
        return

    # map spatial_layer → symbols
    sub["symbol"] = sub["spatial_layer"].map(SYMBOL_MAP).fillna("cross")

    fig = go.Figure()

    for kw, g in sub.groupby("keyword"):
        fig.add_trace(
            go.Scatter(
                x=g["year_start_final"],
                y=g["duration_years"],
                mode="markers",
                marker=dict(
                    color=colour_map[kw],
                    size=9,
                    symbol=g["symbol"],
                ),
                name=str(kw),
                text=g["title"],
                hovertemplate="<b>%{text}</b><br>Start: %{x}<br>Duration: %{y}<extra></extra>",
            )
        )

    fig.update_layout(
        title="Start year vs Duration (colour=keyword, symbol=spatial layer)",
        xaxis_title="Start year",
        yaxis_title="Duration (years)",
    )
    fig.show()


# ==============================================================
# MAIN SUMMARY TABLE
# ==============================================================

def summary(df):
    print("\n🔷 Count by search keyword")
    print(df["keyword"].value_counts().to_string())

    print("\n🔷 Count by data_layer")
    print(df["data_layer"].value_counts(dropna=False).to_string())

    print("\n🔷 Count by spatial_layer")
    print(df["spatial_layer"].value_counts(dropna=False).to_string())

    print("\n🔷 Count by region")
    print(df["region"].value_counts(dropna=False).to_string())

    # sorted by duration
    long = df.sort_values("duration_years", ascending=False)
    print("\n🔷 Top 20 longest datasets")
    print(long[[
        "keyword", "title", "duration_years",
        "year_start_final", "year_end_final",
        "region", "data_layer", "spatial_layer",
        "url"
    ]].head(20).to_string(index=False))


# ==============================================================
# CLI
# ==============================================================

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", required=True)
    args = ap.parse_args()

    df, colour_map = load_json(args.json)

    summary(df)
    keyword_maps(df, colour_map)
    duration_hist_smallmultiples(df, colour_map)
    duration_violin(df, colour_map)
    timeline_scatter(df, colour_map)


if __name__ == "__main__":
    main()


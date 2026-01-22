#!/usr/bin/env python3
# ============================================================
# MDR Dashboard – interactive Plotly Dash app
#
# Usage:
#   python mdr-dashboard.py --json mdr_metadata_YYYYMMDD_HHMM.json
#
# Features:
#   - Single-page Dash app
#   - Dropdown for keyword (All + individual)
#   - Dropdown for plot type:
#       * Map: spatial extents (rectangles + clickable centre points)
#       * Ridgeline-style violin (duration by keyword, horizontal)
#       * Timeline: start year vs duration (colour = keyword, symbol = spatial_layer)
#       * Extent-area vs duration
#       * Chord (Sankey-style): keyword → spatial_layer
#
#   - Consistent keyword colour map across ALL plots
#   - Spatial_layer uses different marker symbols in timeline
#   - Clicking a point shows title + clickable URL in an info panel
# ============================================================

import argparse
import json
import sys

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go

import dash
from dash import dcc, html
from dash.dependencies import Input, Output

# --------- globals set in main() ----------
DF = None
KEYWORDS = []
KEY_COLORS = {}
SPATIAL_SYMBOLS = {}


# ============================================================
# Utility: load JSON + normalise
# ============================================================

def load_metadata_json(path: str) -> pd.DataFrame:
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)

    df = pd.DataFrame(data)

    # Ensure expected columns exist
    for col in [
        "keyword", "id", "url", "title",
        "year_start_final", "year_end_final", "duration_years",
        "data_layer", "spatial_layer",
        "lat_min", "lat_max", "lon_min", "lon_max",
        "region", "has_geo"
    ]:
        if col not in df.columns:
            df[col] = None

    # Coerce numeric
    for col in [
        "year_start_final", "year_end_final", "duration_years",
        "lat_min", "lat_max", "lon_min", "lon_max", "has_geo"
    ]:
        df[col] = pd.to_numeric(df[col], errors="coerce")

    # Compute area in degrees^2 for extent plots
    df["extent_area_deg2"] = (
        (df["lat_max"] - df["lat_min"]).abs()
        * (df["lon_max"] - df["lon_min"]).abs()
    )

    # Clean keyword as string
    df["keyword"] = df["keyword"].astype(str)

    # Fill missing spatial_layer with explicit label
    df["spatial_layer"] = df["spatial_layer"].fillna("Unknown")

    return df


# ============================================================
# Colour + symbol maps
# ============================================================

def build_keyword_colormap(df: pd.DataFrame):
    """Assign each keyword a colour from a qualitative palette."""
    # reasonably long palette
    palette = (
        px.colors.qualitative.Set2
        + px.colors.qualitative.Set1
        + px.colors.qualitative.Pastel
        + px.colors.qualitative.Dark2
    )

    kws = sorted(df["keyword"].unique())
    colors = {}
    for i, k in enumerate(kws):
        colors[k] = palette[i % len(palette)]
    return kws, colors


def build_spatial_symbols(df: pd.DataFrame):
    """
    Assign marker symbols per spatial_layer for plots that need them.
    """
    # Some nice distinct symbols
    available = [
        "circle", "square", "diamond", "triangle-up",
        "triangle-down", "x", "cross", "star"
    ]
    layers = sorted(df["spatial_layer"].dropna().unique())
    sym = {}
    for i, s in enumerate(layers):
        sym[s] = available[i % len(available)]
    return sym


# ============================================================
# FIGURE BUILDERS
# ============================================================

def make_map(df_sub: pd.DataFrame) -> go.Figure:
    """
    Geo map with rectangular extents for each dataset.
    Uses keyword colour map; legend keyed by keyword.
    Adds clickable centre markers with title+URL in customdata.
    """
    global KEY_COLORS

    # Only rows with valid extents
    df_geo = df_sub.dropna(subset=["lat_min", "lat_max", "lon_min", "lon_max"])
    if df_geo.empty:
        fig = go.Figure()
        fig.update_layout(
            title="No spatial extents available for this selection",
        )
        return fig

    fig = go.Figure()

    for kw in sorted(df_geo["keyword"].unique()):
        block = df_geo[df_geo["keyword"] == kw]
        if block.empty:
            continue

        # Lines for rectangles
        lats_lines = []
        lons_lines = []

        # Markers at rectangle centres (for clicking)
        centre_lats = []
        centre_lons = []
        centre_customdata = []
        centre_hover = []

        for _, r in block.iterrows():
            la1, la2 = r["lat_min"], r["lat_max"]
            lo1, lo2 = r["lon_min"], r["lon_max"]

            if pd.isna(la1) or pd.isna(la2) or pd.isna(lo1) or pd.isna(lo2):
                continue

            # rectangle path + separator (None)
            lons_lines += [lo1, lo2, lo2, lo1, lo1, None]
            lats_lines += [la1, la1, la2, la2, la1, None]

            # centre point for clicking
            centre_lons.append((lo1 + lo2) / 2.0)
            centre_lats.append((la1 + la2) / 2.0)
            centre_customdata.append([
                r["keyword"],
                r["spatial_layer"],
                r["title"],
                r["url"],
            ])
            centre_hover.append(r["title"])

        if lats_lines:
            fig.add_trace(
                go.Scattergeo(
                    lon=lons_lines,
                    lat=lats_lines,
                    mode="lines",
                    line=dict(width=1.5, color=KEY_COLORS.get(kw, "grey")),
                    name=kw,
                    showlegend=True,
                    hoverinfo="skip",
                )
            )

        if centre_lats:
            fig.add_trace(
                go.Scattergeo(
                    lon=centre_lons,
                    lat=centre_lats,
                    mode="markers",
                    marker=dict(
                        size=6,
                        color=KEY_COLORS.get(kw, "grey"),
                        line=dict(width=0.5, color="black"),
                    ),
                    name=f"{kw} (centre)",
                    showlegend=False,
                    hovertext=centre_hover,
                    hovertemplate="Title: %{hovertext}<br>"
                                  "Keyword: %{customdata[0]}<br>"
                                  "Spatial layer: %{customdata[1]}<br>"
                                  "<extra></extra>",
                    customdata=centre_customdata,
                )
            )

    fig.update_geos(
        projection_type="natural earth",
        showcountries=True,
        showcoastlines=True,
        lataxis_showgrid=True,
        lonaxis_showgrid=True,
    )
    fig.update_layout(
        title="Dataset spatial extents",
        legend_title_text="Keyword",
        margin=dict(l=10, r=10, t=40, b=10),
    )
    return fig


def make_duration_ridge(df_sub: pd.DataFrame) -> go.Figure:
    """
    Ridgeline-style plot using horizontal violins:
    x = duration, y = keyword.
    """
    global KEY_COLORS

    df = df_sub.dropna(subset=["duration_years"])
    if df.empty:
        return go.Figure(layout=dict(title="No duration data"))

    # custom_data carries keyword, spatial_layer, title, url for clickData
    fig = px.violin(
        df,
        y="keyword",
        x="duration_years",
        color="keyword",
        orientation="h",
        points=False,
        box=False,
        category_orders={"keyword": sorted(df["keyword"].unique())},
        custom_data=["keyword", "spatial_layer", "title", "url"],
    )

    for trace in fig.data:
        kw = trace.name
        trace.marker.color = KEY_COLORS.get(kw, trace.marker.color)

    max_dur = df["duration_years"].max()

    fig.update_layout(
        title="Ridgeline-style duration distribution (horizontal violins)",
        xaxis_title="Duration (years)",
        yaxis_title="Keyword",
        legend_title_text="Keyword",
    )

    # Ensure x-axis starts at zero
    if pd.notna(max_dur):
        fig.update_xaxes(range=[0, max_dur * 1.05])

    return fig


def make_timeline(df_sub: pd.DataFrame) -> go.Figure:
    """
    Start-year vs duration scatter:
      - colour = keyword
      - symbol = spatial_layer
    """
    global KEY_COLORS, SPATIAL_SYMBOLS

    df = df_sub.dropna(subset=["year_start_final", "duration_years"])
    if df.empty:
        return go.Figure(layout=dict(title="No temporal data"))

    fig = go.Figure()

    for kw in sorted(df["keyword"].unique()):
        block_kw = df[df["keyword"] == kw]
        if block_kw.empty:
            continue

        for layer in sorted(block_kw["spatial_layer"].unique()):
            block = block_kw[block_kw["spatial_layer"] == layer]
            if block.empty:
                continue
            fig.add_trace(
                go.Scatter(
                    x=block["year_start_final"],
                    y=block["duration_years"],
                    mode="markers",
                    marker=dict(
                        color=KEY_COLORS.get(kw, "grey"),
                        symbol=SPATIAL_SYMBOLS.get(layer, "circle"),
                        size=8,
                        line=dict(width=0.5, color="black"),
                    ),
                    name=f"{kw} – {layer}",
                    hovertext=block["title"],
                    hovertemplate=(
                        "Keyword: %{customdata[0]}<br>"
                        "Spatial layer: %{customdata[1]}<br>"
                        "Start year: %{x}<br>"
                        "Duration: %{y} years<br>"
                        "Title: %{customdata[2]}<br>"
                        "<extra></extra>"
                    ),
                    customdata=block[[
                        "keyword",
                        "spatial_layer",
                        "title",
                        "url"
                    ]].values,
                    showlegend=True,
                )
            )

    fig.update_layout(
        title="Timeline: start year vs duration",
        xaxis_title="Start year",
        yaxis_title="Duration (years)",
    )
    return fig


def make_extent_vs_duration(df_sub: pd.DataFrame) -> go.Figure:
    """
    Scatter of duration vs spatial extent area (deg^2), colour by keyword.
    """
    global KEY_COLORS

    df = df_sub.dropna(subset=["duration_years", "extent_area_deg2"])
    if df.empty:
        return go.Figure(layout=dict(title="No extent/duration data"))

    fig = go.Figure()

    for kw in sorted(df["keyword"].unique()):
        block = df[df["keyword"] == kw]
        if block.empty:
            continue
        fig.add_trace(
            go.Scatter(
                x=block["duration_years"],
                y=block["extent_area_deg2"],
                mode="markers",
                marker=dict(
                    color=KEY_COLORS.get(kw, "grey"),
                    size=8,
                    line=dict(width=0.5, color="black"),
                ),
                name=kw,
                hovertext=block["title"],
                hovertemplate=(
                    "Keyword: %{customdata[0]}<br>"
                    "Spatial layer: %{customdata[1]}<br>"
                    "Duration: %{x} years<br>"
                    "Area: %{y:.2f} deg²<br>"
                    "Title: %{customdata[2]}<br>"
                    "<extra></extra>"
                ),
                customdata=block[[
                    "keyword",
                    "spatial_layer",
                    "title",
                    "url"
                ]].values,
            )
        )

    fig.update_layout(
        title="Spatial extent area vs duration",
        xaxis_title="Duration (years)",
        yaxis_title="Extent area (deg²)",
        legend_title_text="Keyword",
    )
    return fig


def make_chord_keyword_spatial(df_sub: pd.DataFrame) -> go.Figure:
    """
    Chord-like Sankey diagram: keyword → spatial_layer counts.
    (No per-dataset URL here; clickData will just be ignored.)
    """
    global KEY_COLORS

    df = df_sub.copy()
    df = df.dropna(subset=["spatial_layer"])
    if df.empty:
        return go.Figure(layout=dict(title="No keyword ↔ spatial_layer data"))

    counts = (
        df.groupby(["keyword", "spatial_layer"])
        .size()
        .reset_index(name="count")
    )

    if counts.empty:
        return go.Figure(layout=dict(title="No keyword ↔ spatial_layer data"))

    keywords = sorted(counts["keyword"].unique())
    layers = sorted(counts["spatial_layer"].unique())

    # nodes: keywords first, then spatial_layers
    node_labels = keywords + layers
    node_colors = []
    for kw in keywords:
        node_colors.append(KEY_COLORS.get(kw, "#888"))
    for _layer in layers:
        node_colors.append("#BBBBBB")

    # index
    node_index = {lab: i for i, lab in enumerate(node_labels)}

    sources = []
    targets = []
    values = []
    link_colors = []

    for _, row in counts.iterrows():
        kw = row["keyword"]
        layer = row["spatial_layer"]
        c = row["count"]
        sources.append(node_index[kw])
        targets.append(node_index[layer])
        values.append(c)
        link_colors.append(KEY_COLORS.get(kw, "#999999"))

    fig = go.Figure(
        data=[
            go.Sankey(
                arrangement="snap",
                node=dict(
                    pad=15,
                    thickness=20,
                    line=dict(color="black", width=0.5),
                    label=node_labels,
                    color=node_colors,
                ),
                link=dict(
                    source=sources,
                    target=targets,
                    value=values,
                    color=link_colors,
                ),
            )
        ]
    )
    fig.update_layout(
        title="Keyword → spatial_layer connectivity",
    )
    return fig


# ============================================================
# DASH APP SETUP
# ============================================================

def create_dash_app(df: pd.DataFrame):
    global DF, KEYWORDS, KEY_COLORS, SPATIAL_SYMBOLS

    DF = df
    KEYWORDS, KEY_COLORS = build_keyword_colormap(df)
    SPATIAL_SYMBOLS = build_spatial_symbols(df)

    app = dash.Dash(__name__)

    keyword_options = [{"label": "All keywords", "value": "__ALL__"}] + [
        {"label": k, "value": k} for k in KEYWORDS
    ]

    plot_options = [
        {"label": "Map: spatial extents", "value": "map"},
        {"label": "Ridgeline: duration by keyword", "value": "ridge"},
        {"label": "Timeline: start year vs duration", "value": "timeline"},
        {"label": "Extent area vs duration", "value": "extent"},
        {"label": "Chord: keyword → spatial_layer", "value": "chord"},
    ]

    app.layout = html.Div(
        style={"font-family": "Arial, sans-serif", "margin": "10px"},
        children=[
            html.H2("MDR Metadata Dashboard"),
            html.Div(
                style={"display": "flex", "gap": "20px", "margin-bottom": "10px"},
                children=[
                    html.Div(
                        style={"flex": "1"},
                        children=[
                            html.Label("Keyword selection"),
                            dcc.Dropdown(
                                id="keyword-dropdown",
                                options=keyword_options,
                                value="__ALL__",
                                clearable=False,
                            ),
                        ],
                    ),
                    html.Div(
                        style={"flex": "1"},
                        children=[
                            html.Label("Plot type"),
                            dcc.Dropdown(
                                id="plot-type-dropdown",
                                options=plot_options,
                                value="map",
                                clearable=False,
                            ),
                        ],
                    ),
                ],
            ),
            dcc.Graph(
                id="main-graph",
                style={"height": "80vh"},
            ),
            html.Div(
                id="info-panel",
                style={
                    "marginTop": "10px",
                    "padding": "10px",
                    "border": "1px solid #ccc",
                    "borderRadius": "5px",
                    "backgroundColor": "#f9f9f9",
                    "minHeight": "40px",
                },
                children="Click a data point to see dataset details here.",
            ),
        ],
    )

    @app.callback(
        Output("main-graph", "figure"),
        [
            Input("keyword-dropdown", "value"),
            Input("plot-type-dropdown", "value"),
        ],
    )
    def update_figure(keyword_value, plot_type):
        if keyword_value == "__ALL__":
            df_sub = DF.copy()
        else:
            df_sub = DF[DF["keyword"] == keyword_value].copy()

        if df_sub.empty:
            return go.Figure(layout=dict(title="No data for this selection"))

        if plot_type == "map":
            return make_map(df_sub)
        elif plot_type == "ridge":
            # ridgeline uses all data for cross-keyword comparison
            return make_duration_ridge(DF)
        elif plot_type == "timeline":
            return make_timeline(df_sub)
        elif plot_type == "extent":
            return make_extent_vs_duration(df_sub)
        elif plot_type == "chord":
            return make_chord_keyword_spatial(df_sub)
        else:
            return go.Figure(layout=dict(title="Unknown plot type"))

    @app.callback(
        Output("info-panel", "children"),
        Input("main-graph", "clickData"),
    )
    def show_click_info(clickData):
        if clickData is None:
            return "Click a data point to see dataset details here."

        point = clickData["points"][0]

        # Only handle points that carry customdata with URL etc.
        if "customdata" not in point or point["customdata"] is None:
            return "No dataset URL available for this element."

        cd = point["customdata"]
        # expected: [keyword, spatial_layer, title, url]
        if len(cd) < 4:
            return "No dataset URL available for this element."

        keyword, spatial_layer, title, url = cd

        return html.Div(
            [
                html.H4(title or "Untitled dataset"),
                html.P(f"Keyword: {keyword} | Spatial layer: {spatial_layer}"),
                html.A("Open dataset URL", href=url, target="_blank"),
            ]
        )

    return app


# ============================================================
# CLI + entry point
# ============================================================

def main():
    parser = argparse.ArgumentParser(
        description="Interactive MDR dashboard (Dash + Plotly)"
    )
    parser.add_argument(
        "--json",
        required=True,
        help="Path to mdr_metadata_YYYYMMDD_HHMM.json produced by MDR searcher",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8050,
        help="Port for Dash server (default: 8050)",
    )
    args = parser.parse_args()

    df = load_metadata_json(args.json)
    if df.empty:
        sys.exit("Loaded JSON but no records found.")

    print(f"\n📁 Loaded {len(df)} records from {args.json}")
    print("Launching MDR dashboard... Open your browser at:")
    print(f"   http://127.0.0.1:{args.port}/\n")

    app = create_dash_app(df)
    app.run(debug=False, port=args.port)


if __name__ == "__main__":
    main()


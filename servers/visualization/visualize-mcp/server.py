"""
MCP server for generating HTML visualizations and SVG charts.
Replacement for Claude's visualize:show_widget and chart_display_v0 tools.
"""

import math
import re
import subprocess
import textwrap
from pathlib import Path

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("visualize")

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

PALETTE = [
    "#4fc3f7", "#66bb6a", "#ff7043", "#ffd54f", "#b39ddb",
    "#ef5350", "#80cbc4", "#f48fb1", "#90a4ae", "#aed581",
]

# Chart dimensions (axis-based charts)
CHART_W, CHART_H = 800, 500
M_TOP, M_RIGHT, M_BOTTOM, M_LEFT = 55, 30, 80, 70
PLOT_W = CHART_W - M_LEFT - M_RIGHT   # 700
PLOT_H = CHART_H - M_TOP - M_BOTTOM   # 365

# Font family used in all SVG text
FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _slugify(text: str) -> str:
    """Convert text to kebab-case slug."""
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower().strip())
    return slug.strip("-")[:60] or "viz"


def _esc(s: str) -> str:
    """Escape for XML/HTML attribute and text content."""
    return (
        s.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _widget_shell(title: str, body_html: str) -> str:
    """Wrap raw HTML/CSS/JS in a themed document shell."""
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{_esc(title)}</title>
<style>
:root {{
    --color-background-primary: #1a1a2e;
    --color-background-secondary: #16213e;
    --color-text-primary: #e0e0e0;
    --color-text-secondary: #a0a0b0;
    --color-text-muted: #6a6a7a;
    --color-text-tertiary: #6a6a7a;
    --color-text-danger: #ef5350;
    --color-text-info: #4fc3f7;
    --color-border-primary: rgba(255,255,255,0.12);
    --color-border-secondary: rgba(255,255,255,0.08);
    --color-border-tertiary: rgba(255,255,255,0.05);
    --color-accent-blue: #4fc3f7;
    --color-accent-green: #66bb6a;
    --color-accent-orange: #ff7043;
    --color-accent-yellow: #ffd54f;
    --color-accent-purple: #b39ddb;
    --color-accent-red: #ef5350;
    --font-sans: {FONT};
    --border-radius-sm: 4px;
    --border-radius-md: 8px;
    --border-radius-lg: 10px;
    --border-radius-xl: 16px;
}}
@media (prefers-color-scheme: light) {{
    :root {{
        --color-background-primary: #f5f5f5;
        --color-background-secondary: #ffffff;
        --color-text-primary: #1a1a2e;
        --color-text-secondary: #555566;
        --color-text-muted: #888899;
        --color-text-tertiary: #888899;
        --color-text-danger: #c62828;
        --color-text-info: #0288d1;
        --color-border-primary: rgba(0,0,0,0.12);
        --color-border-secondary: rgba(0,0,0,0.08);
        --color-border-tertiary: rgba(0,0,0,0.05);
        --color-accent-blue: #0288d1;
        --color-accent-green: #388e3c;
        --color-accent-orange: #e64a19;
        --color-accent-yellow: #f9a825;
        --color-accent-purple: #7b1fa2;
        --color-accent-red: #c62828;
    }}
}}
*, *::before, *::after {{ box-sizing: border-box; margin: 0; padding: 0; }}
body {{
    font-family: var(--font-sans);
    background: var(--color-background-primary);
    color: var(--color-text-primary);
    padding: 24px;
    line-height: 1.5;
}}
</style>
</head>
<body>
{body_html}
</body>
</html>"""


def _chart_shell(title: str, svg_content: str) -> str:
    """Wrap an SVG chart in a themed HTML document."""
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{_esc(title)}</title>
<style>
body {{
    margin: 0;
    display: flex;
    justify-content: center;
    align-items: center;
    min-height: 100vh;
    background: #1a1a2e;
    font-family: {FONT};
}}
svg {{ max-width: 100%; height: auto; }}
@media (prefers-color-scheme: light) {{
    body {{ background: #f5f5f5; }}
    .chart-bg {{ fill: #f5f5f5 !important; }}
    .plot-bg {{ fill: #ffffff !important; }}
    .grid-line {{ stroke: rgba(0,0,0,0.08) !important; }}
    .axis-text {{ fill: #555566 !important; }}
    .title-text {{ fill: #1a1a2e !important; }}
    .legend-text {{ fill: #1a1a2e !important; }}
    .zero-line {{ stroke: rgba(0,0,0,0.15) !important; }}
    .pie-stroke {{ stroke: #f5f5f5 !important; }}
}}
</style>
</head>
<body>
{svg_content}
</body>
</html>"""


def _write_and_open(path: Path, content: str) -> str:
    """Write HTML to file and open in default browser. Return status message."""
    path.write_text(content, encoding="utf-8")
    subprocess.Popen(["open", str(path)])
    return f"Opened {path}"


# ---------------------------------------------------------------------------
# Axis helpers
# ---------------------------------------------------------------------------


def _nice_ticks(min_val: float, max_val: float, n_ticks: int = 5) -> tuple[float, float, list[float]]:
    """Calculate nice axis bounds and tick values."""
    if min_val == max_val:
        min_val = min_val - 1 if min_val != 0 else -1
        max_val = max_val + 1 if max_val != 0 else 1
    rng = max_val - min_val
    if rng == 0:
        rng = 1
    raw_step = rng / n_ticks
    mag = 10 ** math.floor(math.log10(abs(raw_step)) if raw_step != 0 else 0)
    residual = raw_step / mag
    if residual <= 1.5:
        step = mag
    elif residual <= 3:
        step = 2 * mag
    elif residual <= 7:
        step = 5 * mag
    else:
        step = 10 * mag
    lo = math.floor(min_val / step) * step
    hi = math.ceil(max_val / step) * step
    ticks: list[float] = []
    t = lo
    while t <= hi + step * 0.01:
        ticks.append(round(t, 10))
        t += step
    return lo, hi, ticks


def _fmt_num(v: float) -> str:
    """Format a number for display on axis labels."""
    if v == int(v):
        return str(int(v))
    return f"{v:.1f}"


def _map_y(val: float, y_min: float, y_max: float) -> float:
    """Map a data value to SVG y coordinate within the plot area."""
    if y_max == y_min:
        return M_TOP + PLOT_H / 2
    return M_TOP + PLOT_H * (1 - (val - y_min) / (y_max - y_min))


def _map_x_idx(idx: int, count: int) -> float:
    """Map a data index to SVG x coordinate for line/scatter charts."""
    if count <= 1:
        return M_LEFT + PLOT_W / 2
    return M_LEFT + idx * PLOT_W / (count - 1)


# ---------------------------------------------------------------------------
# SVG chart builders
# ---------------------------------------------------------------------------


def _svg_header(width: int = CHART_W, height: int = CHART_H) -> str:
    return f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}">'


def _svg_bg_and_title(title: str, width: int = CHART_W, height: int = CHART_H) -> list[str]:
    """Common background rect and title text."""
    return [
        f'<rect class="chart-bg" width="{width}" height="{height}" fill="#1a1a2e"/>',
        f'<text class="title-text" x="{width / 2}" y="35" text-anchor="middle" '
        f'fill="#e0e0e0" font-family="{FONT}" font-size="18" font-weight="600">'
        f'{_esc(title)}</text>',
    ]


def _svg_plot_area() -> str:
    return (
        f'<rect class="plot-bg" x="{M_LEFT}" y="{M_TOP}" '
        f'width="{PLOT_W}" height="{PLOT_H}" fill="#16213e" rx="4"/>'
    )


def _svg_grid_and_y(y_ticks: list[float], y_min: float, y_max: float, y_label: str) -> list[str]:
    """Horizontal grid lines, y-axis tick labels, and y-axis label."""
    parts: list[str] = []
    for t in y_ticks:
        y = _map_y(t, y_min, y_max)
        parts.append(
            f'<line class="grid-line" x1="{M_LEFT}" y1="{y:.1f}" '
            f'x2="{M_LEFT + PLOT_W}" y2="{y:.1f}" '
            f'stroke="rgba(255,255,255,0.08)" stroke-width="1"/>'
        )
        parts.append(
            f'<text class="axis-text" x="{M_LEFT - 8}" y="{y + 4:.1f}" '
            f'text-anchor="end" fill="#a0a0b0" font-family="{FONT}" '
            f'font-size="12">{_fmt_num(t)}</text>'
        )
    if y_label:
        yl_y = M_TOP + PLOT_H / 2
        parts.append(
            f'<text class="axis-text" x="18" y="{yl_y}" text-anchor="middle" '
            f'fill="#a0a0b0" font-family="{FONT}" font-size="13" '
            f'transform="rotate(-90,18,{yl_y})">{_esc(y_label)}</text>'
        )
    return parts


def _svg_x_labels(x_labels: list[str], count: int, mode: str = "point") -> list[str]:
    """X-axis tick labels. mode='point' for line/scatter, 'bar' for bar charts."""
    parts: list[str] = []
    for i, label in enumerate(x_labels):
        if mode == "bar":
            group_width = PLOT_W / count
            x = M_LEFT + i * group_width + group_width / 2
        else:
            x = _map_x_idx(i, count)
        parts.append(
            f'<text class="axis-text" x="{x:.1f}" y="{M_TOP + PLOT_H + 20}" '
            f'text-anchor="middle" fill="#a0a0b0" font-family="{FONT}" '
            f'font-size="12">{_esc(str(label))}</text>'
        )
    return parts


def _svg_legend(series: list[dict], y_pos: float | None = None) -> list[str]:
    """Render a horizontal legend at the bottom of the chart."""
    parts: list[str] = []
    y = y_pos if y_pos is not None else CHART_H - 28
    lx = float(M_LEFT)
    for si, s in enumerate(series):
        color = s.get("color") or PALETTE[si % len(PALETTE)]
        name = _esc(s.get("name", f"Series {si + 1}"))
        parts.append(
            f'<rect x="{lx}" y="{y}" width="12" height="12" fill="{color}" rx="2"/>'
        )
        parts.append(
            f'<text class="legend-text" x="{lx + 16}" y="{y + 10}" '
            f'fill="#e0e0e0" font-family="{FONT}" font-size="12">{name}</text>'
        )
        lx += len(s.get("name", f"Series {si + 1}")) * 7.5 + 32
    return parts


# ---------------------------------------------------------------------------
# Chart type builders
# ---------------------------------------------------------------------------


def _build_line_chart(title: str, series: list[dict], x_labels: list[str], y_label: str) -> str:
    all_vals = [v for s in series for v in s.get("values", [])]
    if not all_vals:
        return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 200"><text x="200" y="100" text-anchor="middle" fill="#e0e0e0">No data</text></svg>'

    y_min, y_max, y_ticks = _nice_ticks(min(all_vals), max(all_vals))
    n = len(x_labels) if x_labels else max(len(s.get("values", [])) for s in series)

    parts = [_svg_header()]
    parts.extend(_svg_bg_and_title(title))
    parts.append(_svg_plot_area())
    parts.extend(_svg_grid_and_y(y_ticks, y_min, y_max, y_label))
    if x_labels:
        parts.extend(_svg_x_labels(x_labels, len(x_labels), mode="point"))

    # Data series: lines + dots
    for si, s in enumerate(series):
        color = s.get("color") or PALETTE[si % len(PALETTE)]
        vals = s.get("values", [])
        points = []
        for i, v in enumerate(vals):
            x = _map_x_idx(i, n)
            y = _map_y(v, y_min, y_max)
            points.append(f"{x:.1f},{y:.1f}")
        if points:
            parts.append(
                f'<polyline points="{" ".join(points)}" fill="none" '
                f'stroke="{color}" stroke-width="2.5" '
                f'stroke-linejoin="round" stroke-linecap="round"/>'
            )
            for i, v in enumerate(vals):
                x = _map_x_idx(i, n)
                y = _map_y(v, y_min, y_max)
                parts.append(
                    f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" '
                    f'fill="{color}" stroke="#16213e" stroke-width="2"/>'
                )

    parts.extend(_svg_legend(series))
    parts.append("</svg>")
    return "\n".join(parts)


def _build_bar_chart(title: str, series: list[dict], x_labels: list[str], y_label: str) -> str:
    all_vals = [v for s in series for v in s.get("values", [])]
    if not all_vals:
        return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 200"><text x="200" y="100" text-anchor="middle" fill="#e0e0e0">No data</text></svg>'

    data_min = min(min(all_vals), 0)
    data_max = max(all_vals)
    y_min, y_max, y_ticks = _nice_ticks(data_min, data_max)

    n_groups = len(x_labels) if x_labels else max(len(s.get("values", [])) for s in series)
    n_series = len(series)
    group_width = PLOT_W / n_groups
    bar_gap = max(2, group_width * 0.1)
    bar_total_width = group_width - bar_gap * 2
    bar_width = bar_total_width / n_series if n_series else bar_total_width

    parts = [_svg_header()]
    parts.extend(_svg_bg_and_title(title))
    parts.append(_svg_plot_area())
    parts.extend(_svg_grid_and_y(y_ticks, y_min, y_max, y_label))
    if x_labels:
        parts.extend(_svg_x_labels(x_labels, n_groups, mode="bar"))

    # Zero line
    zero_y = _map_y(0, y_min, y_max)
    parts.append(
        f'<line class="zero-line" x1="{M_LEFT}" y1="{zero_y:.1f}" '
        f'x2="{M_LEFT + PLOT_W}" y2="{zero_y:.1f}" '
        f'stroke="rgba(255,255,255,0.15)" stroke-width="1"/>'
    )

    # Bars
    for gi in range(n_groups):
        group_x = M_LEFT + gi * group_width
        for si, s in enumerate(series):
            vals = s.get("values", [])
            if gi >= len(vals):
                continue
            v = vals[gi]
            color = s.get("color") or PALETTE[si % len(PALETTE)]
            bx = group_x + bar_gap + si * bar_width
            by_top = _map_y(v, y_min, y_max)
            by_zero = _map_y(0, y_min, y_max)
            if v >= 0:
                parts.append(
                    f'<rect x="{bx:.1f}" y="{by_top:.1f}" '
                    f'width="{bar_width - 1:.1f}" height="{max(1, by_zero - by_top):.1f}" '
                    f'fill="{color}" rx="2"/>'
                )
            else:
                parts.append(
                    f'<rect x="{bx:.1f}" y="{by_zero:.1f}" '
                    f'width="{bar_width - 1:.1f}" height="{max(1, by_top - by_zero):.1f}" '
                    f'fill="{color}" rx="2"/>'
                )

    parts.extend(_svg_legend(series))
    parts.append("</svg>")
    return "\n".join(parts)


def _build_scatter_chart(title: str, series: list[dict], x_labels: list[str], y_label: str) -> str:
    all_vals = [v for s in series for v in s.get("values", [])]
    if not all_vals:
        return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 200"><text x="200" y="100" text-anchor="middle" fill="#e0e0e0">No data</text></svg>'

    y_min, y_max, y_ticks = _nice_ticks(min(all_vals), max(all_vals))
    n = len(x_labels) if x_labels else max(len(s.get("values", [])) for s in series)

    parts = [_svg_header()]
    parts.extend(_svg_bg_and_title(title))
    parts.append(_svg_plot_area())
    parts.extend(_svg_grid_and_y(y_ticks, y_min, y_max, y_label))
    if x_labels:
        parts.extend(_svg_x_labels(x_labels, len(x_labels), mode="point"))

    for si, s in enumerate(series):
        color = s.get("color") or PALETTE[si % len(PALETTE)]
        vals = s.get("values", [])
        for i, v in enumerate(vals):
            x = _map_x_idx(i, n)
            y = _map_y(v, y_min, y_max)
            parts.append(
                f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5" '
                f'fill="{color}" fill-opacity="0.7" '
                f'stroke="{color}" stroke-width="1.5"/>'
            )

    parts.extend(_svg_legend(series))
    parts.append("</svg>")
    return "\n".join(parts)


def _build_pie_chart(title: str, series: list[dict], x_labels: list[str]) -> str:
    PIE_W, PIE_H = 700, 500
    CX, CY = 260, 260
    R = 180

    # Determine slices: single series with multiple values, or multiple series
    if len(series) == 1:
        vals = series[0].get("values", [])
        labels = x_labels if x_labels else [f"Slice {i + 1}" for i in range(len(vals))]
        colors = [PALETTE[i % len(PALETTE)] for i in range(len(vals))]
    else:
        vals = [s.get("values", [0])[0] if s.get("values") else 0 for s in series]
        labels = [s.get("name", f"Series {i + 1}") for i, s in enumerate(series)]
        colors = [s.get("color") or PALETTE[i % len(PALETTE)] for i, s in enumerate(series)]

    total = sum(vals)
    if not vals or total == 0:
        return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 200"><text x="200" y="100" text-anchor="middle" fill="#e0e0e0">No data</text></svg>'

    parts = [_svg_header(PIE_W, PIE_H)]
    parts.extend(_svg_bg_and_title(title, PIE_W, PIE_H))

    angle = -math.pi / 2  # Start from top (12 o'clock)
    for i, v in enumerate(vals):
        if v == 0:
            continue
        sweep = 2 * math.pi * v / total
        x1 = CX + R * math.cos(angle)
        y1 = CY + R * math.sin(angle)
        x2 = CX + R * math.cos(angle + sweep)
        y2 = CY + R * math.sin(angle + sweep)
        large_arc = 1 if sweep > math.pi else 0
        parts.append(
            f'<path d="M {CX},{CY} L {x1:.2f},{y1:.2f} '
            f'A {R},{R} 0 {large_arc} 1 {x2:.2f},{y2:.2f} Z" '
            f'fill="{colors[i]}" class="pie-stroke" stroke="#1a1a2e" stroke-width="2"/>'
        )
        # Percentage label on slice (only if big enough)
        mid_angle = angle + sweep / 2
        lx = CX + R * 0.65 * math.cos(mid_angle)
        ly = CY + R * 0.65 * math.sin(mid_angle)
        pct = v / total * 100
        if pct >= 5:
            parts.append(
                f'<text x="{lx:.1f}" y="{ly + 4:.1f}" text-anchor="middle" '
                f'fill="#fff" font-family="{FONT}" font-size="12" '
                f'font-weight="600">{pct:.0f}%</text>'
            )
        angle += sweep

    # Legend on the right side
    legend_x = CX + R + 40
    for i, v in enumerate(vals):
        lbl = labels[i] if i < len(labels) else f"Slice {i + 1}"
        ly = 80 + i * 26
        parts.append(
            f'<rect x="{legend_x}" y="{ly}" width="12" height="12" '
            f'fill="{colors[i]}" rx="2"/>'
        )
        parts.append(
            f'<text class="legend-text" x="{legend_x + 18}" y="{ly + 11}" '
            f'fill="#e0e0e0" font-family="{FONT}" font-size="12">'
            f'{_esc(str(lbl))} ({_fmt_num(v)})</text>'
        )

    parts.append("</svg>")
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# MCP Tools
# ---------------------------------------------------------------------------


@mcp.tool()
def show_widget(html: str, title: str = "Visualization") -> str:
    """
    Render an HTML/CSS/JS widget in the browser.

    Wraps the provided HTML in a themed document shell with dark/light
    mode support and CSS custom properties, then opens it in the default browser.

    The shell pre-defines these CSS custom properties that your HTML can use:
    --color-background-primary, --color-background-secondary,
    --color-text-primary, --color-text-secondary, --color-text-muted,
    --color-text-tertiary, --color-text-danger, --color-text-info,
    --color-border-primary, --color-border-secondary, --color-border-tertiary,
    --color-accent-blue/green/orange/yellow/purple/red,
    --font-sans, --border-radius-sm/md/lg/xl

    Args:
        html: Complete HTML/CSS/JS fragment to render (becomes the <body> content).
        title: Page title and filename slug.
    """
    slug = _slugify(title)
    path = Path(f"/tmp/kilo-viz-{slug}.html")
    content = _widget_shell(title, html)
    return _write_and_open(path, content)


@mcp.tool()
def chart(
    title: str,
    series: list[dict],
    chart_type: str = "line",
    x_labels: list[str] | None = None,
    y_label: str = "",
) -> str:
    """
    Generate a pure-SVG chart and open it in the browser.

    No external dependencies. Charts render as inline SVG with a dark theme
    by default and automatic light theme via prefers-color-scheme.

    Args:
        title: Chart title displayed above the chart.
        series: Data series list. Each dict has keys:
            - name (str): Legend label
            - values (list[float]): Data points
            - color (str, optional): Hex color like "#4fc3f7"
        chart_type: One of "line", "bar", "scatter", "pie".
        x_labels: Labels for the x-axis (one per data point). For pie charts
            these become slice labels when using a single series.
        y_label: Label for the y-axis (ignored for pie charts).
    """
    x_labels = x_labels or []
    ct = chart_type.lower().strip()

    if ct == "line":
        svg = _build_line_chart(title, series, x_labels, y_label)
    elif ct == "bar":
        svg = _build_bar_chart(title, series, x_labels, y_label)
    elif ct == "scatter":
        svg = _build_scatter_chart(title, series, x_labels, y_label)
    elif ct == "pie":
        svg = _build_pie_chart(title, series, x_labels)
    else:
        return f"Unknown chart type: {chart_type}. Supported: line, bar, scatter, pie."

    slug = _slugify(title)
    path = Path(f"/tmp/kilo-chart-{slug}.html")
    content = _chart_shell(title, svg)
    return _write_and_open(path, content)


@mcp.tool()
def read_me() -> str:
    """
    Return design system guidance for building visualizations.

    Call this before using show_widget to understand available layout types,
    the color system, and styling conventions. Returns guidance on layout
    types (Ranked List, Comparison Table, Card Grid, Timeline, Dashboard,
    Key-Value Detail), the dark/light theme design system, and tag color
    semantics.
    """
    return textwrap.dedent("""\
    # Visualize MCP -- Design Guide

    ## Tools Available

    1. **show_widget(html, title)** -- Render any HTML/CSS/JS widget in the browser.
       The HTML is wrapped in a document shell with CSS custom properties for theming.

    2. **chart(title, series, chart_type, x_labels, y_label)** -- Generate a pure-SVG
       chart (line, bar, scatter, pie) and open it in the browser.

    3. **read_me()** -- This guidance text.

    ## Design System (for show_widget HTML)

    ### CSS Custom Properties (auto-defined by the document shell)
    - --color-background-primary: page bg (#1a1a2e dark / #f5f5f5 light)
    - --color-background-secondary: card bg (#16213e dark / #ffffff light)
    - --color-text-primary: main text (#e0e0e0 dark / #1a1a2e light)
    - --color-text-secondary: secondary text (#a0a0b0 dark / #555566 light)
    - --color-text-muted: muted text (#6a6a7a dark / #888899 light)
    - --color-text-tertiary: same as muted, for Claude widget compatibility
    - --color-text-danger: error/warning text (#ef5350 dark / #c62828 light)
    - --color-text-info: link/info text (#4fc3f7 dark / #0288d1 light)
    - --color-border-primary/secondary/tertiary: borders at varying opacity
    - --color-accent-blue/green/orange/yellow/purple/red: accent colors
    - --font-sans: system font stack
    - --border-radius-sm/md/lg/xl: 4/8/10/16px

    ### Typography
    - Title: 1.5rem, font-weight 600
    - Section header: 0.75rem, uppercase, letter-spacing 0.1em
    - Card title: 1rem, font-weight 600
    - Body text: 0.9rem

    ### Spacing
    - Page padding: 24px (already applied to body by the shell)
    - Card padding: 20px
    - Card gap: 12px
    - Card border-radius: var(--border-radius-lg)
    - Max content width: 800px, centered

    ## Layout Types (for show_widget)

    Choose the best layout for the data:

    ### Ranked List
    Ordered items with metadata and status tags. Numbered cards in a vertical stack.
    Cards are clickable to expand details via onclick="this.classList.toggle('open')".

    ### Comparison Table
    Side-by-side comparison across dimensions. Styled HTML table with sticky header.

    ### Card Grid
    Collections of equal-weight items. CSS Grid, 2-3 columns.

    ### Timeline
    Chronologically ordered events. Vertical timeline with date markers left, content right.

    ### Dashboard
    Mixed data. Top row: metric cards (big number + label). Below: tables or lists.

    ### Key-Value Detail
    Single item with many attributes. Two-column layout (label left, value right).

    ## Tag Color Semantics

    | Meaning           | Background rgba              | Text color |
    |-------------------|------------------------------|------------|
    | Positive/success  | rgba(102,187,106,0.15)       | #66bb6a    |
    | Recommended       | rgba(79,195,247,0.15)        | #4fc3f7    |
    | Neutral/info      | rgba(160,160,176,0.15)       | #a0a0b0    |
    | Warning/verify    | rgba(255,112,67,0.15)        | #ff7043    |
    | Future/deferred   | rgba(255,213,79,0.15)        | #ffd54f    |
    | Negative/risk     | rgba(239,83,80,0.15)         | #ef5350    |

    ## Rules

    - NO external dependencies (no CDN, no JS libraries)
    - Everything must be self-contained and work from file:// URLs
    - Use semantic HTML: <table> for tables, <ol> for ranked lists, <section> for groups
    - JavaScript only for interactivity (expand/collapse, sort), never for core rendering
    - Use the CSS custom properties above for all colors/fonts/radii
    - Include max-width: 800px; margin: 0 auto on the main container
    """)


if __name__ == "__main__":
    mcp.run()

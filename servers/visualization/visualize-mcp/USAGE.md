# Visualize-MCP Usage Guide

## Tool Overview

The `@visualize-mcp` server provides two tools:

| Tool | Purpose | Works? |
|------|---------|--------|
| `show-widget` | Render arbitrary HTML in browser | Yes |
| `chart` | Generate SVG charts from data | Broken (returns "No data" SVG) |

## The Chart Tool is Broken

The `chart` tool (`--chart-type line|bar|pie|scatter`) generates a static SVG with just `<text>No data</text>`. It does not correctly parse the `--series` and `--x-labels` arguments when passed via CLI flags. Even `--stdin` JSON input produces the same result. Do not use this tool.

**Verified broken**: 2026-05-01. All chart types (line, pie, bar). Both `--flag` and `--stdin` input modes.

## How to Actually Render Charts: show-widget

The `show-widget` tool works correctly. It takes an HTML string and opens it in the browser.

### Critical Rules for show-widget

1. **Use `--stdin` only.** The `--html` flag does not work for complex HTML. Always pipe JSON:
   ```bash
   echo '{"html":"<h1>Hello</h1>"}' | ~/.local/bin/mcp2cli @visualize-mcp show-widget --stdin
   ```

2. **No external dependencies.** The HTML is served as a `file://` URL. CDN scripts (Chart.js, D3, etc.) will not load. Use pure SVG inline.

3. **JSON string rules for HTML embedding:**
   - Escape all double quotes in HTML as `\"` (backslash-quote)
   - Escape backslashes as `\\`
   - Or use heredoc with `cat << 'EOF'` to avoid shell escaping entirely

4. **SVG viewBox sizing.** Use `viewBox="0 0 W H"` and `preserveAspectRatio="xMidYMid meet"` so SVGs scale to their container. Add `overflow: hidden` to card containers.

5. **Dark theme by default.** The visualization opens in a bare browser tab. Use dark backgrounds (`#0f172a`, `#1e293b`) matching the system theme.

### Working Example Pattern

```bash
cat << 'HTMLEOF' | ~/.local/bin/mcp2cli @visualize-mcp show-widget --stdin
{"html":"<!DOCTYPE html><html><head><style>body{background:#0f172a;color:#e2e8f0;font:14px sans-serif;padding:20px}</style></head><body><h1>Chart Title</h1><svg viewBox='0 0 800 400' preserveAspectRatio='xMidYMid meet'><!-- SVG elements --></svg></body></html>"}
HTMLEOF
```

## SVG Bar Chart Template

For horizontal bar charts, use this pattern:

```svg
<svg viewBox="0 0 380 200" preserveAspectRatio="xMidYMid meet">
  <g transform="translate(10,12)">
    <text class="lbl" x="0" y="8">Label</text>
    <rect x="105" y="0" width="WIDTH" height="12" fill="#38bdf8" rx="2"/>
    <text class="val" x="POS" y="10">VALUE</text>
    <!-- repeat for each bar -->
  </g>
</svg>
```

Scale bar widths proportionally: `width = value / max_value * 275` (for 380px viewBox with 105px label offset).

## SVG Line Chart Template

Use polyline elements:

```svg
<svg viewBox="0 0 800 200" preserveAspectRatio="xMidYMid meet">
  <g transform="translate(45,15)">
    <line x1="0" y1="165" x2="740" y2="165" stroke="#334155"/>
    <polyline points="X1,Y1 X2,Y2 ..." fill="none" stroke="#38bdf8" stroke-width="2"/>
    <!-- points as rect elements -->
  </g>
</svg>
```

Scale Y values: `y = (1 - value / max_value) * 165` (for 165px plot height).

## Layout Pattern

Use CSS Grid for multi-chart dashboards:

```css
.grid{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.card{background:#1e293b;border-radius:8px;padding:14px;border:1px solid #334155;overflow:hidden;min-width:0}
.fg{grid-column:1/-1}
```

## Color Palette

```css
Blue:   #38bdf8   Purple: #a78bfa   Green:  #4ade80
Orange: #fb923c   Red:    #f87171   Teal:   #2dd4bf
Pink:   #f472b6   Yellow: #fbbf24   Slate:  #64748b
```

## Lessons Learned

1. **Never use the chart tool.** It silently fails with "No data".
2. **show-widget + inline SVG is the only working path.**
3. **Heredoc + stdin avoids all shell escaping nightmares.**
4. **SVG viewBox with preserveAspectRatio is mandatory for responsive sizing.**
5. **overflow:hidden on containers prevents SVG overflow.**
6. **No CDN scripts work from file:// URLs. Pure SVG only.**

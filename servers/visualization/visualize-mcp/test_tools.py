"""Quick smoke test for all three tools."""
import server


def test_show_widget():
    html = """
    <div style="max-width:800px;margin:0 auto">
      <h1 style="font-size:1.5rem;font-weight:600;margin-bottom:16px;color:var(--color-text-primary)">Test Widget</h1>
      <div style="background:var(--color-background-secondary);padding:20px;border-radius:var(--border-radius-lg);border:1px solid var(--color-border-secondary)">
        <h2 style="font-size:1rem;font-weight:600;color:var(--color-accent-blue)">Card Title</h2>
        <p style="font-size:0.9rem;color:var(--color-text-secondary);margin-top:8px">This card uses CSS custom properties from the document shell.</p>
        <span style="display:inline-block;margin-top:12px;padding:4px 10px;border-radius:6px;font-size:0.75rem;background:rgba(102,187,106,0.15);color:#66bb6a">Success</span>
      </div>
    </div>
    """
    result = server.show_widget(html, "Test Widget")
    print(f"[show_widget] {result}")
    assert "/tmp/kilo-viz-test-widget.html" in result


def test_chart_line():
    result = server.chart(
        title="7-Day Sleep Data",
        series=[
            {"name": "Hours Slept", "values": [7.2, 6.5, 8.1, 7.0, 6.8, 8.5, 7.3], "color": "#4fc3f7"},
            {"name": "Target", "values": [7.5, 7.5, 7.5, 7.5, 7.5, 7.5, 7.5], "color": "#66bb6a"},
        ],
        chart_type="line",
        x_labels=["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
        y_label="Hours",
    )
    print(f"[chart line] {result}")
    assert "/tmp/kilo-chart-" in result


def test_chart_bar():
    result = server.chart(
        title="Quarterly Revenue",
        series=[
            {"name": "2024", "values": [120, 150, 180, 200]},
            {"name": "2025", "values": [140, 170, 210, 240]},
        ],
        chart_type="bar",
        x_labels=["Q1", "Q2", "Q3", "Q4"],
        y_label="Revenue ($K)",
    )
    print(f"[chart bar] {result}")
    assert "/tmp/kilo-chart-" in result


def test_chart_pie():
    result = server.chart(
        title="Time Allocation",
        series=[{"name": "Activities", "values": [8, 9, 2, 1.5, 2, 1.5]}],
        chart_type="pie",
        x_labels=["Sleep", "Work", "Exercise", "Commute", "Leisure", "Meals"],
    )
    print(f"[chart pie] {result}")
    assert "/tmp/kilo-chart-" in result


def test_read_me():
    result = server.read_me()
    print(f"[read_me] returned {len(result)} chars")
    assert "show_widget" in result
    assert "chart" in result
    assert "Tag Color" in result


if __name__ == "__main__":
    test_show_widget()
    test_chart_line()
    test_chart_bar()
    test_chart_pie()
    test_read_me()
    print("\nAll tests passed.")

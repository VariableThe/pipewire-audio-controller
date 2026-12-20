import json
import subprocess

import pytest
from conftest import fixture_text

from monitor_layout import detect
from monitor_layout.model import LayoutError


def test_hyprctl_dual_fixture_physical_size():
    res = detect.parse_hyprctl_monitors(fixture_text("hyprctl-dual.json"))
    assert res.source == "hyprctl"
    assert not res.approximate
    mons = res.monitors
    assert len(mons) == 2
    left, right = mons
    assert all(m.physical_known for m in mons)
    assert left.width_cm == pytest.approx(59.7, abs=0.02)
    assert left.orientation == "landscape" == right.orientation
    # consistent geometry: side-by-side panels remain exactly adjacent
    assert right.x_cm == pytest.approx(left.width_cm, abs=0.02)


def test_hyprctl_mixed_fixture_portrait_fallback_and_consistency():
    res = detect.parse_hyprctl_monitors(fixture_text("hyprctl-mixed.json"))
    mons = res.monitors
    assert len(mons) == 3
    assert mons[1].orientation == "portrait"
    assert mons[0].physical_known and mons[1].physical_known
    # eDP-1 reports no physical size -> whole result flagged approximate
    assert mons[2].physical_known is False
    assert res.approximate
    # one global scale: the side panel starts exactly where the main ends
    assert mons[1].x_cm == pytest.approx(mons[0].width_cm, abs=0.02)
    assert any("approximate" in w or "mixed" in w.lower() for w in res.warnings)
    # Hyprland reports the rotated side panel's unrotated 1920x1080 mode. Its
    # density is within 10% of the ultrawide's, so this is not mixed DPI.
    assert not any("median" in w for w in res.warnings)
    side = detect.detected_to_monitor(mons[1], "monitor-2").rect()
    assert side.height > side.width


def test_hyprctl_rejects_malformed():
    with pytest.raises(LayoutError):
        detect.parse_hyprctl_monitors("not json")
    with pytest.raises(LayoutError):
        detect.parse_hyprctl_monitors("{}")
    with pytest.raises(LayoutError):
        detect.parse_hyprctl_monitors('[{"name": "X"}]')
    with pytest.raises(LayoutError):
        detect.parse_hyprctl_monitors(
            '[{"name":"X","width":0,"height":10,"x":0,"y":0}]'
        )
    with pytest.raises(LayoutError):
        detect.parse_hyprctl_monitors(
            '[{"name":"X","width":10,"height":10,"x":0,"y":0,"transform":"rotated"}]'
        )


def test_wlr_randr_fixture_rotation_keeps_panel_scale():
    res = detect.parse_wlr_randr(fixture_text("wlr-randr-single.txt"))
    assert res.source == "wlr-randr"
    mons = res.monitors
    assert [m.name for m in mons] == ["HDMI-A-1", "DP-1"]  # disabled skipped
    assert mons[1].orientation == "portrait"
    # Both are 597x336 mm 2560x1440 panels; wlr-randr reports the rotated
    # panel's mode unrotated, like its physical size. Same density, so no
    # mixed-DPI warning and no shrinking towards a median.
    assert not any("median" in w for w in res.warnings)
    for mon in mons:
        assert (mon.width_cm, mon.height_cm) == pytest.approx((59.7, 33.6), abs=0.05)
    side = detect.detected_to_monitor(mons[1], "monitor-2").rect()
    assert (side.width, side.height) == pytest.approx((33.6, 59.7), abs=0.1)
    # geometry stays consistent: the right panel starts at the left
    # panel's right edge, no tearing
    assert mons[1].x_cm == pytest.approx(mons[0].width_cm, abs=0.02)


HIDPI_HYPRCTL = json.dumps([
    {"name": "eDP-1", "width": 2880, "height": 1800, "x": 0, "y": 0, "scale": 2.0,
     "transform": 0, "physicalWidth": 302, "physicalHeight": 189},
    {"name": "DP-1", "width": 2560, "height": 1440, "x": 1440, "y": 0, "scale": 1.0,
     "transform": 0, "physicalWidth": 597, "physicalHeight": 336},
])
HIDPI_WLR_RANDR = """\
eDP-1 "Laptop panel"
  Physical size: 302x189 mm
  Enabled: yes
  Modes:
    2880x1800 px, 60.000000 Hz (preferred, current)
  Position: 0,0
  Transform: normal
  Scale: 2.000000
DP-1 "External"
  Physical size: 597x336 mm
  Enabled: yes
  Modes:
    2560x1440 px, 59.951000 Hz (preferred, current)
  Position: 1440,0
  Transform: normal
  Scale: 1.000000
"""


@pytest.mark.parametrize(
    ("parse", "text"),
    [(detect.parse_hyprctl_monitors, HIDPI_HYPRCTL), (detect.parse_wlr_randr, HIDPI_WLR_RANDR)],
    ids=["hyprctl", "wlr-randr"],
)
def test_scaled_panel_uses_the_same_pixels_as_positions(parse, text):
    res = parse(text)
    laptop, external = res.monitors
    # Positions are compositor pixels; a panel at scale 2 spans half its mode.
    assert external.x_cm == pytest.approx(laptop.width_cm, abs=0.02)
    assert laptop.width_cm == pytest.approx(30.2, rel=0.1)
    assert external.width_cm == pytest.approx(59.7, rel=0.1)
    # Even per compositor pixel the laptop is 11% denser (1440 px over 30.2 cm,
    # 2560 px over 59.7 cm), so this pair is real mixed DPI and is warned about.
    assert any("median" in w for w in res.warnings)


def test_bad_compositor_scale_is_rejected():
    with pytest.raises(LayoutError):
        detect.parse_hyprctl_monitors('[{"name":"X","width":10,"height":10,"x":0,"y":0,"scale":0}]')
    with pytest.raises(LayoutError):
        detect.parse_wlr_randr('X "x"\n  Modes:\n    10x10 px, 60.000000 Hz (current)\n  Scale: none\n')


def test_detect_falls_back_and_gracefully_reports_missing_tools():
    def runner(argv):
        raise FileNotFoundError(2, "no such file", argv[0])

    result = detect.detect_monitors(runner=runner)
    assert result.source == "none"
    assert result.monitors == []
    assert result.error and "manually" in result.error


def test_detect_uses_hyprctl_first():
    calls = []

    def runner(argv):
        calls.append(argv[0])
        return fixture_text("hyprctl-dual.json")

    result = detect.detect_monitors(runner=runner)
    assert result.source == "hyprctl"
    assert len(result.monitors) == 2
    assert calls == ["hyprctl"]


def test_detect_falls_back_to_wlr_randr_on_timeout():
    def runner(argv):
        if argv[0] == "hyprctl":
            raise subprocess.TimeoutExpired(argv, 5)
        return fixture_text("wlr-randr-single.txt")

    result = detect.detect_monitors(runner=runner)
    assert result.source == "wlr-randr"
    assert len(result.monitors) == 2


def test_detected_to_monitor_round_trip():
    dm = detect.parse_hyprctl_monitors(fixture_text("hyprctl-dual.json")).monitors[0]
    mon = detect.detected_to_monitor(dm, "monitor-1")
    mon.validate()
    assert mon.orientation == "landscape"
    assert mon.width == pytest.approx(59.7, abs=0.05)

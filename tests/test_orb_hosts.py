"""The Orb's native windows agree with the page, and the Windows host keeps its edges smooth.

Runs anywhere: it reads pill-windows.ps1 and orb-pill.css as text and imports the Mac host's
pure logic. Whether the edges really look smooth, and what a click on a transparent corner
hits, needs a Windows machine (tests/test_pill_windows_native_windows.py and a person).
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PS1 = (ROOT / "pill-windows.ps1").read_text(encoding="utf-8")
CSS = (ROOT / "ui/pill/orb-pill.css").read_text(encoding="utf-8")


def css_sizes():
    """The sizes orb-pill.css's header states, which its rules draw."""
    m = re.search(r"row (\d+) \(the orb's square\), status (\d+), strip (\d+) x (\d+), "
                  r"menu (\d+) x (\d+), settings (\d+) x (\d+)", CSS)
    assert m, "orb-pill.css lost its size header"
    row, status, sw, sh, mw, mh, tw, th = map(int, m.groups())
    assert f"--orb-row: {row}px" in CSS and f"--orb-status: {status}px" in CSS
    assert sh == row + status                       # the strip is the row plus the status line
    return {"compact": (row, row), "strip": (sw, sh), "menu": (mw, mh), "settings": (tw, th)}


def ps1_const(name):
    return int(re.search(rf"\b{name} = (\d+)", PS1).group(1))


def test_windows_sizes_match_the_page():
    sizes = css_sizes()
    assert sizes["compact"] == (ps1_const("ORB_ROW"), ps1_const("ORB_ROW"))
    assert sizes["strip"] == (ps1_const("ORB_OPEN_WIDTH"), ps1_const("ORB_STRIP_H"))
    assert sizes["menu"] == (ps1_const("ORB_OPEN_WIDTH"), ps1_const("ORB_MENU_H"))
    assert sizes["settings"] == (ps1_const("ORB_OPEN_WIDTH"), ps1_const("ORB_SETTINGS_H"))


def test_mac_sizes_match_the_page():
    import importlib.util
    spec = importlib.util.spec_from_file_location("vpm_hosts", ROOT / "patches/voice_pill_mac.py")
    mac = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mac)
    assert mac.ORB_SURFACES == css_sizes()


def test_windows_uses_dwm_transparency_and_no_region_for_the_orb():
    """PR #8 (FELIX-voice on the VM, Robert): a 1-bit window region cannot anti-alias and left a
    white ring; DWM per-pixel transparency does not. The classic pill keeps its region."""
    assert "DwmExtendFrameIntoClientArea(hwnd, ref glass)" in PS1
    assert "l = -1, r = -1, t = -1, b = -1" in PS1
    assert "win.Background = System.Windows.Media.Brushes.Transparent" in PS1
    assert "CompositionTarget.BackgroundColor = System.Windows.Media.Colors.Transparent" in PS1
    assert "ctl.DefaultBackgroundColor = System.Drawing.Color.Transparent" in PS1
    assert "AllowsTransparency = true" not in PS1      # a layered window: WebView2's weak spot
    region = PS1[PS1.index("void ApplyRegion()"):PS1.index("// Own drag loop")]
    assert "if (IsOrbMode()) {" in region and "SetWindowRgn(hwnd, IntPtr.Zero, true);" in region
    assert "CreateRoundRectRgn(0, 0, w + 1, h + 1, round, round)" in region   # classic, unchanged


def test_windows_shows_the_window_again_after_dropping_the_classic_region():
    """Robert's laptop, 2026-12-05: a white square behind the floating Orb. Every start shows the
    classic pill first (mode "pill", with its region); once a region has been on the window,
    WebView2 draws its transparent pixels white, and taking the region away alone does not undo
    it (measured on that laptop: white with the region step, transparent without it; re-extending
    the glass, SWP_FRAMECHANGED and resetting DefaultBackgroundColor stayed white). Hiding and
    showing the window after dropping the region made it transparent. Only when a region was
    really dropped, so the Orb's own resizes do not flicker."""
    region = PS1[PS1.index("void ApplyRegion()"):PS1.index("// Own drag loop")]
    orb = region[region.index("if (IsOrbMode()) {"):region.index("int round =")]
    assert "if (!hasRegion) return;" in orb
    drop = orb.index("SetWindowRgn(hwnd, IntPtr.Zero, true);")
    assert orb.index("hasRegion = false;") < drop
    assert orb.index("if (IsWindowVisible(hwnd)) { ShowWindow(hwnd, 0); ShowWindow(hwnd, 4); }") > drop
    classic = region[region.index("int round ="):]
    assert "hasRegion = true;" in classic
    assert 'static extern bool IsWindowVisible(IntPtr h);' in PS1


def test_windows_keeps_the_cs0675_fix_and_compiles_with_warnings_as_errors():
    assert "(((ushort)GetAsyncKeyState(1) | (ushort)GetAsyncKeyState(2) | (ushort)GetAsyncKeyState(4)) & 0x8000)" in PS1
    assert "-WarningAction Stop -TypeDefinition" in PS1
    assert 'if ($CompileOnly) { Write-Output "Voice Pill C# compiled"; exit 0 }' in PS1


def test_the_page_draws_every_orb_shape_edge_to_edge():
    """What lets the window be the shape: the strip's background and the panels fill it."""
    assert re.search(r"\.top::before \{\s*position: absolute; content: \"\"; inset: 0;", CSS)
    assert re.search(r"\.orb-panel \{\s*position: absolute; z-index: 2; top: [^;]+; right: 0; left: 0; bottom: 0;", CSS)


def test_no_dead_mini_or_region_code_is_left():
    mac = (ROOT / "patches/voice_pill_mac.py").read_text(encoding="utf-8")
    pill_css = (ROOT / "ui/pill/pill.css").read_text(encoding="utf-8")
    app = (ROOT / "ui/pill/app.js").read_text(encoding="utf-8")
    for text in (PS1, mac):
        assert "MINI_SIZE" not in text and '"mini"' not in text
    assert "orbRegion" not in PS1 and "orbRegion" not in app
    assert "data-mode=mini" not in pill_css and "data-conceal" not in pill_css
    assert "miniPointer" not in app


def test_the_dictation_bubble_has_the_same_size_on_the_page_and_in_the_host():
    """Dictation's look A in the Orb (Robert, 2026-12-03): a bubble beside the Orb, its own shape."""
    m = re.search(r"dictation (\d+) x (\d+)", CSS)
    assert m, "orb-pill.css states no dictation size"
    assert (int(m.group(1)), int(m.group(2))) == (ps1_const("ORB_OPEN_WIDTH"), ps1_const("ORB_DICTATION_H"))
    assert f"--orb-dictation: {m.group(2)}px" in CSS
    assert 'orbSurface == "dictation"' in PS1

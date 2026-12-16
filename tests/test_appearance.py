from dex.ui import appearance


class Root:
    def __init__(self, rgb):
        self.rgb = rgb

    def cget(self, key):
        assert key == "background"
        return "background"

    def winfo_rgb(self, color):
        return self.rgb


def test_windows_appearance_priority(monkeypatch):
    monkeypatch.setattr(appearance.sys, "platform", "win32")
    monkeypatch.setattr(appearance, "_windows_contrast", lambda: True)
    monkeypatch.setattr(appearance, "_windows_dark", lambda: False)
    assert appearance.detect_appearance(Root((0, 0, 0))) == "contrast"
    monkeypatch.setattr(appearance, "_windows_contrast", lambda: False)
    monkeypatch.setattr(appearance, "_windows_dark", lambda: True)
    assert appearance.detect_appearance(Root((65535, 65535, 65535))) == "dark"


def test_linux_override_and_tk_fallback(monkeypatch):
    monkeypatch.setattr(appearance.sys, "platform", "linux")
    monkeypatch.setenv("GTK_THEME", "Adwaita:dark")
    assert appearance.detect_appearance(Root((65535, 65535, 65535))) == "dark"
    monkeypatch.delenv("GTK_THEME")
    assert appearance.detect_appearance(Root((0, 0, 0))) == "dark"
    assert appearance.detect_appearance(Root((65535, 65535, 65535))) == "light"


def test_system_contrast_colors(monkeypatch):
    monkeypatch.setattr(appearance.sys, "platform", "win32")

    class User32:
        def GetSysColor(self, index):
            return 0x332211

    class Windll:
        user32 = User32()

    monkeypatch.setattr(appearance.ctypes, "windll", Windll(), raising=False)
    colors = appearance.contrast_colors(Root((0, 0, 0)))
    assert set(colors) == {
        "bg",
        "fg",
        "accent",
        "selected_fg",
        "selected",
        "muted",
        "panel",
        "border",
    }
    assert all(color == "#112233" for color in colors.values())

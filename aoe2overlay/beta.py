"""Beta build: runs next to the normal overlay (own settings folder, own hotkeys, own tray icon)
so both can be compared in the same game. Beta features: play habits of known players (habits.py)."""

BETA = True
LABEL = "β"
APP_SUFFIX = "Beta"
# the normal overlay keeps F9 / Shift+F9 / Ctrl+F9
HOTKEYS = {"hotkey_toggle": "alt+F9", "hotkey_mode": "alt+shift+F9", "hotkey_lock": "alt+ctrl+F9"}

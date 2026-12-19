"""Shared colors for the floating window and material library."""

from string import Template


BACKGROUND = "#121316"
SURFACE = "#18191D"
LINE = "#222328"
SELECTED = "#292B31"
FOCUS = "#686C75"
TEXT = "#EDEDEF"
MUTED = "#8A8F98"


def style(source: str) -> str:
    return Template(source).substitute(background=BACKGROUND, surface=SURFACE, line=LINE,
                                       selected=SELECTED, focus=FOCUS, text=TEXT, muted=MUTED)


MENU_STYLE = style("""
QMenu { color: $text; background: $surface; border: 1px solid $line; padding: 4px; }
QMenu::item { padding: 5px 14px; border-radius: 4px; }
QMenu::item:selected { background: $selected; }
QMenu::item:disabled { color: $muted; }
QMenu::separator { height: 1px; background: $line; margin: 4px; }
""")

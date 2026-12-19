"""Palettes for the shared HMI catalog."""
from dataclasses import dataclass
from types import MappingProxyType


DEFAULT_THEME = "dark_hmi"


@dataclass(frozen=True)
class AssetTheme:
    name: str
    card: str
    edge: str
    primary: str
    secondary: str
    divider: str
    clock: str
    header: str
    header_text: str
    look: str
    preview: str
    button_shade: int = 100


THEMES = MappingProxyType({
    "dark_hmi": AssetTheme("深色工业", "#131E2D", "#2A3B50", "#E4EDF6", "#8DA2B8",
                           "#1F2C3D", "#38BDF8", "#0E1826", "#E4EDF6", "machined", "#0B1420"),
    "light_clean": AssetTheme("浅色商务", "#FFFFFF", "#B9C8D8", "#14283F", "#425C75",
                              "#C6D4E3", "#223E5D", "#E0EDF9", "#132F4B", "flat", "#DCE6F0"),
    "industrial_black": AssetTheme("工业黑", "#181B1D", "#575B5F", "#FFFFFF", "#CBD0D2",
                                   "#645C49", "#FFD773", "#101213", "#F9F3E4", "machined", "#08090B", 128),
    "tech_blue": AssetTheme("科技蓝", "#173962", "#4799C4", "#ECFAFF", "#9ED8F4",
                            "#3D83B3", "#93F4FF", "#0B244B", "#E8FAFF", "glass", "#11294B"),
})


def get_theme(theme):
    if not isinstance(theme, str) or theme not in THEMES:
        raise ValueError("素材主题无效。")
    return THEMES[theme]

"""Shared, editor-independent HMI role cues."""
import re
import unicodedata


MODE_FAMILIES = (
    frozenset({"自动", "手动", "半自动", "auto", "automatic", "manual", "semiauto", "semiautomatic"}),
    frozenset({"本地", "远程", "local", "remote"}),
)
NUMERIC_VALUE = re.compile(r"[+−-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")
UNIT = re.compile(r"(?:%|°[CF]?|℃|℉|[A-Za-zµμ]+(?:[²³0-9]+)?(?:/[A-Za-z]+)?)")


def mode_label(text):
    text = re.sub(r"[\s_-]+", "", unicodedata.normalize("NFKC", text).casefold())
    return re.sub(r"^mode|mode$|模式", "", text)


def mode_family(text):
    label = mode_label(text)
    return next((index for index, family in enumerate(MODE_FAMILIES) if label in family), None)

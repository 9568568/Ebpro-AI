"""Syntax shared by PLC tag tables and editor property dialogs."""
import re


_IDENTIFIER = r'(?:[^\W\d]\w*|"[^"\r\n\x00-\x1f]+")'
_SEGMENT = _IDENTIFIER + r'(?:\[-?\d+(?:,-?\d+)*\])*'
_SYMBOL = re.compile(_SEGMENT + r'(?:\.' + _SEGMENT + r')*')


def is_symbolic_address(value):
    """Keep spelling and case intact for the configured PLC driver."""
    return isinstance(value, str) and 0 < len(value) <= 512 and bool(_SYMBOL.fullmatch(value.removeprefix("VAR://")))

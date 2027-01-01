"""Only the older PLY-based parser needs pre-generated parse tables."""

from PyInstaller.utils.hooks import is_module_satisfies

hiddenimports = (
    ["pycparser.lextab", "pycparser.yacctab"]
    if is_module_satisfies("pycparser<3")
    else []
)

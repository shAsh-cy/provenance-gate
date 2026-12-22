"""Subset the self-hosted fonts of the web app and give every Redaction grade one set of widths.

Responsibility: read the pinned fontsource packages in ``node_modules``, keep
the characters the interface uses, copy grade 0's advance widths and kerning
into the degraded grades, and write ``src/fonts/*.woff2`` with the licence
texts. With equal widths a line keeps its breaks when its grade changes, and a
degraded word sits exactly over the same word in grade 0. None of the three
licences (SIL OFL 1.1) names a Reserved Font Name, so a modified copy may keep
the name. It must not run during the build: the output is committed.

Run from ``web/``:

    uvx --from 'fonttools[woff]==4.69.1' python scripts/subset_fonts.py
"""

import shutil
import sys
from pathlib import Path

from fontTools import subset
from fontTools.ttLib import TTFont

WEB = Path(__file__).resolve().parent.parent
MODULES = WEB / "node_modules"
OUT = WEB / "src" / "fonts"
LICENSES = WEB / "public" / "licenses"
BUDGET = 140 * 1024
GRADES = ("", "-10", "-20", "-35", "-50", "-70")
# Printable ASCII, then: no-break space, pound, times, curly quotes, en dash, ellipsis, euro, minus.
UNICODES = [
    *range(0x20, 0x7F),
    0xA0,
    0xA3,
    0xD7,
    0x2013,
    0x2018,
    0x2019,
    0x201C,
    0x201D,
    0x2026,
    0x20AC,
    0x2212,
]


def load(path: Path, features: tuple[str, ...] = ("kern", "tnum")) -> TTFont:
    """One font, reduced to ``UNICODES`` and the named layout features."""
    options = subset.Options()
    options.layout_features = list(features)
    options.hinting = False
    options.notdef_outline = True
    options.name_IDs = [0, 1, 2, 4, 13, 14]
    font = subset.load_font(str(path), options)
    cutter = subset.Subsetter(options)
    cutter.populate(unicodes=UNICODES)
    cutter.subset(font)
    return font


def match_widths(font: TTFont, reference: TTFont) -> None:
    """Give ``font`` the advances and kerning of ``reference``, each glyph kept centred."""
    if font.getGlyphOrder() != reference.getGlyphOrder():
        sys.exit("subset_fonts: the Redaction grades no longer share a glyph order")
    glyphs = font["glyf"]
    for name, (width, _) in reference["hmtx"].metrics.items():
        glyph = glyphs[name]
        shift = round((width - font["hmtx"][name][0]) / 2)
        if glyph.isComposite():
            continue  # its parts have been moved already
        if glyph.numberOfContours > 0:
            glyph.coordinates.translate((shift, 0))
            glyph.recalcBounds(glyphs)
        font["hmtx"][name] = (width, getattr(glyph, "xMin", 0) if glyph.numberOfContours else 0)
    for name, (width, _) in reference["hmtx"].metrics.items():
        glyph = glyphs[name]
        if glyph.isComposite():
            glyph.recalcBounds(glyphs)
            font["hmtx"][name] = (width, glyph.xMin)
    for table in ("GPOS", "GDEF"):
        if table in reference:
            font[table] = reference[table]
        elif table in font:
            del font[table]


def save(font: TTFont, name: str) -> int:
    font.flavor = "woff2"
    path = OUT / f"{name}.woff2"
    font.save(path)
    size = path.stat().st_size
    print(f"{name}: {size / 1024:.1f} KB")
    return size


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    LICENSES.mkdir(parents=True, exist_ok=True)
    total = 0
    grade_0 = load(
        MODULES / "@fontsource/redaction/files/redaction-latin-400-normal.woff2", ("kern",)
    )
    for grade in GRADES:
        source = (
            MODULES / f"@fontsource/redaction{grade}/files/redaction{grade}-latin-400-normal.woff2"
        )
        font = load(source, ("kern",))
        if grade:
            match_widths(font, grade_0)
        total += save(font, f"redaction{grade}")
    franklin = MODULES / "@fontsource-variable/libre-franklin"
    courier = MODULES / "@fontsource/courier-prime"
    total += save(load(franklin / "files/libre-franklin-latin-wght-normal.woff2"), "libre-franklin")
    total += save(load(courier / "files/courier-prime-latin-400-normal.woff2"), "courier-prime")
    for name, package in (
        ("redaction", MODULES / "@fontsource/redaction"),
        ("libre-franklin", franklin),
        ("courier-prime", courier),
    ):
        shutil.copyfile(package / "LICENSE", LICENSES / f"{name}.txt")
    print(f"all fonts: {total / 1024:.1f} KB of {BUDGET // 1024} KB")
    if total > BUDGET:
        sys.exit("subset_fonts: over budget; keep fewer characters")


if __name__ == "__main__":
    main()

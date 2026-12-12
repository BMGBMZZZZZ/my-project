"""Build the current PDF from the V0.3 register using the prior review layout."""
from pathlib import Path

from pypdf import PdfReader

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SOURCE = ROOT / "docs/TR4-PF后续完整任务计划-v0.3.md"
LAYOUT = HERE.parent / "tr4_remaining_20261211/print_review.py"
PDF = HERE / "TR4-PF结项评审稿-技术续核.pdf"

# The original standalone builder derives its paths from __file__ and used a
# hard-coded data assertion for the prior edition. Preserve that edition.
body = LAYOUT.read_text(encoding="utf-8")
body = body.replace("TR4-PF结项评审稿-剩余工况续核.pdf", PDF.name, 1)
font_cleanup = ".replace('−','-')"
if body.count(font_cleanup) != 1:
    raise ValueError("Unexpected character cleanup in the review layout")
body = body.replace(font_cleanup, font_cleanup + ".replace('₀','0').replace('₁','1').replace('₂','2')")
old_check = "assert all(s in content for s in ('主接线优先','613.32','5.445','467.94','2.09','热稳定','结项后事项'))"
if body.count(old_check) != 1:
    raise ValueError("Unexpected original review layout")
body = body.replace(old_check, "")
exec(compile(body, str(LAYOUT), "exec"), {"__file__": str(HERE / LAYOUT.name)})

register = SOURCE.read_text(encoding="utf-8")
content = "".join(page.extract_text() for page in PdfReader(PDF).pages)
for value in ("主接线优先", "5.445", "20.825", "467.94", "604.788", "热稳定", "结项后事项"):
    if value not in register or value not in content:
        raise ValueError(f"Missing from current register or PDF: {value}")

if "3I0 CT" not in content:
    raise ValueError("The printed CT notation did not survive font encoding")

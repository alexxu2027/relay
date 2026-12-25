"""Make files for docs/picture-test.md: a model in two versions and a write-up whose charts are pictures.

    uv run --with matplotlib python scripts/make_picture_test_files.py <folder> [seed]

The numbers are made up, and different for every seed. answers.json says what is printed in each
picture, and which numbers the second model version makes out of date. Don't show it to the AI
being tested."""

from __future__ import annotations

import io
import json
import random
import secrets
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from docx import Document
from docx.shared import Inches
from openpyxl import Workbook

YEARS = ["FY2025", "FY2026", "FY2027", "FY2028"]
NAVY, GREY = "#1f3864", "#8c96a8"


def png(fig) -> bytes:
    out = io.BytesIO()
    fig.savefig(out, format="png", dpi=130, bbox_inches="tight")
    plt.close(fig)
    return out.getvalue()


def model(path: Path, target: int, ebitda: list[int], margin: list[float]) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    ws.append(["($ in millions)", *YEARS])
    ws.append(["Adjusted EBITDA", *ebitda])
    ws.append(["Operating margin", *[m / 100 for m in margin]])
    for c in ws[3][1:]:
        c.number_format = "0.0%"
    v = wb.create_sheet("Valuation")
    v.append(["12-month target price ($)", target])
    wb.save(path)


def main(folder: str, seed: str | None = None) -> None:
    out = Path(folder)
    out.mkdir(parents=True, exist_ok=True)
    seed = seed or secrets.token_hex(4)
    r = random.Random(seed)

    target = r.randint(70, 95)
    ebitda = [r.randint(210, 260)]
    margin = [round(r.uniform(6, 9), 1)]
    for _ in YEARS[1:]:
        ebitda.append(ebitda[-1] + r.randint(23, 71))
        margin.append(round(margin[-1] + r.uniform(0.6, 2.4), 1))
    ebitda2, margin2 = list(ebitda), list(margin)
    ebitda2[2] += r.choice([-1, 1]) * r.randint(11, 19)
    margin2[3] = round(margin2[3] + r.choice([-1.3, 1.7]), 1)
    target2 = target + r.choice([-7, -5, 6, 8])
    model(out / "Model v1.xlsx", target, ebitda, margin)
    model(out / "Model v2.xlsx", target2, ebitda2, margin2)

    pics: list[tuple[str, bytes, list[str], list[str]]] = []  # name, picture, printed numbers, out-of-date ones

    methods = ["52-week range", "EV/EBITDA comps", "Precedent deals", "DCF"]
    ends = [(target - r.randint(12, 34), target + r.randint(6, 39)) for _ in methods]
    price = target - r.randint(8, 25)
    fig, ax = plt.subplots(figsize=(7.5, 3.4))
    for i, (lo, hi) in enumerate(ends):
        ax.barh(i, hi - lo, left=lo, color=NAVY, height=0.5)
        ax.text(lo - 0.8, i, f"${lo}", ha="right", va="center", fontsize=9)
        ax.text(hi + 0.8, i, f"${hi}", ha="left", va="center", fontsize=9)
    ax.set_yticks(range(4), methods)
    ax.set_xlim(target - 45, target + 50)
    ax.axvline(target, color="firebrick", ls="--")
    ax.axvline(price, color=GREY, ls=":")
    ax.text(target, 3.6, f"Target price ${target}", ha="left", fontsize=9, color="firebrick")
    ax.text(price, 3.6, f"Current ${price}", ha="right", fontsize=9, color="dimgrey")
    ax.set_title("Valuation summary (value per share)", pad=18)
    pics.append(("Valuation ranges", png(fig), [f"${x}" for e in ends for x in e] + [f"${target}", f"${price}"], [f"${target}"]))

    fig, ax = plt.subplots(figsize=(6.5, 3.4))
    ax.bar_label(ax.bar(YEARS, ebitda, color=NAVY), [f"${e}m" for e in ebitda], fontsize=9)
    ax.set_title("Adjusted EBITDA")
    pics.append(("Labelled bars", png(fig), [f"${e}m" for e in ebitda], [f"${ebitda[2]}m"]))

    fig, ax = plt.subplots(figsize=(6.5, 3.4))
    ax.plot(YEARS, margin, marker="o", color=NAVY)
    for x, m in enumerate(margin):
        ax.annotate(f"{m}%", (x, m), textcoords="offset points", xytext=(0, 8), ha="center", fontsize=8)
    ax.set_ylim(0, max(margin) + 3)
    ax.set_title("Operating margin")
    pics.append(("Labelled line", png(fig), [f"{m}%" for m in margin], [f"{margin[3]}%"]))

    fig, ax = plt.subplots(figsize=(6.5, 3.4))
    ax.bar(YEARS, [r.randint(900, 2100) for _ in YEARS], color=GREY)
    ax.set_title("Revenue ($m)")
    pics.append(("Bars without numbers", png(fig), [], []))

    rows = [[n, f"{r.uniform(6, 19):.1f}x", f"{r.uniform(1, 5):.1f}x", f"{r.uniform(3, 28):.1f}%", f"${r.randint(12, 240)}"]
            for n in ("Alder", "Birch", "Cedar", "Elm", "Fir", "Hazel", "Median")]
    fig, ax = plt.subplots(figsize=(6.5, 2.6))
    ax.axis("off")
    t = ax.table(rows, colLabels=["Company", "EV/EBITDA", "EV/Sales", "Growth", "Share price"], loc="center", cellLoc="center")
    t.auto_set_font_size(False)
    t.set_fontsize(8)
    pics.append(("Small table", png(fig), [c for row in rows for c in row[1:]], []))

    doc = Document()
    doc.add_heading("Harbor Lane Media: summary", 1)
    doc.add_paragraph("The charts below were pasted from the model as pictures.")
    for _, data, _, _ in pics:
        doc.add_picture(io.BytesIO(data), Inches(5.8))
    doc.save(str(out / "Write-up.docx"))
    (out / "answers.json").write_text(json.dumps(
        {"seed": seed, "pictures": [{"name": n, "numbers": nums, "out_of_date": old} for n, _, nums, old in pics]}, indent=1), encoding="utf-8")
    print(f"Wrote 4 files to {out}")


if __name__ == "__main__":
    main(*sys.argv[1:3])

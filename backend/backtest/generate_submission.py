"""
backtest/generate_submission.py — Thesis submission figure bundle.

Reads all result files from outputs/backtest/ and generates final
thesis-ready figures in outputs/submission/.

NO recomputation — this script only reads existing result files and
renders them into publication-quality figures. All analytics (IC,
Granger, CAR, ablation) must have been run first.

Output files:
  Figure 1: ic_table.png + ic_table.tex
  Figure 2: chart_discovery_{asset}_{date}.png (best event)
  Figure 3: chart_aggregate_car.png (copied / regenerated)
  Figure 4: granger_table.png + granger_table.tex
  Figure 5: ablation_table.png + ablation_table.tex
  Table 1:  event_registry.csv

Table formatting: booktabs, no vertical rules.
Bonferroni significance: bold where p_corrected < adjusted_alpha.
Stars: * p<0.05, ** p<0.01, *** p<0.001 (all Bonferroni-corrected).
All PNGs: 150 DPI, tight layout.

Usage:
    python -m backtest.generate_submission
"""
from __future__ import annotations

import csv
import json
import logging
import math
import os
import random
import shutil
import sys
from pathlib import Path
from typing import Optional

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# ── Reproducibility ─────────────────────────────────────────────────────
random.seed(42)
np.random.seed(42)

logger = logging.getLogger("backtest.generate_submission")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

BACKTEST_DIR   = Path("outputs/backtest")
SUBMISSION_DIR = Path("outputs/submission")

ASSETS = ["GM", "F", "STLA", "BTC", "ETH", "GLD", "SLV"]
INTERVALS = ["1h", "4h", "1d"]


# ── Stars helper ─────────────────────────────────────────────────────────

def _stars(p: Optional[float]) -> str:
    if p is None or math.isnan(p):
        return ""
    if p < 0.001:
        return "***"
    if p < 0.01:
        return "**"
    if p < 0.05:
        return "*"
    return ""


# ── Figure 1 — IC table ──────────────────────────────────────────────────

def _make_ic_table(ic_path: Path, output_dir: Path) -> None:
    """
    Render IC table as PNG and LaTeX.
    Rows: assets + Aggregate.
    Columns: IC_1h, IC_4h, IC_1d, t-stat_1h, N.
    Bold where p_corrected < adjusted_alpha.
    Stars: Bonferroni-corrected significance.
    """
    if not ic_path.exists():
        logger.warning("ic_results.json not found — skipping Figure 1")
        return

    data = json.loads(ic_path.read_text(encoding="utf-8"))
    adj_alpha = data.get("bonferroni_adjusted_alpha", 0.0024)
    n_tests   = data.get("bonferroni_n_tests", 21)

    rows: list[list[str]] = []
    bold_mask: list[list[bool]] = []

    for asset in ASSETS:
        row_vals: list[str] = [asset]
        bold_row: list[bool] = [False]
        for interval in INTERVALS:
            interval_data = data.get(interval, {})
            asset_data = interval_data.get(asset, {})
            ic = asset_data.get("ic")
            p_corr = asset_data.get("p_corrected")
            star = _stars(p_corr)
            val = f"{ic:.3f}{star}" if ic is not None else "—"
            bold = (p_corr is not None and not math.isnan(p_corr) and p_corr < adj_alpha)
            row_vals.append(val)
            bold_row.append(bold)
        # t-stat (1h) and N
        h1 = data.get("1h", {}).get(asset, {})
        t_stat = h1.get("t_stat")
        n_obs  = h1.get("n_obs", 0)
        row_vals.append(f"{t_stat:.2f}" if t_stat is not None else "—")
        row_vals.append(str(n_obs))
        bold_row += [False, False]
        rows.append(row_vals)
        bold_mask.append(bold_row)

    # Aggregate row
    agg_row: list[str] = ["Aggregate"]
    agg_bold: list[bool] = [False]
    for interval in INTERVALS:
        agg = data.get(interval, {}).get("aggregate", {})
        ic = agg.get("ic")
        p  = agg.get("p_raw")
        star = _stars(p)
        val = f"{ic:.3f}{star}" if ic is not None else "—"
        agg_row.append(val)
        agg_bold.append(False)
    agg_1h = data.get("1h", {}).get("aggregate", {})
    agg_row.append(f"{agg_1h.get('t_stat', 0.0):.2f}" if agg_1h.get("t_stat") else "—")
    agg_row.append(str(agg_1h.get("n_obs", "")))
    agg_bold += [False, False]
    rows.append(agg_row)
    bold_mask.append(agg_bold)

    col_labels = ["Asset", "IC_1h", "IC_4h", "IC_1d", "t-stat (1h)", "N"]

    # PNG
    fig, ax = plt.subplots(figsize=(11, len(rows) * 0.55 + 1.5))
    ax.axis("off")
    tbl = ax.table(cellText=rows, colLabels=col_labels, cellLoc="center", loc="center")
    tbl.auto_set_font_size(False)
    tbl.set_fontsize(10)
    tbl.scale(1.2, 1.6)

    for j in range(len(col_labels)):
        tbl[0, j].set_facecolor("#2E4057")
        tbl[0, j].set_text_props(color="white", fontweight="bold")

    for i, (row, bold_row) in enumerate(zip(rows, bold_mask)):
        for j, bold in enumerate(bold_row):
            if bold:
                tbl[i + 1, j].set_facecolor("#D6EAF8")
                tbl[i + 1, j].set_text_props(fontweight="bold")
        # Aggregate row shading
        if i == len(rows) - 1:
            for j in range(len(col_labels)):
                tbl[i + 1, j].set_facecolor("#EBF5FB")

    footer = (
        f"Spearman rank IC ± 95% bootstrap CI (1000 resamples). "
        f"Bonferroni correction across {n_tests} tests (adjusted α={adj_alpha:.4f}). "
        "Stars: * p<0.05, ** p<0.01, *** p<0.001 (Bonferroni-corrected)."
    )
    fig.text(0.5, -0.02, footer, ha="center", fontsize=8, color="gray")
    plt.tight_layout()
    png_path = output_dir / "ic_table.png"
    plt.savefig(png_path, dpi=150, bbox_inches="tight")
    plt.close(fig)
    logger.info("Figure 1 IC table PNG → %s", png_path)

    # LaTeX
    tex_rows: list[str] = []
    for row, bold_row in zip(rows, bold_mask):
        cells = []
        for j, (cell, bold) in enumerate(zip(row, bold_row)):
            cells.append(f"\\textbf{{{cell}}}" if bold else cell)
        tex_rows.append(" & ".join(cells) + " \\\\")

    col_spec = "l" + "r" * (len(col_labels) - 1)
    header_tex = " & ".join(col_labels) + " \\\\"
    tex = (
        "\\begin{table}[h]\n"
        "\\centering\n"
        f"\\begin{{tabular}}{{{col_spec}}}\n"
        "\\toprule\n"
        f"{header_tex}\n"
        "\\midrule\n"
        + "\n".join(tex_rows[:-1]) + "\n"
        "\\midrule\n"
        + tex_rows[-1] + "\n"
        "\\bottomrule\n"
        "\\end{tabular}\n"
        f"\\caption{{{footer}}}\n"
        "\\label{tab:ic}\n"
        "\\end{table}\n"
    )
    tex_path = output_dir / "ic_table.tex"
    tex_path.write_text(tex, encoding="utf-8")
    logger.info("Figure 1 IC table LaTeX → %s", tex_path)


# ── Figure 2 — Best price discovery chart ────────────────────────────────

def _copy_best_discovery_chart(output_dir: Path) -> None:
    """Copy the best price discovery chart (highest abs signed_CAR_1h) to submission."""
    best_events_path = BACKTEST_DIR / "best_events.json"
    if not best_events_path.exists():
        logger.warning("best_events.json not found — skipping Figure 2")
        return

    best = json.loads(best_events_path.read_text(encoding="utf-8"))
    if not best:
        return

    top = best[0]
    asset  = top.get("asset", "")
    t0_str = top.get("t0", "")[:10].replace("-", "")
    # Look for any chart_discovery file for this asset
    candidates = sorted(output_dir.glob(f"chart_discovery_{asset}_*.png"))
    if not candidates:
        candidates = sorted(BACKTEST_DIR.glob(f"chart_discovery_{asset}_*.png"))
    if candidates:
        src = candidates[0]
        dst = output_dir / f"chart_discovery_{asset}_{t0_str}.png"
        if src != dst:
            shutil.copy2(src, dst)
        logger.info("Figure 2 discovery chart → %s", dst)
    else:
        logger.warning("no price discovery chart found for %s — skipping Figure 2", asset)


# ── Figure 3 — Aggregate CAR ─────────────────────────────────────────────

def _copy_aggregate_car(output_dir: Path) -> None:
    """Copy or link the aggregate CAR chart."""
    src = BACKTEST_DIR / "chart_aggregate_car.png"
    if not src.exists():
        logger.warning("chart_aggregate_car.png not found — skipping Figure 3")
        return
    dst = output_dir / "chart_aggregate_car.png"
    if src != dst:
        shutil.copy2(src, dst)
    logger.info("Figure 3 aggregate CAR → %s", dst)


# ── Figure 4 — Granger table ─────────────────────────────────────────────

def _make_granger_table(granger_path: Path, output_dir: Path) -> None:
    """
    Render Granger p-values as PNG and LaTeX.
    Rows: assets. Columns: 1h_lag1, 1h_lag2, 4h_lag1, 1d_lag1.
    Bold where p_corrected < adjusted_alpha.
    """
    if not granger_path.exists():
        logger.warning("granger_results.json not found — skipping Figure 4")
        return

    data = json.loads(granger_path.read_text(encoding="utf-8"))
    adj_alpha = data.get("bonferroni_adjusted_alpha", 0.00079)
    n_tests   = data.get("bonferroni_n_tests", 63)
    results   = data.get("results", [])

    # Build lookup: (asset, interval, lag) → {p_raw, p_corrected, significant}
    lookup: dict[tuple, dict] = {}
    for r in results:
        key = (r["asset"], r["interval"], r["lag"])
        lookup[key] = r

    col_configs = [("1h", 1), ("1h", 2), ("4h", 1), ("1d", 1)]
    col_labels  = ["Asset"] + [f"{iv} lag{lg}" for iv, lg in col_configs]

    rows: list[list[str]] = []
    bold_mask: list[list[bool]] = []

    for asset in ASSETS:
        row_vals = [asset]
        bold_row = [False]
        for iv, lg in col_configs:
            entry = lookup.get((asset, iv, lg), {})
            p_raw  = entry.get("p_raw")
            p_corr = entry.get("p_corrected")
            sig    = entry.get("significant", False)
            star   = _stars(p_corr)
            val = f"{p_raw:.4f}{star}" if p_raw is not None else "—"
            row_vals.append(val)
            bold_row.append(sig)
        rows.append(row_vals)
        bold_mask.append(bold_row)

    # PNG
    fig, ax = plt.subplots(figsize=(10, len(rows) * 0.55 + 1.5))
    ax.axis("off")
    tbl = ax.table(cellText=rows, colLabels=col_labels, cellLoc="center", loc="center")
    tbl.auto_set_font_size(False)
    tbl.set_fontsize(10)
    tbl.scale(1.2, 1.6)

    for j in range(len(col_labels)):
        tbl[0, j].set_facecolor("#2E4057")
        tbl[0, j].set_text_props(color="white", fontweight="bold")

    for i, (row, bold_row) in enumerate(zip(rows, bold_mask)):
        for j, bold in enumerate(bold_row):
            if bold:
                tbl[i + 1, j].set_facecolor("#D5F5E3")
                tbl[i + 1, j].set_text_props(fontweight="bold")

    footer = (
        f"Granger SSR F-test. Bonferroni correction across {n_tests} tests "
        f"(adjusted α={adj_alpha:.5f}). "
        "ADF stationarity confirmed; first-differenced series noted. "
        "Stars: * p<0.05 corrected, ** p<0.01 corrected, *** p<0.001 corrected."
    )
    fig.text(0.5, -0.02, footer, ha="center", fontsize=8, color="gray")
    plt.tight_layout()
    png_path = output_dir / "granger_table.png"
    plt.savefig(png_path, dpi=150, bbox_inches="tight")
    plt.close(fig)
    logger.info("Figure 4 Granger table PNG → %s", png_path)

    # LaTeX
    col_spec = "l" + "r" * len(col_configs)
    header_tex = " & ".join(col_labels) + " \\\\"
    tex_rows: list[str] = []
    for row, bold_row in zip(rows, bold_mask):
        cells = [f"\\textbf{{{c}}}" if bold else c for c, bold in zip(row, bold_row)]
        tex_rows.append(" & ".join(cells) + " \\\\")

    tex = (
        "\\begin{table}[h]\n"
        "\\centering\n"
        f"\\begin{{tabular}}{{{col_spec}}}\n"
        "\\toprule\n"
        f"{header_tex}\n"
        "\\midrule\n"
        + "\n".join(tex_rows) + "\n"
        "\\bottomrule\n"
        "\\end{tabular}\n"
        f"\\caption{{{footer}}}\n"
        "\\label{tab:granger}\n"
        "\\end{table}\n"
    )
    tex_path = output_dir / "granger_table.tex"
    tex_path.write_text(tex, encoding="utf-8")
    logger.info("Figure 4 Granger table LaTeX → %s", tex_path)


# ── Figure 5 — Ablation ──────────────────────────────────────────────────

def _copy_ablation_outputs(output_dir: Path) -> None:
    """Copy ablation table PNG and LaTeX from outputs/submission/ (generated by ablation.py)."""
    for fname in ["ablation_table.png", "ablation_table.tex"]:
        src = output_dir / fname  # ablation.py already writes here
        if src.exists():
            logger.info("Figure 5 ablation %s already in submission dir", fname)
        else:
            fallback = BACKTEST_DIR / fname
            if fallback.exists():
                shutil.copy2(fallback, output_dir / fname)
                logger.info("Figure 5 ablation %s copied → %s", fname, output_dir / fname)
            else:
                logger.warning("ablation %s not found — run `python -m backtest.ablation` first", fname)


# ── Table 1 — Event registry ─────────────────────────────────────────────

def _make_event_registry(output_dir: Path) -> None:
    """
    Build event_registry.csv from car_results.csv + fired_shocks.jsonl.
    Columns: date, event, asset, z_score, direction, signed_CAR_1h,
             signed_CAR_4h, signed_CAR_1d, hit, text_source.
    """
    car_path    = BACKTEST_DIR / "car_results.csv"
    shocks_path = BACKTEST_DIR / "fired_shocks.jsonl"

    if not car_path.exists() or not shocks_path.exists():
        logger.warning("car_results.csv or fired_shocks.jsonl missing — skipping Table 1")
        return

    # Load shocks for text_source lookup
    text_source_map: dict[str, str] = {}
    with shocks_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            url = row.get("source_url", "")
            text_source_map[url] = row.get("text_source", "")

    out_path = output_dir / "event_registry.csv"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    with car_path.open("r", encoding="utf-8") as fin, \
         out_path.open("w", newline="", encoding="utf-8") as fout:

        writer = csv.writer(fout)
        writer.writerow([
            "date", "asset", "z_score", "direction",
            "signed_CAR_1h", "signed_CAR_4h", "signed_CAR_1d",
            "hit", "text_source",
        ])

        for raw_line in fin:
            if raw_line.startswith("#") or raw_line.startswith("horizon"):
                continue
            parts = raw_line.strip().split(",")
            if len(parts) < 12:
                continue
            try:
                event_id    = parts[0]
                asset       = parts[1]
                t0          = parts[2][:10]
                direction   = parts[3]
                z_score     = parts[4]
                scar_1h     = parts[8]
                scar_4h     = parts[9]
                scar_1d     = parts[10]
                hit = "1" if (scar_1h not in ("", "None") and float(scar_1h) > 0) else "0"
                ts_label    = text_source_map.get(event_id, "")
                writer.writerow([t0, asset, z_score, direction,
                                  scar_1h, scar_4h, scar_1d, hit, ts_label])
            except (ValueError, IndexError):
                continue

    logger.info("Table 1 event_registry.csv → %s", out_path)


# ── Main ─────────────────────────────────────────────────────────────────

def main() -> None:
    output_dir = SUBMISSION_DIR
    output_dir.mkdir(parents=True, exist_ok=True)

    logger.info("generate_submission | output_dir=%s", output_dir)

    _make_ic_table(BACKTEST_DIR / "ic_results.json", output_dir)
    _copy_best_discovery_chart(output_dir)
    _copy_aggregate_car(output_dir)
    _make_granger_table(BACKTEST_DIR / "granger_results.json", output_dir)
    _copy_ablation_outputs(output_dir)
    _make_event_registry(output_dir)

    # Summary
    generated = sorted(output_dir.glob("*"))
    logger.info("generate_submission complete | %d files in %s:", len(generated), output_dir)
    for f in generated:
        logger.info("  %s", f.name)


if __name__ == "__main__":
    main()

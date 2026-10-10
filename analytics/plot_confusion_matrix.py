"""Draw the held-out test confusion matrices recorded by evaluate_test.py.

Reads only evidence/test-evaluation.json: no data, labels or model are loaded, so
the figure can be redrawn on any machine. Two panels show the same 88,581 test
transactions under the two alert rules the evaluation recorded: the review budget
(top 1% by score, the rule the workspace uses) and a fixed 0.5 threshold.

Cell shading is the share of each actual class (each row sums to 100%), because
legitimate transactions outnumber fraud about 28 to 1 and shading by raw count
would leave every cell but one blank. Each cell prints its count and row share.
"""

import argparse
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.colors import LinearSegmentedColormap

ROOT = Path(__file__).resolve().parents[1]

# One-hue sequential ramp, light to dark (blue 100 to 700).
RAMP = ["#cde2fb", "#9ec5f4", "#6da7ec", "#3987e5", "#256abf", "#184f95", "#0d366b"]
INK, MUTED, SURFACE = "#1f2328", "#59636e", "#ffffff"

PANELS = (
    ("at_top_1_percent", "Review budget: top 1% by score"),
    ("at_threshold_0_5", "Fixed threshold: score ≥ 0.5"),
)
ACTUAL = ("Legitimate", "Fraud")
PREDICTED = ("Not alerted", "Alerted")


def matrix(cm):
    """Rows are actual (legitimate, fraud); columns are predicted (not alerted, alerted)."""
    return [[cm["tn"], cm["fp"]], [cm["fn"], cm["tp"]]]


def draw(report, out):
    test = report["test_metrics"]
    cmap = LinearSegmentedColormap.from_list("blue", RAMP)
    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 10, "svg.hashsalt": "2006"})
    fig, axes = plt.subplots(1, 2, figsize=(10.5, 4.6), facecolor=SURFACE)
    for ax, (key, title) in zip(axes, PANELS):
        cells = matrix(test[key]["confusion_matrix"])
        shares = [[value / sum(row) for value in row] for row in cells]
        ax.imshow(shares, cmap=cmap, vmin=0, vmax=1)
        for i in range(2):
            for j in range(2):
                share = shares[i][j]
                colour = SURFACE if share > 0.5 else INK
                ax.text(j, i - 0.09, f"{cells[i][j]:,}", ha="center", va="center",
                        fontsize=15, fontweight="bold", color=colour)
                ax.text(j, i + 0.17, f"{share:.1%} of {ACTUAL[i].lower()}", ha="center",
                        va="center", fontsize=9, color=colour)
        tp, fp, fn = cells[1][1], cells[0][1], cells[1][0]
        alerts = tp + fp
        ax.set_title(f"{title}\n{alerts:,} alerts · precision {tp / alerts:.1%} · recall {tp / (tp + fn):.1%}",
                     fontsize=10.5, color=INK, pad=10)
        ax.set_xticks([0, 1], PREDICTED, color=INK)
        ax.set_yticks([0, 1], ACTUAL, color=INK)
        ax.set_xlabel("Model output", color=MUTED)
        ax.set_ylabel("Dataset label", color=MUTED)
        ax.tick_params(length=0)
        for spine in ax.spines.values():
            spine.set_visible(False)
        ax.set_xticks([0.5], minor=True)
        ax.set_yticks([0.5], minor=True)
        ax.grid(which="minor", color=SURFACE, linewidth=3)
        ax.tick_params(which="minor", length=0)
    rows = sum(test["at_top_1_percent"]["confusion_matrix"].values())
    fig.suptitle(f"Held-out test confusion matrices, {rows:,} transactions (scoring model v3)",
                 fontsize=12, fontweight="bold", color=INK)
    fig.text(0.5, 0.015, "Shading shows the share of each actual class (rows sum to 100%). "
             "Source: evidence/test-evaluation.json, test_metrics.", ha="center", fontsize=8.5, color=MUTED)
    fig.tight_layout(rect=(0, 0.04, 1, 0.95))
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=200, facecolor=SURFACE, metadata={"Software": None})
    plt.close(fig)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--report", type=Path, default=ROOT / "evidence/test-evaluation.json")
    parser.add_argument("--out", type=Path, default=ROOT / "evidence/confusion-matrix-test.png")
    args = parser.parse_args(argv)
    report = json.loads(args.report.read_text(encoding="utf-8"))
    if report.get("kind") != "held_out_test_evaluation" or report.get("status") != "PASS":
        raise SystemExit("The report is not a passing held-out test evaluation.")
    draw(report, args.out)
    print(f"Wrote {args.out.relative_to(ROOT) if args.out.is_relative_to(ROOT) else args.out}")


if __name__ == "__main__":
    main()

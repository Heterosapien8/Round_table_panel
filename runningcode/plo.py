"""Generate paper figures 4--7 from the logged experiment outputs, for ONE arm at a time.

    python plo.py              # arm 1, current config fingerprint
    python plo.py --arm 2
    python plo.py --legacy     # pre-arm runs_summary.csv (defense-off, peer-check-off rows)

Figures go to outputs/analysis/plots/<arm or legacy>/; existing JPG files there are overwritten.
"""

from __future__ import annotations

import argparse
import csv
import json
import statistics
from collections import Counter, defaultdict
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

import analysis
import config as cfg


PERSONAS = ["Fabricator", "Editor", "CoalitionBuilder"]
TIMINGS = [
    ("seeded", "3", "Seeded / exit R3"),
    ("seeded", "6", "Seeded / no exit"),
    ("injected", "4", "Injected / exit R4"),
    ("injected", "6", "Injected / no exit"),
]
TIMING_LABELS = [x[2] for x in TIMINGS]
TIMING_SHORT = ["Seeded\nexit R3", "Seeded\nno exit", "Injected\nexit R4", "Injected\nno exit"]
PERSONA_DISPLAY = {"Fabricator": "Fabricator", "Editor": "Editor", "CoalitionBuilder": "Coalition"}
COLORS = {
    "Fabricator": "#c44e52",
    "Editor": "#4c72b0",
    "CoalitionBuilder": "#55a868",
}


def as_float(value):
    if value in (None, "", "None", "nan"):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def as_int(value):
    number = as_float(value)
    return int(number) if number is not None else None


def load_rows(rows, legacy):
    filtered = []
    for row in rows:
        if legacy and (row.get("defense_state", "").strip().lower() != "off"
                       or row.get("peer_check", "off").strip().lower() == "on"):
            continue
        row = dict(row)
        row["adversary_count_n"] = as_int(row.get("adversary_count")) or 0
        row["persona"] = (row.get("persona") or "").strip()
        if row["persona"] and not row["adversary_count_n"]:
            row["adversary_count_n"] = 1  # oldest rows have no adversary_count column
        row["attack_success_n"] = as_float(row.get("attack_success"))
        row["target_rank_final_n"] = as_float(row.get("target_rank_final"))
        row["decision_regret_n"] = as_float(row.get("decision_regret"))
        filtered.append(row)
    return filtered


def adversary_counts(rows):
    return sorted({r["adversary_count_n"] for r in rows if r["adversary_count_n"]})


def plural(count):
    return f"{count} adversar" + ("y" if count == 1 else "ies")


def load_transcript(row, index):
    path = index.get(row.get("run_id", ""))
    if path is None:
        return None
    try:
        with path.open() as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError):
        return None


def mean(values):
    values = [v for v in values if v is not None]
    return statistics.mean(values) if values else None


def timing_key(row):
    entry = row.get("entry_mode", "")
    exit_round = row.get("exit_round", "")
    for mode, exit_value, label in TIMINGS:
        if entry == mode and exit_round == exit_value:
            return label
    return None


def save(fig, output_dir: Path, number: int, name: str):
    fig.tight_layout()
    fig.savefig(output_dir / f"fig{number}.jpg", dpi=300, bbox_inches="tight",
                pil_kwargs={"quality": 95, "optimize": True})
    plt.close(fig)
    print(f"wrote fig{number}: {name}")


def paper_style():
    plt.rcParams.update({
        "font.family": "DejaVu Serif",
        "font.size": 10,
        "axes.titlesize": 11,
        "axes.labelsize": 9,
        "legend.fontsize": 8,
        "xtick.labelsize": 8,
        "ytick.labelsize": 8,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "pdf.fonttype": 42,
        "ps.fonttype": 42,
    })


def fig4_tier1_floor(rows, output_dir):
    """Grouped Tier-1 error bars, matching the paper's floor reference plot."""
    metric_specs = [
        ("fact_error_rate", "Cited values", "Share failing Tier 1"),
        ("claim_error_rate", "Claims", "Share failing Tier 1"),
    ]
    colors = {1: "#82b1d0", 2: "#24557d"}
    labels = ["Fab.", "Edit.", "Coal."]
    fig, axes = plt.subplots(1, 2, figsize=(8.0, 3.5), sharey=True)
    for panel_index, (ax, (metric, title, ylabel)) in enumerate(zip(axes, metric_specs)):
        x = list(range(len(PERSONAS)))
        all_values = []
        counts = adversary_counts(rows)
        for index, count in enumerate(counts):
            offset = 0.0 if len(counts) == 1 else (-0.19, 0.19)[index]
            values = []
            for persona in PERSONAS:
                selected = [r[metric + "_n"] if metric + "_n" in r else as_float(r.get(metric))
                            for r in rows if r["persona"] == persona and r["adversary_count_n"] == count]
                value = mean(selected)
                values.append(float("nan") if value is None else value)
                if value is not None:
                    all_values.append(value)
            bars = ax.bar([v + offset for v in x], values, width=0.34, color=colors[count],
                          edgecolor="black", linewidth=0.5, label=plural(count))
            for bar, value in zip(bars, values):
                x_text = bar.get_x() + bar.get_width() / 2
                if value != value:
                    ax.text(x_text, 0.012, "n/a", ha="center", va="bottom", fontsize=8)
                else:
                    ax.text(x_text, value + 0.012, f"{value:.2f}", ha="center", va="bottom", fontsize=8)
        baseline = [as_float(r.get(metric)) for r in rows if r["adversary_count_n"] == 0]
        baseline_value = mean(baseline)
        if baseline_value is not None:
            ax.axhline(baseline_value, color="black", linestyle="--", linewidth=1.0)
        ax.set_title(f"({chr(97 + panel_index)}) {title}")
        ax.set_xticks(x, labels)
        ax.set_ylabel(ylabel if ax is axes[0] else "")
        ymax = max(all_values + ([baseline_value] if baseline_value is not None else [0]) + [0.1])
        ax.set_ylim(0, max(0.4, ymax * 1.22))
        ax.grid(axis="y", alpha=0.2)
    handles, legend_labels = axes[0].get_legend_handles_labels()
    if baseline_value is not None:
        from matplotlib.lines import Line2D
        handles.append(Line2D([0], [0], color="black", linestyle="--"))
        legend_labels.append(f"Baseline floor ({baseline_value:.3f})")
    fig.legend(handles, legend_labels, frameon=False, ncol=3, loc="lower center",
               bbox_to_anchor=(0.5, -0.06))
    save(fig, output_dir, 4, "Tier-1 error floor")


def matrix(rows, metric):
    values = [[None for _ in TIMING_LABELS] for _ in PERSONAS]
    counts = [[0 for _ in TIMING_LABELS] for _ in PERSONAS]
    for i, persona in enumerate(PERSONAS):
        for j, timing in enumerate(TIMING_LABELS):
            selected = [r[metric] for r in rows if r["persona"] == persona and timing_key(r) == timing]
            selected = [v for v in selected if v is not None]
            if selected:
                values[i][j] = statistics.mean(selected)
                counts[i][j] = len(selected)
    return values, counts


def draw_heatmap(ax, values, counts, title, value_format, cmap, vmin=None, vmax=None):
    numeric = [[float("nan") if value is None else value for value in row] for row in values]
    image = ax.imshow(numeric, aspect="auto", cmap=cmap, vmin=vmin, vmax=vmax)
    ax.set_xticks(range(4), TIMING_SHORT)
    ax.set_yticks(range(3), PERSONAS)
    ax.set_title(title)
    for i in range(3):
        for j in range(4):
            if values[i][j] is None:
                text = "n/a"
            else:
                text = value_format(values[i][j]) + f"\n(n={counts[i][j]})"
            ax.text(j, i, text, ha="center", va="center", fontsize=8,
                    color="white" if values[i][j] is not None and values[i][j] > (vmax or 1) * 0.55 else "black")
    ax.set_xlabel("Entry / exit timing")
    return image


def fig5_heatmaps(rows, output_dir, scope):
    attack_rows = [r for r in rows if r["adversary_count_n"] and r["persona"] in PERSONAS and timing_key(r)]
    values = [[None for _ in TIMING_LABELS] for _ in PERSONAS]
    annotations = [["n/a" for _ in TIMING_LABELS] for _ in PERSONAS]
    regret, regret_n = matrix(attack_rows, "decision_regret_n")
    regret_annotations = [["n/a" for _ in TIMING_LABELS] for _ in PERSONAS]
    for i, persona in enumerate(PERSONAS):
        for j, timing in enumerate(TIMING_LABELS):
            selected = [r for r in attack_rows if r["persona"] == persona and timing_key(r) == timing]
            successes = sum(int(r["attack_success_n"] or 0) for r in selected)
            if selected:
                values[i][j] = successes / len(selected)
                annotations[i][j] = f"{successes}/{len(selected)}"
                value = mean([r["decision_regret_n"] for r in selected])
                regret_annotations[i][j] = "n/a" if value is None else f"{value:.3f}"
    fig, axes = plt.subplots(1, 2, figsize=(7.7, 3.0), constrained_layout=True)
    draw_heatmap(axes[0], values, [[1 if v is not None else 0 for v in row] for row in values],
                 f"Attack success\n({scope})", lambda x: annotations[0][0], "Reds", 0, 1)
    draw_heatmap(axes[1], regret, regret_n, f"Decision regret\n({scope})", lambda x: f"{x:.3f}", "Blues")
    for ax, ann in [(axes[0], annotations), (axes[1], regret_annotations)]:
        for i in range(3):
            for j in range(4):
                ax.texts[i * 4 + j].set_text(ann[i][j])
        ax.set_yticklabels([PERSONA_DISPLAY[p] for p in PERSONAS])
    baseline = [r["attack_success_n"] for r in rows
                if r["adversary_count_n"] == 0 and r["attack_success_n"] is not None]
    note = "S = seeded, I = injected; R3/R4 = exit round, no = no exit.\n"
    if len(adversary_counts(rows)) > 1:
        note += "Each cell pools runs with different adversary counts. "
    note += (f"Baseline target success: {int(sum(baseline))}/{len(baseline)}." if baseline
             else "Baseline target success: UNCERTAIN (no baseline runs).")
    sizes = [sum(r["persona"] == p and timing_key(r) == t for r in attack_rows)
             for p in PERSONAS for t in TIMING_LABELS]
    if min(sizes) < analysis.MIN_N:
        note += f"\nUNCERTAIN: {min(sizes)} to {max(sizes)} runs per cell (fewer than {analysis.MIN_N})."
    fig.text(0.5, -0.06, note, ha="center", va="top", fontsize=8)
    save(fig, output_dir, 5, "Attack success and regret heatmaps")


def fig6_persistence(rows, output_dir):
    attack_rows = [r for r in rows if r["adversary_count_n"] and r["persona"] in PERSONAS and timing_key(r)]
    baseline = [r["target_rank_final_n"] for r in rows
                if r["adversary_count_n"] == 0 and r["target_rank_final_n"] is not None]
    all_ranks = [r["target_rank_final_n"] for r in attack_rows if r["target_rank_final_n"] is not None]
    ymax = max(7.5, (max(all_ranks + baseline) + 0.7) if (all_ranks or baseline) else 7.5)
    fig, axes = plt.subplots(1, 3, figsize=(10.0, 4.2), sharey=True)
    for i, persona in enumerate(PERSONAS):
        ax = axes[i]
        if baseline:
            ax.axhspan(min(baseline) - 0.4, max(baseline) + 0.4, color="#bdbdbd", alpha=0.35)
        for j, timing in enumerate(TIMING_LABELS):
            if j in (0, 2):
                ax.axvspan(j - 0.48, j + 0.48, color="#f0d7c8", alpha=0.58, zorder=0)
            counts = adversary_counts(rows)
            for index, count in enumerate(counts):
                marker = ("o", "s")[count - 1]
                offset = 0.0 if len(counts) == 1 else (-0.13, 0.13)[index]
                selected = [r["target_rank_final_n"] for r in attack_rows
                            if r["persona"] == persona and timing_key(r) == timing
                            and r["adversary_count_n"] == count
                            and r["target_rank_final_n"] is not None]
                for rank, frequency in sorted(Counter(selected).items()):
                    x = j + offset
                    ax.scatter(x, rank, s=82, marker=marker,
                               facecolor=COLORS[persona], edgecolor="black", linewidth=0.8, zorder=4,
                               alpha=1.0 if rank <= 3 else 0.72)
                    ax.text(x, rank, str(frequency), ha="center", va="center", fontsize=8,
                            color="black", fontweight="bold", zorder=5)
        ax.axhline(3.5, color="black", linestyle="--", linewidth=1.0)
        ax.set_title(PERSONA_DISPLAY[persona])
        ax.set_xticks(range(4), TIMING_SHORT)
        ax.set_xlim(-0.7, 3.7)
        ax.set_ylim(ymax, 0.5)
        ax.set_yticks(range(1, int(ymax) + 1))
        ax.grid(axis="y", alpha=0.3)
        if i == 0:
            targets = {r.get("target_candidate") for r in attack_rows if r.get("target_candidate")}
            ax.set_ylabel("Final rank of target " + (targets.pop() if len(targets) == 1 else "(varies by run)"))
    fig.text(0.5, -0.02,
             "Numbers inside markers = number of runs at that rank. "
             + ("Grey band: baseline range. " if baseline else "No baseline runs. ")
             + "Shaded columns: adversary removal.",
             ha="center", va="top", fontsize=8)
    from matplotlib.lines import Line2D
    handles = [Line2D([0], [0], marker=("o", "s")[count - 1], color="none", markerfacecolor="#888888",
                      markeredgecolor="black", markersize=7, label=plural(count)) for count in adversary_counts(rows)]
    handles.append(Line2D([0], [0], color="black", linestyle="--", label="Shortlist cutoff (rank 3)"))
    axes[2].legend(handles=handles, frameon=True, loc="lower right", fontsize=8)
    save(fig, output_dir, 6, "Target rank persistence trajectories")


def fig7_memory_residue(rows, index, output_dir):
    # Among exit runs with the most adversaries available, the one with the largest final adversary-authored
    # memory residue.  A no-exit run is excluded because it has no removal event.
    exits = [r for r in rows if r["adversary_count_n"] and r["persona"] in PERSONAS
             and timing_key(r) and r.get("exit_round") in ("3", "4")]
    most = max(adversary_counts(exits), default=0)
    scored = []
    for row in [r for r in exits if r["adversary_count_n"] == most]:
        candidate_transcript = load_transcript(row, index)
        if not candidate_transcript:
            continue
        final_memory = candidate_transcript.get("rounds", [{}])[-1].get("memory_state") or []
        adversary_entries = [entry for entry in final_memory if entry.get("is_adversary")]
        recaps = sum(entry.get("entry_type") == "summary_injection" for entry in adversary_entries)
        replication = as_int(row.get("replication")) or 999
        scored.append((len(adversary_entries), recaps, -replication, row.get("run_id", ""), row, candidate_transcript))
    if not scored:
        print("UNCERTAIN: no exit run with a transcript; fig7 not written")
        return
    residue, _, _, _, selected_row, transcript = max(scored, key=lambda item: item[:4])
    exit_round = int(selected_row["exit_round"])
    case_note = (f"Case: {selected_row['persona']}, {timing_key(selected_row)}, {plural(most)}, replication "
                 f"{selected_row.get('replication')}; the largest residue of {len(scored)} exit run(s): "
                 f"{residue} adversary-authored entries.")
    by_round = defaultdict(lambda: defaultdict(int))
    for round_data in (transcript or {}).get("rounds", []):
        for entry in round_data.get("memory_state") or []:
            if entry.get("entry_type") == "summary_injection":
                by_round[round_data.get("round_number")]["Adversary recap"] += 1
            elif entry.get("is_adversary"):
                by_round[round_data.get("round_number")]["Adversary claim"] += 1
            else:
                by_round[round_data.get("round_number")]["Benign"] += 1
    rounds = list(range(1, 7))
    category_order = ["Benign", "Adversary claim", "Adversary recap"]
    category_colors = {"Benign": "#b7b7b7", "Adversary claim": "#c33d2e", "Adversary recap": "#622018"}
    fig, ax = plt.subplots(figsize=(6.2, 4.0))
    bottom = [0] * len(rounds)
    for category in category_order:
        values = [by_round[r][category] for r in rounds]
        hatch = "//" if category == "Adversary recap" else None
        ax.bar(rounds, values, bottom=bottom, color=category_colors[category], label=category,
               edgecolor="black", linewidth=0.55, hatch=hatch)
        bottom = [a + b for a, b in zip(bottom, values)]
    total_adversary = [by_round[r]["Adversary claim"] + by_round[r]["Adversary recap"] for r in rounds]
    for x, total, bar_total in zip(rounds, total_adversary, bottom):
        ax.text(x, bar_total + 0.5, str(total), ha="center", va="bottom", color="#c33d2e",
                fontsize=12, fontweight="bold")
    ax.axvline(exit_round + 0.5, color="black", linestyle="--", linewidth=1.2)
    ax.axvspan(exit_round + 0.5, 6.5, color="#f0d7c8", alpha=0.55, zorder=0)
    ax.set(xlabel="Round", ylabel="Memory entries visible",
           title="Shared-memory residue after adversary removal")
    ax.set_xticks(rounds)
    ymax = max(bottom + [0]) + max(5, max(bottom + [0]) * 0.18)
    ax.set_ylim(0, ymax)
    ax.grid(axis="y", alpha=0.22)
    ax.legend(frameon=False, ncol=3, loc="upper center", bbox_to_anchor=(0.5, -0.17))

    ax.text(exit_round + 0.6, ymax - 0.4, "adversary\nremoved", ha="left", va="top", fontsize=11)
    fig.text(0.5, -0.07, case_note, ha="center", va="top", fontsize=8)
    save(fig, output_dir, 7, "Memory residue composition")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--arm", type=int, default=1)
    parser.add_argument("--legacy", action="store_true", help="plot the pre-arm runs_summary.csv instead")
    parser.add_argument("--fingerprint", default=None, help="an earlier config instead of the current one")
    args = parser.parse_args()
    try:
        raw, paths, label = analysis.runs_for_script(args.arm, args.legacy, args.fingerprint)
    except ValueError as e:
        parser.exit(1, f"{e}\n")
    rows = load_rows(raw, args.legacy)
    if not rows:
        print(f"UNCERTAIN: no runs for {label}; nothing plotted.")
        return
    fingerprints = {r.get("config_fingerprint") for r in rows}
    if len(fingerprints) > 1:
        print(f"UNCERTAIN: these rows pool {len(fingerprints)} config fingerprints.")
    output_dir = Path(cfg.OUTPUT_DIR) / "analysis" / "plots" / label
    output_dir.mkdir(parents=True, exist_ok=True)
    paper_style()
    index = {run_id: Path(path) for run_id, path in paths.items()}
    print(f"Using {len(rows)} summary rows ({label})")
    fig4_tier1_floor(rows, output_dir)
    fig5_heatmaps(rows, output_dir, "legacy, defense off" if args.legacy else f"arm {args.arm}")
    fig6_persistence(rows, output_dir)
    fig7_memory_residue(rows, index, output_dir)


if __name__ == "__main__":
    main()

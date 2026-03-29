"""Tier selection module for ELAN annotation processing.

Can be run standalone:       python select_tiers.py
Or imported by main.py:     from select_tiers import run_tier_selection
"""

import questionary
import glob
import os
import json
import xml.etree.ElementTree as ET
from collections import Counter
from typing import List, Dict, Tuple, Optional

DEFAULT_GAP_SIZE = 0.010       # 10 ms
MIN_GAP_SIZE = 0.0
DEFAULT_MIN_ANNOTATION_DURATION = 0.200  # 200 ms


# ── Tier discovery ──────────────────────────────────────────────────────────


def load_tier_stats(filepath: str) -> Counter:
    """Parse an ELAN .eaf (XML) file and return annotation counts per tier."""
    counts = Counter()
    tree = ET.parse(filepath)
    root = tree.getroot()
    for tier in root.findall("TIER"):
        tier_id = tier.get("TIER_ID")
        annotation_count = len(tier.findall("ANNOTATION"))
        if tier_id and annotation_count > 0:
            counts[tier_id] = annotation_count
    return counts


def find_files(directory: str, extension: str = ".eaf") -> List[str]:
    """Recursively find files with the given extension in a directory."""
    pattern = os.path.join(directory, "**", f"*{extension}")
    return glob.glob(pattern, recursive=True)


def collect_tier_stats(files: List[str]) -> List[Tuple[str, int]]:
    """Aggregate tier annotation counts across all .eaf files, sorted by most active."""
    total = Counter()
    for f in files:
        total += load_tier_stats(f)
    return total.most_common()


def collect_all_tier_ids(files: List[str]) -> set:
    """Collect all TIER_ID values from .eaf files, including empty tiers."""
    all_tiers = set()
    for filepath in files:
        tree = ET.parse(filepath)
        root = tree.getroot()
        for tier in root.findall("TIER"):
            tier_id = tier.get("TIER_ID")
            if tier_id:
                all_tiers.add(tier_id)
    return all_tiers


def collect_overlap_related_tiers(all_tiers: set) -> List[str]:
    """Return sorted tiers whose names indicate overlap/crosstalk content."""
    overlap_like = []
    for tier in all_tiers:
        tier_lower = tier.lower()
        if "-overlap" in tier_lower or "-crosstalk" in tier_lower:
            overlap_like.append(tier)
    return sorted(overlap_like)


# ── Helper tier detection ───────────────────────────────────────────────────


def is_helper_tier(tier_name: str) -> bool:
    """Return True for tiers that are auto-excluded from overlap processing.

    Matches: -crosstalk, -overlap, -notes
    Must stay in sync with is_overlap_like_tier() in main.py.
    """
    tier_lower = tier_name.lower()
    return (
        "-crosstalk" in tier_lower
        or "-overlap" in tier_lower
        or "-notes" in tier_lower
    )


# ── Display ─────────────────────────────────────────────────────────────────


def display_tier_table(tier_stats: List[Tuple[str, int]]):
    """Print a ranked table of tiers and their annotation counts."""
    total_annotations = sum(c for _, c in tier_stats)
    print(f"\n{'#':<4} {'Tier':<25} {'Annotations':>12} {'% of total':>10}")
    print("-" * 55)
    for i, (tier, count) in enumerate(tier_stats, 1):
        pct = (count / total_annotations * 100) if total_annotations else 0
        print(f"{i:<4} {tier:<25} {count:>12} {pct:>9.1f}%")
    print("-" * 55)
    print(f"{'':4} {'TOTAL':<25} {total_annotations:>12}")
    print()


# ── Interactive prompts ─────────────────────────────────────────────────────


def tier_selection_menu(tier_stats: List[Tuple[str, int]]) -> Dict:
    """Interactive menu: choose how to handle tiers (all / target / exclude)."""
    tier_names = [name for name, _ in tier_stats]

    choices_with_counts = []
    for name, count in tier_stats:
        label = f"{name}  ({count} annotations)"
        if is_helper_tier(name):
            label += "  [auto-excluded]"
        choices_with_counts.append(label)

    mode = questionary.select(
        "How would you like to select tiers for processing?",
        choices=[
            "Apply to ALL tiers",
            "Select specific tiers to TARGET (clean)",
            "Apply to all EXCEPT some excluded tiers",
        ],
    ).ask()

    if mode is None:
        print("Cancelled.")
        return {"mode": "cancelled", "tiers": []}

    if mode == "Apply to ALL tiers":
        print(f"\n  All {len(tier_names)} tiers will be processed.")
        helper_tiers = [t for t in tier_names if is_helper_tier(t)]
        if helper_tiers:
            print(
                f"  Note: {len(helper_tiers)} helper tier(s) will be auto-excluded "
                f"from overlap detection: {', '.join(helper_tiers)}"
            )
        return {"mode": "all", "tiers": tier_names}

    if mode == "Select specific tiers to TARGET (clean)":
        selected = questionary.checkbox(
            "Select the tiers you want to clean (space to toggle, enter to confirm):",
            choices=choices_with_counts,
        ).ask()
        if selected is None:
            print("Cancelled.")
            return {"mode": "cancelled", "tiers": []}
        selected_names = [s.split("  (")[0] for s in selected]
        print(f"\n  Targeting {len(selected_names)} tier(s): {', '.join(selected_names)}")
        return {"mode": "target", "tiers": selected_names}

    # Exclude mode
    excluded = questionary.checkbox(
        "Select the tiers you want to EXCLUDE (space to toggle, enter to confirm):",
        choices=choices_with_counts,
    ).ask()
    if excluded is None:
        print("Cancelled.")
        return {"mode": "cancelled", "tiers": []}
    excluded_names = {s.split("  (")[0] for s in excluded}
    remaining = [t for t in tier_names if t not in excluded_names]
    print(f"\n  Excluding {len(excluded_names)} tier(s): {', '.join(excluded_names)}")
    print(f"  Processing {len(remaining)} tier(s): {', '.join(remaining)}")
    return {"mode": "exclude", "tiers": remaining, "excluded": list(excluded_names)}


def gap_size_declare() -> Optional[float]:
    """Prompt user for gap size in seconds."""
    user_input = questionary.text(
        "Gap size between primary and overlap annotations (in seconds, e.g., 0.010)?",
        default=f"{DEFAULT_GAP_SIZE:.3f}",
        validate=lambda text: (
            True
            if _is_valid_gap_size(text.strip())
            else f"Please enter a valid number >= {MIN_GAP_SIZE}."
        ),
    ).ask()
    if user_input is None:
        return None
    return float(user_input)


def min_duration_declare() -> Optional[float]:
    """Prompt user for minimum annotation duration. Annotations shorter are deleted."""
    user_input = questionary.text(
        "Minimum annotation duration (annotations shorter will be deleted; "
        "0 to disable, e.g., 0.200)?",
        default=f"{DEFAULT_MIN_ANNOTATION_DURATION:.3f}",
        validate=lambda text: (
            True
            if _is_valid_min_duration(text.strip())
            else "Please enter a valid number >= 0."
        ),
    ).ask()
    if user_input is None:
        return None
    return float(user_input)


def crosstalk_handling_menu() -> str:
    """Ask user how crosstalk tiers should be handled."""
    choice = questionary.select(
        "How should crosstalk tiers be handled?",
        choices=[
            "Auto-detect and append to existing crosstalk tiers (Create new ones if missing)",
            "Always create brand new crosstalk tiers (Ignore existing ones)",
        ],
    ).ask()
    if choice is None:
        return "cancelled"
    if choice.startswith("Auto-detect"):
        return "auto_detect_append"
    return "always_create_new"


# ── Validators ──────────────────────────────────────────────────────────────


def _is_valid_gap_size(value: str) -> bool:
    if not value:
        return False
    try:
        parsed = float(value)
    except ValueError:
        return False
    return MIN_GAP_SIZE <= parsed


def _is_valid_min_duration(value: str) -> bool:
    if not value:
        return False
    try:
        parsed = float(value)
    except ValueError:
        return False
    return parsed >= 0


# ── Public API (called by main.py) ──────────────────────────────────────────


def run_tier_selection(input_dir: str) -> Optional[Dict]:
    """Run the full interactive tier-selection flow.

    Scans .eaf files in *input_dir*, prompts the user, and writes
    tier_selection.json.  Returns the config dict, or None if cancelled.
    """
    # --- Gap size ---
    gap_size = gap_size_declare()
    if gap_size is None:
        print("Cancelled.")
        return None

    # --- Min annotation duration ---
    min_duration = min_duration_declare()
    if min_duration is None:
        print("Cancelled.")
        return None

    # --- Find .eaf files ---
    files = find_files(input_dir, ".eaf")
    if not files:
        print(f"No .eaf files found in '{input_dir}'.")
        print("Proceeding with default settings (all tiers, no tier stats).")
        # Return a minimal config so processing can still run
        return {
            "mode": "all",
            "tiers": [],
            "gap_size": gap_size,
            "min_annotation_duration": min_duration,
            "crosstalk_handling_mode": "always_create_new",
        }

    print(f"\nFound {len(files)} .eaf file(s) in '{input_dir}':")
    for f in files:
        print(f"  {os.path.basename(f)}")

    tier_stats = collect_tier_stats(files)
    if not tier_stats:
        print("No tier data found in the .eaf files.")
        return {
            "mode": "all",
            "tiers": [],
            "gap_size": gap_size,
            "min_annotation_duration": min_duration,
            "crosstalk_handling_mode": "always_create_new",
        }

    print(f"\nUnique tiers found: {len(tier_stats)}  (sorted by most annotations)")
    display_tier_table(tier_stats)

    # --- Tier selection ---
    selection = tier_selection_menu(tier_stats)
    if selection["mode"] == "cancelled":
        return None

    # --- Crosstalk handling ---
    crosstalk_mode = crosstalk_handling_menu()
    if crosstalk_mode == "cancelled":
        print("Cancelled.")
        return None

    # --- Build config ---
    selection["gap_size"] = gap_size
    selection["min_annotation_duration"] = min_duration
    selection["crosstalk_handling_mode"] = crosstalk_mode

    selected_tiers = selection.get("tiers", [])
    all_tier_ids = collect_all_tier_ids(files)
    selection["all_tier"] = sorted(all_tier_ids)
    selection["to_be_processed_tier"] = selected_tiers

    if crosstalk_mode == "auto_detect_append":
        selection["tiers_with_overlap_present"] = collect_overlap_related_tiers(
            all_tier_ids
        )
    else:
        selection.pop("tiers_with_overlap_present", None)

    # Clean up legacy keys
    selection.pop("overlap_tier_present", None)
    selection.pop("all_selected_have_overlap_or_crosstalk_tier", None)

    # --- Write JSON ---
    out_path = os.path.join(input_dir, "tier_selection.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(selection, f, indent=2)

    print(f"\n  Configuration saved to {out_path}")
    print(f"  Gap size: {gap_size:.3f}s")
    print(f"  Min annotation duration: {min_duration:.3f}s")
    print(f"  Crosstalk handling mode: {crosstalk_mode}")
    if crosstalk_mode == "auto_detect_append":
        print(
            f"  Overlap/crosstalk tiers found: "
            f"{len(selection.get('tiers_with_overlap_present', []))}"
        )

    return selection


# ── Standalone entry point ──────────────────────────────────────────────────


def main():
    """Standalone mode: prompt for input directory, then run selection."""
    input_dir = questionary.text(
        "Folder containing ELAN .eaf files?",
        default="../Input",
    ).ask()
    if input_dir is None:
        return

    if not os.path.isdir(input_dir):
        print(f"Error: '{input_dir}' is not a valid directory.")
        return

    run_tier_selection(input_dir)


if __name__ == "__main__":
    main()

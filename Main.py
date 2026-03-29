"""ELAN Annotation Overlap Processor

Single entry point: python main.py

1. If no tier_selection.json exists in Input/, runs the interactive
   tier-selection wizard (from select_tiers.py) to create one.
2. Reads the config and processes all .txt (TSV) files in Input/.
3. Writes transformed files to Output/.
"""

import pandas as pd
import numpy as np
import os
import sys
import json
import re

try:
    import questionary

    HAS_QUESTIONARY = True
except ImportError:
    HAS_QUESTIONARY = False

from select_tiers import run_tier_selection

GAP_SIZE = 0.010
TIME_DECIMALS = 3
MIN_ANNOTATION_DURATION = 0.200  # 200 ms


# ── Config helpers ──────────────────────────────────────────────────────────


def parse_gap_size(value, default=GAP_SIZE):
    """Return a validated gap size from config, or default if invalid."""
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if parsed < 0:
        return default
    return parsed


def parse_min_duration(value, default=MIN_ANNOTATION_DURATION):
    """Return a validated minimum annotation duration, or default if invalid."""
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if parsed < 0:
        return default
    return parsed


# ── TSV I/O ─────────────────────────────────────────────────────────────────


def load_elan_tsv(filepath):
    """Read an ELAN tab-delimited export into a pandas DataFrame.

    Expected format per line:
        Tier <tab> Participant <tab> Start <tab> End <tab> Duration <tab> Text
    Participant and Text may be empty.  Duration is recomputed on output.
    """
    rows = []
    skipped_lines = 0
    with open(filepath, "r", encoding="utf-8") as f:
        for line_num, line in enumerate(f, 1):
            cols = line.rstrip("\n").split("\t")
            while cols and cols[-1] == "":
                cols.pop()
            if len(cols) < 5:
                if line.strip():
                    skipped_lines += 1
                continue
            try:
                tier = cols[0]
                participant = cols[1]
                start = float(cols[2])
                end = float(cols[3])
                text = cols[5] if len(cols) > 5 else ""
            except (ValueError, IndexError):
                skipped_lines += 1
                continue
            rows.append(
                {
                    "Tier": tier,
                    "Participant": participant,
                    "Start": start,
                    "End": end,
                    "Text": text,
                }
            )
    if skipped_lines > 0:
        print(f"  Warning: {skipped_lines} line(s) skipped due to unexpected format.")
    return pd.DataFrame(rows)


def save_elan_tsv(df, filepath):
    """Write the DataFrame back as an ELAN-compatible tab-delimited file."""
    df = df.sort_values(["Tier", "Start"]).reset_index(drop=True)
    with open(filepath, "w", encoding="utf-8") as f:
        for _, row in df.iterrows():
            duration = round(row["End"] - row["Start"], 3)
            f.write(
                f"{row['Tier']}\t{row['Participant']}\t"
                f"{row['Start']:.3f}\t{row['End']:.3f}\t"
                f"{duration:.3f}\t{row['Text']}\n"
            )


# ── Interval / text helpers ─────────────────────────────────────────────────


def merge_intervals(intervals):
    """Merge a list of (start, end) intervals that overlap or touch."""
    if not intervals:
        return []
    sorted_ivs = sorted(intervals, key=lambda x: x[0])
    merged = [list(sorted_ivs[0])]
    for s, e in sorted_ivs[1:]:
        if s <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    return merged


def crosstalk_tag(has_preceding, has_following):
    """Return the directional CROSSTALK marker."""
    if has_preceding and has_following:
        return "<CROSSTALK>"
    if has_preceding:
        return "<CROSSTALK"
    if has_following:
        return "CROSSTALK>"
    return ""


def format_primary_text_with_crosstalk(base_text, has_preceding, has_following):
    """Format primary-tier text with directional crosstalk markers."""
    clean_text = (base_text or "").strip()
    if has_preceding and has_following:
        return f"<CROSSTALK {clean_text} CROSSTALK>".strip()
    if has_preceding:
        return f"<CROSSTALK {clean_text}".strip()
    if has_following:
        return f"{clean_text} CROSSTALK>".strip()
    return clean_text


def normalize_crosstalk_marked_text(base_text):
    """Normalize text to a single overlap wrapper: <CROSSTALK ... CROSSTALK>."""
    clean_text = (base_text or "").strip()
    if not clean_text:
        return "<CROSSTALK>"
    payload = re.sub(r"(?i)<\s*crosstalk\s*>", " ", clean_text)
    payload = re.sub(r"(?i)<\s*crosstalk\b", " ", payload)
    payload = re.sub(r"(?i)\bcrosstalk\s*>", " ", payload)
    payload = re.sub(r"(?i)\bcrosstalk\b", " ", payload)
    payload = re.sub(r"(?i)\boverlap\b", " ", payload)
    payload = re.sub(r"\s+", " ", payload).strip()
    if not payload:
        return "<CROSSTALK>"
    return f"<CROSSTALK {payload} CROSSTALK>"


def format_overlap_text(base_text):
    """Wrap overlap-tier text so overlap chunks are clearly marked."""
    return normalize_crosstalk_marked_text(base_text)


# ── Tier classification ─────────────────────────────────────────────────────


def is_overlap_like_tier(tier_name):
    """Return True for helper tiers excluded from overlap detection.

    Covers: -crosstalk, -overlap, -notes
    Must stay in sync with is_helper_tier() in select_tiers.py.
    """
    tier_lower = str(tier_name).lower()
    return (
        "-crosstalk" in tier_lower
        or "-overlap" in tier_lower
        or "-notes" in tier_lower
    )


# ── Core processing ─────────────────────────────────────────────────────────


def enforce_primary_boundary_uniqueness(df, decimals=TIME_DECIMALS, epsilon=GAP_SIZE):
    """Make primary-tier boundary timestamps unique by shrinking segments inward."""
    if df.empty:
        return df, 0
    if epsilon <= 0:
        return df.copy(), 0

    result = df.copy()
    primary_idx = [
        idx for idx, tier in result["Tier"].items() if not is_overlap_like_tier(tier)
    ]
    if not primary_idx:
        return result, 0

    starts = {idx: float(result.at[idx, "Start"]) for idx in primary_idx}
    ends = {idx: float(result.at[idx, "End"]) for idx in primary_idx}
    boundary_counts = {}

    def rounded(v):
        return round(float(v), decimals)

    def inc(v):
        key = rounded(v)
        boundary_counts[key] = boundary_counts.get(key, 0) + 1

    def dec(v):
        key = rounded(v)
        new_count = boundary_counts.get(key, 0) - 1
        if new_count <= 0:
            boundary_counts.pop(key, None)
        else:
            boundary_counts[key] = new_count

    for idx in primary_idx:
        inc(starts[idx])
        inc(ends[idx])

    adjusted_count = 0
    max_nudge_attempts = 1000
    ordered_idx = sorted(primary_idx, key=lambda i: (starts[i], ends[i] - starts[i]))

    for idx in ordered_idx:
        attempts = 0
        while boundary_counts.get(rounded(starts[idx]), 0) > 1:
            attempts += 1
            if attempts > max_nudge_attempts:
                print(
                    f"  Warning: boundary uniqueness cap reached at "
                    f"Start={starts[idx]:.3f}. Skipping."
                )
                break
            old_start = starts[idx]
            old_end_r = rounded(ends[idx])
            candidate = rounded(old_start)
            moved = False
            while True:
                candidate = rounded(candidate + epsilon)
                if candidate >= old_end_r:
                    break
                if boundary_counts.get(candidate, 0) != 0:
                    continue
                dec(old_start)
                starts[idx] = candidate
                inc(starts[idx])
                adjusted_count += 1
                moved = True
                break
            if not moved:
                break

        attempts = 0
        while boundary_counts.get(rounded(ends[idx]), 0) > 1:
            attempts += 1
            if attempts > max_nudge_attempts:
                print(
                    f"  Warning: boundary uniqueness cap reached at "
                    f"End={ends[idx]:.3f}. Skipping."
                )
                break
            old_end = ends[idx]
            old_start_r = rounded(starts[idx])
            candidate = rounded(old_end)
            moved = False
            while True:
                candidate = rounded(candidate - epsilon)
                if candidate <= old_start_r:
                    break
                if boundary_counts.get(candidate, 0) != 0:
                    continue
                dec(old_end)
                ends[idx] = candidate
                inc(ends[idx])
                adjusted_count += 1
                moved = True
                break
            if not moved:
                break

    for idx in primary_idx:
        result.at[idx, "Start"] = rounded(starts[idx])
        result.at[idx, "End"] = rounded(ends[idx])

    return result, adjusted_count


def resolve_crosstalk_target_tier(primary_tier, overlap_like_tiers, crosstalk_mode):
    """Pick which tier receives overlap segments for a primary tier."""
    if crosstalk_mode == "auto_detect_append":
        preferred_crosstalk = f"{primary_tier}-crosstalk"
        preferred_overlap = f"{primary_tier}-overlap"
        if preferred_crosstalk in overlap_like_tiers:
            return preferred_crosstalk
        if preferred_overlap in overlap_like_tiers:
            return preferred_overlap
    return f"{primary_tier}-crosstalk"


def build_crosstalk_targets(primary_tiers, overlap_like_tiers, crosstalk_mode):
    """Build a routing map: primary tier -> overlap destination tier."""
    return {
        tier: resolve_crosstalk_target_tier(tier, overlap_like_tiers, crosstalk_mode)
        for tier in primary_tiers
    }


def process_overlaps(df, gap_size=GAP_SIZE, crosstalk_targets=None):
    """Split overlapping annotations: primary remnants stay, overlaps go to crosstalk tiers."""
    starts = df["Start"].values
    ends = df["End"].values
    tiers = df["Tier"].values
    helper_like_mask = np.array([is_overlap_like_tier(t) for t in tiers], dtype=bool)

    primary_rows = []
    overlap_rows = []
    dropped_segments = 0

    for idx in range(len(df)):
        ann_tier = tiers[idx]
        ann_start = starts[idx]
        ann_end = ends[idx]
        ann_participant = df.iat[idx, df.columns.get_loc("Participant")]
        ann_text = df.iat[idx, df.columns.get_loc("Text")]

        if helper_like_mask[idx]:
            primary_rows.append(
                (
                    ann_tier,
                    ann_participant,
                    ann_start,
                    ann_end,
                    normalize_crosstalk_marked_text(ann_text),
                )
            )
            continue

        other_mask = (tiers != ann_tier) & (~helper_like_mask)
        o_starts = np.maximum(starts[other_mask], ann_start)
        o_ends = np.minimum(ends[other_mask], ann_end)
        valid = o_starts < o_ends

        if not valid.any():
            primary_rows.append(
                (ann_tier, ann_participant, ann_start, ann_end, ann_text)
            )
            continue

        intervals = list(zip(o_starts[valid].tolist(), o_ends[valid].tolist()))
        merged = merge_intervals(intervals)

        segments = []
        cursor = ann_start
        for o_s, o_e in merged:
            if cursor < o_s:
                segments.append((cursor, o_s, False))
            segments.append((o_s, o_e, True))
            cursor = o_e
        if cursor < ann_end:
            segments.append((cursor, ann_end, False))

        target_tier = (
            crosstalk_targets.get(ann_tier, f"{ann_tier}-crosstalk")
            if crosstalk_targets
            else f"{ann_tier}-crosstalk"
        )

        for i, (seg_start, seg_end, is_overlap) in enumerate(segments):
            if is_overlap:
                overlap_rows.append(
                    (
                        target_tier,
                        target_tier,
                        seg_start,
                        seg_end,
                        format_overlap_text(ann_text),
                    )
                )
            else:
                has_pre = i > 0 and segments[i - 1][2]
                has_fol = i < len(segments) - 1 and segments[i + 1][2]
                adj_start = round(seg_start + gap_size, 3) if has_pre else seg_start
                adj_end = round(seg_end - gap_size, 3) if has_fol else seg_end

                if adj_start >= adj_end:
                    dropped_segments += 1
                    continue

                text = format_primary_text_with_crosstalk(ann_text, has_pre, has_fol)
                primary_rows.append(
                    (ann_tier, ann_participant, adj_start, adj_end, text)
                )

    if dropped_segments > 0:
        print(
            f"  Warning: {dropped_segments} primary-tier segment(s) dropped "
            f"(gap buffer consumed the entire remnant)."
        )

    cols = ["Tier", "Participant", "Start", "End", "Text"]
    return pd.DataFrame(primary_rows + overlap_rows, columns=cols)


def normalize_helper_tier_texts(df):
    """Normalize text for all helper tiers."""
    if df.empty:
        return df
    result = df.copy()
    helper_mask = result["Tier"].map(is_overlap_like_tier)
    if helper_mask.any():
        result.loc[helper_mask, "Text"] = result.loc[helper_mask, "Text"].map(
            normalize_crosstalk_marked_text
        )
    return result


def remove_short_annotations(df, min_duration=MIN_ANNOTATION_DURATION):
    """Remove annotations shorter than *min_duration* seconds (final clean-up)."""
    if df.empty or min_duration <= 0:
        return df, 0
    durations = df["End"] - df["Start"]
    short_mask = durations < min_duration
    removed_count = int(short_mask.sum())
    if removed_count > 0:
        removed_tiers = df.loc[short_mask, "Tier"].value_counts()
        print(
            f"  Removing {removed_count} annotation(s) shorter than {min_duration:.3f}s:"
        )
        for tier, count in removed_tiers.items():
            print(f"    {tier}: {count} removed")
    return df[~short_mask].reset_index(drop=True), removed_count


# ── Configuration loading ───────────────────────────────────────────────────


def load_or_create_config(input_dir):
    """Load tier_selection.json if it exists, otherwise run the wizard.

    Returns the config dict or None if cancelled.
    """
    config_path = os.path.join(input_dir, "tier_selection.json")

    if os.path.exists(config_path):
        with open(config_path, "r", encoding="utf-8") as f:
            config = json.load(f)
        print(f"Found existing configuration: {config_path}")
        print(f"  Mode: {config.get('mode')}")
        print(f"  Tiers: {len(config.get('tiers', []))} selected")
        print(f"  Gap size: {config.get('gap_size', GAP_SIZE):.3f}s")
        print(
            f"  Min annotation duration: "
            f"{config.get('min_annotation_duration', MIN_ANNOTATION_DURATION):.3f}s"
        )
        print(f"  Crosstalk mode: {config.get('crosstalk_handling_mode', 'N/A')}")

        if HAS_QUESTIONARY:
            action = questionary.select(
                "What would you like to do?",
                choices=[
                    "Use this configuration and process files",
                    "Reconfigure settings (run tier selection again)",
                ],
            ).ask()
            if action is None:
                return None
            if action.startswith("Reconfigure"):
                print("\n--- Starting tier selection wizard ---\n")
                return run_tier_selection(input_dir)
        else:
            print("  Using existing configuration.\n")

        return config

    # No config exists — must run the wizard
    if not HAS_QUESTIONARY:
        print(
            f"Error: No '{config_path}' found and 'questionary' is not installed.\n"
            f"Install it with:  pip install questionary\n"
            f"Or create tier_selection.json manually in the Input folder."
        )
        sys.exit(1)

    print("No configuration found. Starting tier selection wizard...\n")
    return run_tier_selection(input_dir)


# ── Main pipeline ───────────────────────────────────────────────────────────


def process_file(txt_file, input_dir, output_dir, config):
    """Process a single TSV file using the provided config."""
    input_path = os.path.join(input_dir, txt_file)
    base_name = os.path.splitext(txt_file)[0]
    output_path = os.path.join(output_dir, f"{base_name}-transformed.txt")

    configured_gap_size = parse_gap_size(config.get("gap_size"), GAP_SIZE)
    configured_min_duration = parse_min_duration(
        config.get("min_annotation_duration"), MIN_ANNOTATION_DURATION
    )
    crosstalk_mode = config.get("crosstalk_handling_mode", "always_create_new")
    configured_overlap_like_tiers = set(
        config.get("tiers_with_overlap_present", [])
    )
    selected_tiers = set(config.get("tiers", []))

    print(f"\nLoading {txt_file}...")
    df = load_elan_tsv(input_path)
    if df.empty:
        print("  No annotations found. Skipping.")
        return

    tier_names = sorted(df["Tier"].unique())
    print(f"  {len(df)} annotations across {len(tier_names)} tiers:")
    for t in tier_names:
        print(f"    {t}: {(df['Tier'] == t).sum()} annotations")

    original_tiers = set(df["Tier"])

    # --- Decide which tiers to process vs. pass through ---
    if not selected_tiers:
        selected_for_processing = sorted(
            t for t in original_tiers if not is_overlap_like_tier(t)
        )
        skipped_helper_tiers = sorted(
            t for t in original_tiers if is_overlap_like_tier(t)
        )
        print(
            f"\n  Processing ALL primary tiers ({len(selected_for_processing)})..."
        )
        if skipped_helper_tiers:
            print(
                f"  Auto-excluding helper tiers: {', '.join(skipped_helper_tiers)}"
            )
        df_selected = df[df["Tier"].isin(selected_for_processing)]
        df_passthrough = df[~df["Tier"].isin(selected_for_processing)]
        crosstalk_targets = build_crosstalk_targets(
            selected_for_processing, configured_overlap_like_tiers, crosstalk_mode
        )
        result_selected = process_overlaps(
            df_selected, configured_gap_size, crosstalk_targets
        )
        final = pd.concat([result_selected, df_passthrough], ignore_index=True)
    else:
        selected_in_file_all = sorted(selected_tiers.intersection(original_tiers))
        selected_in_file = sorted(
            t for t in selected_in_file_all if not is_overlap_like_tier(t)
        )
        selected_helper_tiers = sorted(
            t for t in selected_in_file_all if is_overlap_like_tier(t)
        )
        passthrough_in_file = sorted(original_tiers.difference(selected_in_file))
        print(
            f"  Tiers selected for processing: "
            f"{', '.join(selected_in_file) if selected_in_file else '(none)'}"
        )
        if selected_helper_tiers:
            print(
                f"  Helper tiers auto-excluded: {', '.join(selected_helper_tiers)}"
            )
        print(
            f"  Tiers passed through unchanged: "
            f"{', '.join(passthrough_in_file) if passthrough_in_file else '(none)'}"
        )

        df_selected = df[df["Tier"].isin(selected_tiers)]
        df_passthrough = df[~df["Tier"].isin(selected_tiers)]

        if df_selected.empty:
            final = df_passthrough
        else:
            crosstalk_targets = build_crosstalk_targets(
                selected_in_file, configured_overlap_like_tiers, crosstalk_mode
            )
            result_selected = process_overlaps(
                df_selected, configured_gap_size, crosstalk_targets
            )
            final = pd.concat([result_selected, df_passthrough], ignore_index=True)

    # --- Post-processing ---
    final = normalize_helper_tier_texts(final)

    final, boundary_adjustments = enforce_primary_boundary_uniqueness(
        final, epsilon=configured_gap_size
    )
    print(f"  Boundary uniqueness adjustments: {boundary_adjustments}")

    final, short_removed = remove_short_annotations(
        final, min_duration=configured_min_duration
    )
    if short_removed == 0:
        print(f"  No annotations shorter than {configured_min_duration:.3f}s found.")

    # --- Summary ---
    new_tiers = sorted(set(final["Tier"]) - original_tiers)
    if new_tiers:
        print(f"\n  Created {len(new_tiers)} crosstalk tier(s):")
        for t in new_tiers:
            print(f"    {t}: {(final['Tier'] == t).sum()} annotations")
    print(
        f"  Total output: {len(final)} annotations across "
        f"{final['Tier'].nunique()} tiers"
    )

    # --- Save ---
    print(f"\n  Saving to {output_path}...")
    save_elan_tsv(final, output_path)
    print("  Done!")


def main():
    script_dir = os.path.dirname(os.path.abspath(__file__))
    input_dir = os.path.join(script_dir, "Input")
    output_dir = os.path.join(script_dir, "Output")
    os.makedirs(output_dir, exist_ok=True)

    if not os.path.isdir(input_dir):
        print(f"Error: Input directory not found: {input_dir}")
        print("Please create an 'Input' folder next to main.py and add your files.")
        sys.exit(1)

    # ── Step 1: Load or create configuration ──
    config = load_or_create_config(input_dir)
    if config is None:
        print("Cancelled. No files processed.")
        return

    # ── Step 2: Find and process .txt files ──
    txt_files = [f for f in os.listdir(input_dir) if f.endswith(".txt")]
    if not txt_files:
        print(f"\nError: No .txt files found in '{input_dir}'.")
        print(
            "Export your ELAN file as tab-delimited text and place the .txt "
            "file in the Input folder."
        )
        sys.exit(1)

    print(f"\n{'='*60}")
    print(f"Processing {len(txt_files)} file(s)...")
    print(f"{'='*60}")

    for txt_file in txt_files:
        process_file(txt_file, input_dir, output_dir, config)

    print(f"\n{'='*60}")
    print(f"All done! Transformed files are in: {output_dir}")
    print("Import them into ELAN via File > Import > CSV / Tab-delimited text.")
    print(f"{'='*60}\n")


if __name__ == "__main__":
    main()

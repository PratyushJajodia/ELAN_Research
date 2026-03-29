"""Verify that a transformed ELAN TSV has no remaining overlaps between primary tiers.

Usage:
    python verify_overlaps.py
        Auto-selects the newest "*-transformed.txt" from the Output folder.

    python verify_overlaps.py Output/CKC-PE-Pratyush-transformed.txt
        Uses the provided transformed file.

Optionally supply the test JSON from export_overlap_times_range.py:
    python verify_overlaps.py Output/CKC-PE-Pratyush-transformed.txt Testing/CKC-PE-Pratyush-overlap-times-ranges.json
"""

import sys
import json
import os
from pathlib import Path


def parse_tsv(filepath):
    rows = []
    with open(filepath, "r", encoding="utf-8") as f:
        for line in f:
            cols = line.rstrip("\n").split("\t")
            if len(cols) < 5:
                continue
            try:
                rows.append({
                    "tier": cols[0],
                    "start": float(cols[2]),
                    "end": float(cols[3]),
                    "text": cols[5] if len(cols) > 5 else "",
                })
            except (ValueError, IndexError):
                continue
    return rows


def time_to_seconds(t):
    parts = t.split("-")
    return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])


def is_helper_tier(name):
    n = name.lower()
    return "-crosstalk" in n or "-overlap" in n or "-notes" in n or "-loanword" in n


def auto_pick_transformed_file():
    script_dir = Path(__file__).resolve().parent
    output_dir = script_dir / "Output"
    if not output_dir.exists():
        raise FileNotFoundError(f"Output folder not found: {output_dir}")

    candidates = list(output_dir.glob("*-transformed.txt"))
    if not candidates:
        raise FileNotFoundError(f'No "*-transformed.txt" files found in: {output_dir}')

    # Prefer the most recently modified transformed file.
    return str(max(candidates, key=lambda p: p.stat().st_mtime))


def main():
    try:
        tsv_path = sys.argv[1] if len(sys.argv) > 1 else auto_pick_transformed_file()
    except FileNotFoundError as e:
        print(f"Error: {e}")
        print("Usage: python verify_overlaps.py [<transformed.txt>] [overlap-test.json]")
        sys.exit(1)

    json_path = sys.argv[2] if len(sys.argv) > 2 else None

    rows = parse_tsv(tsv_path)
    primary_tiers = sorted({r["tier"] for r in rows if not is_helper_tier(r["tier"])})
    primary = [r for r in rows if r["tier"] in primary_tiers]

    print(f"File: {tsv_path}")
    print(f"Total annotations: {len(rows)}")
    print(f"Primary tiers ({len(primary_tiers)}): {', '.join(primary_tiers)}")
    for t in primary_tiers:
        print(f"  {t}: {sum(1 for r in primary if r['tier'] == t)} annotations")

    # 1. Full overlap scan between primary tiers
    print(f"\n{'='*60}")
    print("CHECK 1: Overlaps between primary tiers")
    print(f"{'='*60}")
    overlaps = []
    for i, a in enumerate(primary):
        for j, b in enumerate(primary):
            if j <= i or a["tier"] == b["tier"]:
                continue
            os_ = max(a["start"], b["start"])
            oe_ = min(a["end"], b["end"])
            if os_ < oe_:
                overlaps.append((a["tier"], b["tier"], os_, oe_, round((oe_ - os_) * 1000, 1)))

    if overlaps:
        print(f"FAIL: {len(overlaps)} overlap(s) found!")
        for t1, t2, s, e, ms in overlaps:
            print(f"  {t1} x {t2} at {s:.3f}-{e:.3f} ({ms}ms)")
    else:
        print("PASS: Zero overlaps between primary tiers!")

    # 2. Shared boundary scan
    print(f"\n{'='*60}")
    print("CHECK 2: Shared start/end times between primary tiers")
    print(f"{'='*60}")
    shared = []
    for i, a in enumerate(primary):
        for j, b in enumerate(primary):
            if j <= i or a["tier"] == b["tier"]:
                continue
            s1, e1 = round(a["start"], 3), round(a["end"], 3)
            s2, e2 = round(b["start"], 3), round(b["end"], 3)
            matches = []
            if s1 == s2: matches.append(f"start==start ({s1})")
            if s1 == e2: matches.append(f"start==end ({s1})")
            if e1 == s2: matches.append(f"end==start ({e1})")
            if e1 == e2: matches.append(f"end==end ({e1})")
            if matches:
                shared.append(f"  {a['tier']}[{s1}-{e1}] x {b['tier']}[{s2}-{e2}]: {', '.join(matches)}")

    if shared:
        print(f"FAIL: {len(shared)} shared boundary pair(s)")
        for s in shared[:20]:
            print(s)
        if len(shared) > 20:
            print(f"  ... and {len(shared) - 20} more")
    else:
        print("PASS: No shared boundaries!")

    # 3. Verify against test JSON if provided
    if json_path and os.path.exists(json_path):
        print(f"\n{'='*60}")
        print(f"CHECK 3: Original overlaps from {os.path.basename(json_path)}")
        print(f"{'='*60}")
        with open(json_path) as f:
            data = json.load(f)

        raw = data.get("overlaps", [])
        pairs = []
        i = 0
        while i < len(raw) - 1:
            a, b = raw[i], raw[i + 1]
            sa = time_to_seconds(a["start_time"])
            ea = time_to_seconds(a["end_time"])
            sb = time_to_seconds(b["start_time"])
            eb = time_to_seconds(b["end_time"])
            if abs(sa - sb) < 0.001 and abs(ea - eb) < 0.001:
                pairs.append({
                    "tier_a": a["tier_name"], "tier_b": b["tier_name"],
                    "start": sa, "end": ea, "label": a["start_time"],
                })
                i += 2
            else:
                i += 1

        still = []
        for pair in pairs:
            a_rows = [r for r in primary if r["tier"] == pair["tier_a"]
                      and r["start"] < pair["end"] and r["end"] > pair["start"]]
            b_rows = [r for r in primary if r["tier"] == pair["tier_b"]
                      and r["start"] < pair["end"] and r["end"] > pair["start"]]
            for a in a_rows:
                for b in b_rows:
                    if max(a["start"], b["start"]) < min(a["end"], b["end"]):
                        still.append(pair)
                        break
                else:
                    continue
                break

        print(f"Original overlaps: {len(pairs)}")
        print(f"Resolved: {len(pairs) - len(still)}")
        print(f"Still present: {len(still)}")
        if still:
            print("FAIL: These overlaps remain:")
            for p in still:
                print(f"  {p['tier_a']} x {p['tier_b']} @ {p['label']}")
        else:
            print(f"PASS: All {len(pairs)} original overlaps resolved!")

    # Summary
    print(f"\n{'='*60}")
    total_issues = len(overlaps) + len(shared)
    if total_issues == 0:
        print("ALL CHECKS PASSED")
    else:
        print(f"ISSUES FOUND: {len(overlaps)} overlaps, {len(shared)} shared boundaries")
    print(f"{'='*60}")


if __name__ == "__main__":
    main()

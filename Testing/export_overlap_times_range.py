import json
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parents[1]
INPUT_DIR = BASE_DIR / "Input"
TESTING_DIR = BASE_DIR / "Testing"


def resolve_io_paths() -> tuple[Path, Path, Path]:
    txt_files = sorted(INPUT_DIR.glob("*.txt"))
    if not txt_files:
        raise FileNotFoundError(f"No .txt files found in: {INPUT_DIR}")
    if len(txt_files) > 1:
        names = ", ".join(path.name for path in txt_files)
        raise RuntimeError(
            f"Multiple .txt files found in {INPUT_DIR}. Keep one file or update selection logic: {names}"
        )

    transcript_path = txt_files[0]
    stem = transcript_path.stem

    selection_candidate = INPUT_DIR / f"{stem}-tier_selection.json"
    selection_path = selection_candidate if selection_candidate.exists() else INPUT_DIR / "tier_selection.json"
    if not selection_path.exists():
        raise FileNotFoundError(
            f"Selection JSON not found. Expected either {selection_candidate.name} or tier_selection.json in {INPUT_DIR}"
        )

    output_path = TESTING_DIR / f"{stem}-overlap-times-ranges.json"
    return selection_path, transcript_path, output_path


def seconds_to_hh_mm_ss_mmm(total_seconds: float) -> str:
    """Format seconds as HH-MM-SS.mmm (example: 00-00-00.000)."""
    ms_total = int(round(float(total_seconds) * 1000))
    hours = ms_total // 3_600_000
    remainder = ms_total % 3_600_000
    minutes = remainder // 60_000
    remainder %= 60_000
    seconds = remainder // 1000
    milliseconds = remainder % 1000
    return f"{hours:02d}-{minutes:02d}-{seconds:02d}.{milliseconds:03d}"


def load_selected_tiers(selection_path: Path) -> list[str]:
    with selection_path.open("r", encoding="utf-8") as file:
        payload = json.load(file)

    tiers = payload.get("to_be_processed_tier") or payload.get("tiers") or []
    return [str(tier).strip() for tier in tiers if str(tier).strip()]


def load_intervals_by_tier(transcript_path: Path, selected_tiers: list[str]) -> dict[str, list[tuple[float, float]]]:
    selected = set(selected_tiers)
    intervals_by_tier = {tier: [] for tier in selected_tiers}

    with transcript_path.open("r", encoding="utf-8") as file:
        for raw_line in file:
            cols = raw_line.rstrip("\n").split("\t")
            if len(cols) < 4:
                continue

            tier_name = cols[0].strip()
            if tier_name not in selected:
                continue

            try:
                start = float(cols[2])
                end = float(cols[3])
            except ValueError:
                continue

            if end <= start:
                continue

            intervals_by_tier[tier_name].append((start, end))

    for tier in intervals_by_tier:
        intervals_by_tier[tier].sort(key=lambda iv: (iv[0], iv[1]))

    return intervals_by_tier


def merge_intervals(intervals: list[tuple[float, float]]) -> list[tuple[float, float]]:
    if not intervals:
        return []

    sorted_intervals = sorted(intervals, key=lambda iv: (iv[0], iv[1]))
    merged: list[list[float]] = [[sorted_intervals[0][0], sorted_intervals[0][1]]]

    for start, end in sorted_intervals[1:]:
        if start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])

    return [(start, end) for start, end in merged]


def find_overlap_ranges_by_tier(intervals_by_tier: dict[str, list[tuple[float, float]]]) -> dict[str, list[tuple[float, float]]]:
    tiers = list(intervals_by_tier.keys())
    overlaps_by_tier = {tier: [] for tier in tiers}

    for i in range(len(tiers)):
        left_tier = tiers[i]
        left_intervals = intervals_by_tier[left_tier]

        for j in range(i + 1, len(tiers)):
            right_tier = tiers[j]
            right_intervals = intervals_by_tier[right_tier]

            a = 0
            b = 0
            while a < len(left_intervals) and b < len(right_intervals):
                left_start, left_end = left_intervals[a]
                right_start, right_end = right_intervals[b]

                overlap_start = max(left_start, right_start)
                overlap_end = min(left_end, right_end)
                if overlap_start < overlap_end:
                    overlaps_by_tier[left_tier].append((overlap_start, overlap_end))
                    overlaps_by_tier[right_tier].append((overlap_start, overlap_end))

                if left_end <= right_end:
                    a += 1
                else:
                    b += 1

    for tier in overlaps_by_tier:
        overlaps_by_tier[tier] = merge_intervals(overlaps_by_tier[tier])

    return overlaps_by_tier


def build_output_rows(overlaps_by_tier: dict[str, list[tuple[float, float]]]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for tier_name, intervals in overlaps_by_tier.items():
        for start, end in intervals:
            rows.append(
                {
                    "tier_name": tier_name,
                    "start_time": seconds_to_hh_mm_ss_mmm(start),
                    "end_time": seconds_to_hh_mm_ss_mmm(end),
                }
            )
    rows.sort(key=lambda row: (row["start_time"], row["end_time"], row["tier_name"]))
    return rows


def main() -> None:
    selection_path, transcript_path, output_path = resolve_io_paths()

    selected_tiers = load_selected_tiers(selection_path)
    intervals_by_tier = load_intervals_by_tier(transcript_path, selected_tiers)
    overlaps_by_tier = find_overlap_ranges_by_tier(intervals_by_tier)
    output_rows = build_output_rows(overlaps_by_tier)

    result = {
        "selection_file": str(selection_path.relative_to(BASE_DIR)),
        "input_file": str(transcript_path.relative_to(BASE_DIR)),
        "selected_tiers": selected_tiers,
        "overlaps": output_rows,
    }

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as file:
        json.dump(result, file, indent=2, ensure_ascii=False)

    print(f"Saved overlap ranges to: {output_path}")
    print(f"Total overlap entries: {len(output_rows)}")


if __name__ == "__main__":
    main()

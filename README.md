# ELAN Annotation Overlap Processor

Python utilities for cleaning ELAN tab-delimited exports by resolving overlaps between speaker tiers, writing overlap/crosstalk segments to helper tiers, and producing transformed files ready to import back into ELAN.

## What this project does

- Processes ELAN exported `.txt` (tab-delimited) annotation files from the `Input/` folder.
- Detects overlaps between selected primary tiers.
- Splits overlapping regions into helper tiers (for example `PE-crosstalk`).
- Adds a configurable boundary gap to avoid touching timestamps.
- Enforces unique start/end boundaries across primary tiers.
- Optionally removes very short annotations.
- Writes transformed files to `Output/*-transformed.txt`.

## Project structure

```text
New_elan/
├── Main.py                           # Main processing pipeline
├── select_tiers.py                   # Interactive tier-selection wizard
├── verify_overlaps.py                # Post-transform overlap verification
├── Input/                            # Source .txt/.eaf + tier_selection.json
├── Output/                           # Generated transformed files
└── Testing/
    └── export_overlap_times_range.py # Exports overlap ranges JSON for testing
```

## Requirements

- Python 3.9+
- Packages:
  - `pandas`
  - `numpy`
  - `questionary`

Install dependencies:

```bash
pip install pandas numpy questionary
```

## Quick start

1. Put ELAN exported `.txt` file(s) in `Input/`.
2. (Recommended) Put matching `.eaf` file(s) in `Input/` so tier stats can be discovered.
3. Run:

```bash
python Main.py
```

4. On first run (or if no `Input/tier_selection.json` exists), an interactive wizard will:
   - ask for gap size (seconds),
   - ask for minimum annotation duration,
   - let you choose which tiers to process,
   - ask how to handle crosstalk tiers,
   - save settings to `Input/tier_selection.json`.
5. Transformed output is written to `Output/<input-name>-transformed.txt`.

## Configuration (`Input/tier_selection.json`)

The main script reads this file automatically. Common fields:

- `tiers`: tiers selected for processing
- `gap_size`: boundary buffer in seconds (example: `0.01`)
- `min_annotation_duration`: remove annotations shorter than this value (seconds)
- `crosstalk_handling_mode`:
  - `auto_detect_append`: use existing `-crosstalk`/`-overlap` tiers when available
  - `always_create_new`: always create new `-crosstalk` target tiers

## Other scripts

### `select_tiers.py`

Runs the tier-selection flow standalone and writes `Input/tier_selection.json`.

```bash
python select_tiers.py
```

### `verify_overlaps.py`

Checks transformed output for:

- remaining overlaps between primary tiers,
- shared start/end boundaries,
- optional comparison against a testing JSON file.

Examples:

```bash
python verify_overlaps.py
python verify_overlaps.py Output/CKC-PE-Pratyush-transformed.txt
python verify_overlaps.py Output/CKC-PE-Pratyush-transformed.txt Testing/CKC-PE-Pratyush-overlap-times-ranges.json
```

### `Testing/export_overlap_times_range.py`

Creates overlap-range JSON from selected tiers and input transcript (useful for validation workflows).

```bash
python Testing/export_overlap_times_range.py
```

## Input format expectations

Each annotation line in input `.txt` is expected as tab-separated columns:

`Tier <tab> Participant <tab> Start <tab> End <tab> Duration <tab> Text`

Notes:

- Invalid/malformed lines are skipped.
- Duration is recalculated on output from `End - Start`.

## Importing back into ELAN

After processing, import transformed files in ELAN:

`File -> Import -> CSV / Tab-delimited text`


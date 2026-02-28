# ltspice-fom-sweeper

Batch-run LTspice TRAN + NOISE testbenches from Python, automatically rename and merge the generated logs, parse `.step` + `Measurement:` results, and compute a Figure of Merit (FoM) table for quick sweep analysis.

## What this does
- Runs LTspice in batch mode (`-b`) for paired TRAN and NOISE simulations
- Renames `.log` / `.raw` outputs to avoid overwriting between runs
- Merges NOISE measurements into the corresponding TRAN log
- Parses `.step` parameters and `Measurement:` blocks
- Computes FoM (and optional “bonus FoM”) and writes an aligned results table

## Requirements
- Windows + LTspice installed
- Python 3.x (no external dependencies)

## Usage
1. Open `ltspice_fom_sweeper.py` and set:
   - LTspice executable path
   - your `.asc` testbench paths (TRAN + NOISE)
   - any spec constants used for FoM
2. Run:
```bash
python ltspice_fom_sweeper.py
````

## Output
The script generates renamed logs/RAWs and a combined log plus a results table file (FoM per sweep point).

## Notes
This repo does not include LTspice schematics by default. Add your `.asc` files locally and update the paths in the script.

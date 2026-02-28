import subprocess
import time
import re
import math
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, Any, Optional, List, Tuple

# =========================================================
# USER CONFIG
# =========================================================
LT = r"C:\Program Files\ADI\LTspice\LTspice.exe"

# Separate schematics
TB_TRAN_A  = Path(r"hw2_python_tran_A.asc")
TB_TRAN_B  = Path(r"hw2_python_tran_B.asc")
TB_NOISE_A = Path(r"hw2_python_noise_A.asc")
TB_NOISE_B = Path(r"hw2_python_noise_B.asc")

RUN_B = False            # set True if you want to run stage B too
TIMEOUT_WARN_S = 20      # warn after this time, but keep waiting (no abort)

# ================== SPECS / FoM SETTINGS ==================
SNR_SPEC_DB: float = 71.56
FOM_SPEC_DB: float = 174.0
BONUS_DB: float = 0.05
ASETTLE_SPEC_DB: Optional[float] = 57.0
# =========================================================


# =========================================================
# LTspice runner utilities
# =========================================================
def run_and_rename(asc: Path, tag: str, timeout_warn_s: int = 20) -> Path:
    """
    Run LTspice batch. Warn after timeout_warn_s but keep waiting.
    Rename produced .log/.raw to include tag + timestamp.
    Return renamed .log path.
    """
    ts = time.strftime("%Y%m%d_%H%M%S")
    base = asc.with_suffix("")
    d = asc.parent

    p = subprocess.Popen([LT, "-b", "-Run", str(asc)])
    try:
        p.wait(timeout=timeout_warn_s)
    except subprocess.TimeoutExpired:
        print(f"[WARN] {asc.name} ({tag}) still running after {timeout_warn_s}s. Continuing to wait (no abort).")
        p.wait()

    if p.returncode not in (0, None):
        print(f"[WARN] {asc.name} ({tag}) exited with return code {p.returncode}")

    src_log = d / (base.name + ".log")
    if not src_log.exists():
        raise FileNotFoundError(f"No .log produced for {asc}")

    renamed_log = d / f"{base.name}_{tag}_{ts}.log"
    src_log.rename(renamed_log)

    src_raw = d / (base.name + ".raw")
    if src_raw.exists():
        src_raw.rename(d / f"{base.name}_{tag}_{ts}.raw")

    return renamed_log


def run_two_in_parallel(job1, job2, timeout_warn_s: int = 20) -> Dict[str, Optional[Path]]:
    """
    Run exactly two (tag, asc) jobs in parallel, return dict tag->logpath (or None on failure).
    """
    results: Dict[str, Optional[Path]] = {}
    with ThreadPoolExecutor(max_workers=2) as ex:
        fut_map = {
            ex.submit(run_and_rename, job1[1], job1[0], timeout_warn_s): job1[0],
            ex.submit(run_and_rename, job2[1], job2[0], timeout_warn_s): job2[0],
        }
        for fut in as_completed(fut_map):
            tag = fut_map[fut]
            try:
                results[tag] = fut.result()
                print(f"[DONE] {tag}: {results[tag]}")
            except Exception as e:
                results[tag] = None
                print(f"[FAIL] {tag}: {e}")
    return results


def combine_pair(tran_log: Path, noise_log: Path, out_name: str) -> Path:
    """
    Create one combined log for a pair (tran + noise).
    Only appends the 'Measurement:' section from the noise log.
    """
    out_path = tran_log.with_name(out_name)

    tran_txt = tran_log.read_text(errors="ignore")
    noise_txt = noise_log.read_text(errors="ignore")

    i = noise_txt.find("Measurement:")
    noise_meas = noise_txt[i:] if i != -1 else "\n\n[No Measurement: section found in noise log]\n"

    out_path.write_text(tran_txt.rstrip() + "\n\n" + noise_meas.strip() + "\n", encoding="utf-8")
    return out_path


# =========================================================
# Log parsing + FoM table
# =========================================================
NUM_RE = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")

def _to_float(s: str) -> Optional[float]:
    try:
        return float(s)
    except Exception:
        return None


def parse_step_lines(text: str) -> List[Dict[str, Any]]:
    """
    Parses lines like:
      .step Ib_main=... Cload=... ScaleA=... ScaleB=... InputKnob=...
    """
    steps: List[Dict[str, Any]] = []
    for line in text.splitlines():
        line_str = line.strip()
        if not line_str.lower().startswith(".step"):
            continue
        kv = re.findall(r"(\w+)=([^\s]+)", line_str)
        if not kv:
            continue
        d: Dict[str, Any] = {}
        for k, v in kv:
            k2 = k.lower()
            d[k2] = v
            fv = _to_float(v)
            if fv is not None:
                d[k2 + "_f"] = fv
        steps.append(d)
    return steps


def parse_measurements(text: str) -> Dict[str, Dict[int, Optional[float]]]:
    meas: Dict[str, Dict[int, Optional[float]]] = {}
    current: Optional[str] = None

    for line in text.splitlines():
        m = re.match(r"^\s*Measurement:\s*(\S+)", line)
        if m:
            current = m.group(1).strip().lower()
            meas.setdefault(current, {})
            continue

        if current is None:
            continue

        md = re.match(r"^\s*(\d+)\s+(\S+)", line)
        if not md:
            continue

        step = int(md.group(1))
        val = md.group(2)

        if val.lower().startswith("fail"):
            meas[current][step] = None
        else:
            fv = _to_float(val)
            if fv is not None:
                meas[current][step] = fv

    return meas


def compute_fom_db(pavg_uw: float, tau_s: float, snr_db: float) -> Tuple[float, float]:
    p_w = pavg_uw * 1e-6
    snr_lin = 10.0 ** (snr_db / 20.0)
    fomlin = (2.0 * math.pi) * p_w * tau_s / (snr_lin ** 2)
    fom_db = -10.0 * math.log10(fomlin)
    return fom_db, (fom_db + BONUS_DB)


def write_fom_table_from_text(text: str, out_path: Path) -> None:
    """
    Reads the combined LTspice log text and writes a aligned table + summary
    """
    if not text.strip():
        raise RuntimeError("Empty log text; cannot parse.")

    # If no Measurement blocks, fall back to one-line mode
    if "Measurement:" not in text:
        nums = NUM_RE.findall(text)
        if len(nums) < 4:
            raise RuntimeError("No 'Measurement:' blocks and could not find 4 numbers for one-line mode.")
        p_uW, t40_in, t4869_in, snr_db = map(float, nums[:4])

        if max(abs(t40_in), abs(t4869_in)) < 1e-3:
            t40_s, t4869_s = t40_in, t4869_in
            time_mode = "seconds"
        else:
            t40_s, t4869_s = t40_in * 1e-6, t4869_in * 1e-6
            time_mode = "microseconds"

        tau_s = t4869_s - t40_s
        if tau_s <= 0:
            raise RuntimeError("Need T4869 > T40 to compute tau.")

        fom_db, fom_db_bonus = compute_fom_db(p_uW, tau_s, snr_db)
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(f"time units assumed: {time_mode}\n")
            f.write("P_uW\tT40_us\tT4869_us\ttau_us\tSNR_dB\tFoMdB\tFoMdB_bonus\n")
            f.write(f"{p_uW:g}\t{t40_s*1e6:g}\t{t4869_s*1e6:g}\t{tau_s*1e6:g}\t{snr_db:g}\t{fom_db:g}\t{fom_db_bonus:g}\n")
        return

    steps = parse_step_lines(text)
    meas = parse_measurements(text)

    # number of steps
    max_meas_step = 0
    for d in meas.values():
        if d:
            max_meas_step = max(max_meas_step, max(d.keys()))
    nsteps = max(len(steps), max_meas_step)

    def mget(name: str, step: int) -> Optional[float]:
        return meas.get(name, {}).get(step, None)

    cols = [
        "step",
        "ib_main", "cload", "scalea", "scaleb", "inputknob",
        "pavg_uW",
        "t40_us", "t4869_us", "tau_us",
        "snr_dB",
        "asettle_dB",
        "FoMdB_no_bonus", "FoMdB_with_bonus",
        "snr_ok", "fom_ok_with_bonus", "asettle_ok"
    ]

    rows: List[Dict[str, Any]] = []
    best = None
    best_meeting = None

    for s in range(1, nsteps + 1):
        sp = steps[s - 1] if (s - 1) < len(steps) else {}

        ib_main   = sp.get("ib_main", "")
        cload     = sp.get("cload", "")
        scalea    = sp.get("scalea", "")
        scaleb    = sp.get("scaleb", "")
        inputknob = sp.get("inputknob", "")

        pavg_uW = mget("pavg_uw", s)
        t40     = mget("t40_abs", s)
        t4869   = mget("t4869_abs", s)
        tau     = mget("t869", s)

        if tau is None and (t40 is not None) and (t4869 is not None):
            tau = t4869 - t40

        snr_db     = mget("snr_db", s)
        asettle_db = mget("asettle_db", s)

        fom_db = None
        fom_db_bonus = None
        if (pavg_uW is not None) and (tau is not None) and (snr_db is not None) and (tau > 0):
            fom_db, fom_db_bonus = compute_fom_db(pavg_uW, tau, snr_db)

        snr_ok = (snr_db is not None) and (snr_db >= SNR_SPEC_DB)
        fom_ok_with = (fom_db_bonus is not None) and (fom_db_bonus >= FOM_SPEC_DB)
        if ASETTLE_SPEC_DB is None:
            asettle_ok = True
        else:
            asettle_ok = (asettle_db is not None) and (asettle_db >= ASETTLE_SPEC_DB)

        row = {
            "step": s,
            "ib_main": ib_main,
            "cload": cload,
            "scalea": scalea,
            "scaleb": scaleb,
            "inputknob": inputknob,
            "pavg_uW": pavg_uW,
            "t40_us": (t40 * 1e6) if t40 is not None else None,
            "t4869_us": (t4869 * 1e6) if t4869 is not None else None,
            "tau_us": (tau * 1e6) if tau is not None else None,
            "snr_dB": snr_db,
            "asettle_dB": asettle_db,
            "FoMdB_no_bonus": fom_db,
            "FoMdB_with_bonus": fom_db_bonus,
            "snr_ok": snr_ok,
            "fom_ok_with_bonus": fom_ok_with,
            "asettle_ok": asettle_ok,
        }
        rows.append(row)

        if fom_db_bonus is not None:
            if (best is None) or (fom_db_bonus > best[0]):
                best = (fom_db_bonus, s, row)
            if snr_ok and asettle_ok:
                if (best_meeting is None) or (fom_db_bonus > best_meeting[0]):
                    best_meeting = (fom_db_bonus, s, row)

    def fmt(x: Any) -> str:
        if x is None:
            return "NA"
        if isinstance(x, bool):
            return "YES" if x else "NO"
        if isinstance(x, int):
            return str(x)
        if isinstance(x, float):
            return f"{x:.6g}"
        return str(x)

    def trunc(s: str, maxlen: int) -> str:
        if len(s) <= maxlen:
            return s
        if maxlen <= 3:
            return s[:maxlen]
        return s[:maxlen - 3] + "..."

    table_rows: List[List[str]] = [cols[:]]
    for row in rows:
        table_rows.append([fmt(row.get(c, "")) for c in cols])

    MAX_COL_WIDTH = 18
    widths: List[int] = []
    for j, c in enumerate(cols):
        w = max(len(r[j]) for r in table_rows)
        widths.append(min(max(w, len(c)), MAX_COL_WIDTH))

    def format_line(cells: List[str]) -> str:
        out = []
        for s, w in zip(cells, widths):
            ss = trunc(s, w)
            out.append(ss.ljust(w))
        return "  ".join(out)

    sep_line = "-" * len(format_line(["-" * w for w in widths]))

    computed = sum(1 for r in rows if r["FoMdB_with_bonus"] is not None)
    met_snr = sum(1 for r in rows if r["snr_ok"])
    met_fom = sum(1 for r in rows if r["fom_ok_with_bonus"])
    met_as = sum(1 for r in rows if r["asettle_ok"]) if ASETTLE_SPEC_DB is not None else None

    with open(out_path, "w", encoding="utf-8") as f:
        def w(line: str = "") -> None:
            f.write(line + "\n")

        w(f"Output file: {out_path}")
        w("")
        w(format_line(table_rows[0]))
        w(sep_line)
        for r in table_rows[1:]:
            w(format_line(r))

        w("")
        w("--- Summary ---")
        w(f"Steps found: {nsteps}")
        w(f"FoM computed: {computed}")
        w(f"Meet SNR >= {SNR_SPEC_DB:g} dB: {met_snr}")
        w(f"Meet FoM(with bonus) >= {FOM_SPEC_DB:g} dB: {met_fom}")
        if ASETTLE_SPEC_DB is not None and met_as is not None:
            w(f"Meet Asettle >= {ASETTLE_SPEC_DB:g} dB: {met_as}")

        if best is not None:
            _, s, r = best
            w("")
            w("Best FoM (no filtering):")
            w(
                f"  step {s}: FoMdB_with_bonus={r['FoMdB_with_bonus']:.6g}, "
                f"P_uW={r['pavg_uW']:.6g}, tau_us={r['tau_us']:.6g}, SNR_dB={r['snr_dB']:.6g}"
            )

        if best_meeting is not None:
            _, s, r = best_meeting
            w("")
            w("Best FoM (meeting SNR and Asettle if enabled):")
            w(
                f"  step {s}: FoMdB_with_bonus={r['FoMdB_with_bonus']:.6g}, "
                f"P_uW={r['pavg_uW']:.6g}, tau_us={r['tau_us']:.6g}, SNR_dB={r['snr_dB']:.6g}"
            )
        else:
            w("")
            w("No step both had FoM computed and met SNR (and Asettle if enabled).")


# =========================================================
# End-to-end pipeline (run -> combine -> parse table)
# =========================================================
def run_stage(label: str, tran_tb: Path, noise_tb: Path, timeout_warn_s: int) -> Tuple[Optional[Path], Optional[Path], Optional[Path], Optional[Path]]:
    """
    Runs (tran + noise) in parallel.
    Returns (tran_log, noise_log, combined_log, results_log)
    """
    print(f"\n=== {label}: ({tran_tb.stem} + {noise_tb.stem}) in parallel ===")
    stage = run_two_in_parallel((f"tran{label}", tran_tb), (f"noise{label}", noise_tb), timeout_warn_s=timeout_warn_s)

    tran_log = stage.get(f"tran{label}")
    noise_log = stage.get(f"noise{label}")

    combined_log = None
    results_log = None

    if tran_log and noise_log:
        combined_log = combine_pair(tran_log, noise_log, out_name=tran_log.stem + f"_COMBINED_{label}.log")
        print(f"[OK] Combined {label}: {combined_log}")

        text = combined_log.read_text(errors="ignore")
        results_log = combined_log.with_name(f"{combined_log.stem}_results{combined_log.suffix}")
        write_fom_table_from_text(text, results_log)
        print(f"[OK] Results {label}:  {results_log}")
    else:
        print(f"[SKIP] Combined/Results {label} (missing tran or noise log)")

    return tran_log, noise_log, combined_log, results_log


def main() -> None:
    a_tran, a_noise, a_comb, a_res = run_stage("A", TB_TRAN_A, TB_NOISE_A, TIMEOUT_WARN_S)

    print("\n--- Stage A outputs ---")
    print("TRAN A log:     ", a_tran)
    print("NOISE A log:    ", a_noise)
    print("COMBINED A log: ", a_comb)
    print("RESULTS A log:  ", a_res)

    if RUN_B:
        b_tran, b_noise, b_comb, b_res = run_stage("B", TB_TRAN_B, TB_NOISE_B, TIMEOUT_WARN_S)
        print("\n--- Stage B outputs ---")
        print("TRAN B log:     ", b_tran)
        print("NOISE B log:    ", b_noise)
        print("COMBINED B log: ", b_comb)
        print("RESULTS B log:  ", b_res)


if __name__ == "__main__":
    main()

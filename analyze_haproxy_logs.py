#!/usr/bin/env python3
import argparse
import csv
import math
import os
import re
from dataclasses import dataclass
from pathlib import Path
from statistics import mean
from typing import Dict, Iterable, List, Optional, Tuple

# Matches our machine-readable format lines like:
# ts=[21/Dec/2025:20:26:42.231] fe=fe_http be=be_backends srv=srv1 st=200 tr=31 ...
KV_RE = re.compile(r'(\b[a-zA-Z_]+)=(".*?"|\S+)')

# Detect common HAProxy non-request log prefixes (NOTICE/WARNING/ALERT etc.)
NON_REQUEST_RE = re.compile(r'^\[(NOTICE|WARNING|ALERT|INFO|ERR|CRIT)\]')

# Extract timestamp from ts=[21/Dec/2025:20:26:42.231]
TS_RE = re.compile(
    r'ts=\[?(?P<dd>\d{2})/(?P<mon>[A-Za-z]{3})/(?P<yyyy>\d{4}):'
    r'(?P<hh>\d{2}):(?P<mm>\d{2}):(?P<ss>\d{2})'
    r'(?:\.(?P<ms>\d{1,3}))?'
    r'(?:\s?(?P<tz>[+-]\d{4}))?'
    r'\]?'
)


MONTHS = {
    "Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
    "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12
}

@dataclass
class Req:
    ts_epoch: Optional[float]
    srv: str
    st: int
    tr_ms: float
    path: str

def parse_ts_to_epoch(line: str) -> Optional[float]:
    """
    Parses timestamps like:
      ts=24/Dec/2025:18:29:33.453
      ts=[24/Dec/2025:18:29:33.453]
      ts=24/Dec/2025:18:29:33.453 +0200
    """
    m = TS_RE.search(line)
    if not m:
        return None

    dd = int(m.group("dd"))
    mon = m.group("mon")
    yyyy = int(m.group("yyyy"))
    hh = int(m.group("hh"))
    mm = int(m.group("mm"))
    ss = int(m.group("ss"))
    ms = m.group("ms")
    tz = m.group("tz")

    if mon not in MONTHS:
        return None

    us = (int(ms) if ms else 0) * 1000

    import datetime
    dt = datetime.datetime(yyyy, MONTHS[mon], dd, hh, mm, ss, us)

    if tz:
        sign = 1 if tz[0] == "+" else -1
        tzh = int(tz[1:3])
        tzm = int(tz[3:5])
        offset = datetime.timedelta(hours=tzh, minutes=tzm) * sign
        dt = dt.replace(tzinfo=datetime.timezone(offset))
        return dt.timestamp()

    return dt.timestamp()

def parse_kv_line(line: str) -> Dict[str, str]:
    kv = {}
    for k, v in KV_RE.findall(line):
        if v.startswith('"') and v.endswith('"'):
            v = v[1:-1]
        kv[k] = v
    return kv

def is_request_line(line: str) -> bool:
    if NON_REQUEST_RE.match(line.strip()):
        return False
    # Must contain our mandatory keys
    return "ts=" in line and "srv=" in line and ("tr=" in line or "tt=" in line) and "st=" in line

def should_exclude_path(path: str, exclude_prefixes: List[str]) -> bool:
    if not path:
        return False
    # Normalize: path may include query already; we only care about path part
    p = path.strip()
    for pref in exclude_prefixes:
        if p.startswith(pref):
            return True
    return False

def percentile(sorted_vals: List[float], p: float) -> float:
    """Nearest-rank percentile (p in [0,100]) on a sorted list."""
    if not sorted_vals:
        return float("nan")
    if p <= 0:
        return sorted_vals[0]
    if p >= 100:
        return sorted_vals[-1]
    k = math.ceil((p / 100.0) * len(sorted_vals)) - 1
    k = max(0, min(k, len(sorted_vals) - 1))
    return sorted_vals[k]

def jain_fairness(counts: List[int]) -> float:
    if not counts:
        return float("nan")
    s = sum(counts)
    ss = sum(c * c for c in counts)
    if ss == 0:
        return float("nan")
    n = len(counts)
    return (s * s) / (n * ss)

def coeff_variation(counts: List[int]) -> float:
    if not counts:
        return float("nan")
    m = sum(counts) / len(counts)
    if m == 0:
        return float("nan")
    var = sum((c - m) ** 2 for c in counts) / len(counts)
    return math.sqrt(var) / m

def read_requests_from_file(
    path: Path,
    exclude_prefixes: List[str],
    time_field: str = "tr"
) -> List[Req]:
    """
    Parse requests from a haproxy log file.
    time_field: "tr" for HTTP total request time (ms) or "tt" for TCP total session time (ms).
    """
    reqs: List[Req] = []
    with path.open("r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            if not is_request_line(line):
                continue

            kv = parse_kv_line(line)
            # Path can be absent depending on log-format; we named it path=%HP
            path_val = kv.get("path", "")
            if should_exclude_path(path_val, exclude_prefixes):
                continue

            srv = kv.get("srv", "unknown")
            st_raw = kv.get("st", "0")
            # time field
            t_raw = kv.get(time_field, None)
            if t_raw is None:
                # allow TCP mode if tt present
                if time_field == "tr" and "tt" in kv:
                    t_raw = kv.get("tt")
                else:
                    continue

            try:
                st = int(st_raw)
            except ValueError:
                continue

            try:
                t_ms = float(t_raw)
            except ValueError:
                continue

            ts_epoch = parse_ts_to_epoch(line)

            reqs.append(Req(ts_epoch=ts_epoch, srv=srv, st=st, tr_ms=t_ms, path=path_val))
    return reqs

def summarize(reqs: List[Req]) -> Dict[str, object]:
    total = len(reqs)
    if total == 0:
        return {
            "requests": 0,
            "rps": float("nan"),
            "errors_5xx": 0,
            "error_rate_5xx": float("nan"),
            "lat_mean_ms": float("nan"),
            "lat_p50_ms": float("nan"),
            "lat_p95_ms": float("nan"),
            "lat_p99_ms": float("nan"),
            "lat_max_ms": float("nan"),
            "duration_s": float("nan"),
            "unique_servers": 0,
            "jain_fairness": float("nan"),
            "cv_imbalance": float("nan"),
        }

    times = [r.tr_ms for r in reqs]
    times_sorted = sorted(times)

    errors_5xx = sum(1 for r in reqs if 500 <= r.st <= 599)
    error_rate_5xx = errors_5xx / total

    # duration from timestamps if present
    ts = [r.ts_epoch for r in reqs if r.ts_epoch is not None]
    duration_s = float("nan")
    rps = float("nan")
    if len(ts) >= 2:
        duration_s = max(ts) - min(ts)
        if duration_s > 0:
            rps = total / duration_s

    # per-server counts
    per_srv: Dict[str, int] = {}
    for r in reqs:
        per_srv[r.srv] = per_srv.get(r.srv, 0) + 1

    counts = list(per_srv.values())

    return {
        "requests": total,
        "rps": rps,
        "errors_5xx": errors_5xx,
        "error_rate_5xx": error_rate_5xx,
        "lat_mean_ms": mean(times),
        "lat_p50_ms": percentile(times_sorted, 50),
        "lat_p95_ms": percentile(times_sorted, 95),
        "lat_p99_ms": percentile(times_sorted, 99),
        "lat_max_ms": times_sorted[-1],
        "duration_s": duration_s,
        "unique_servers": len(per_srv),
        "jain_fairness": jain_fairness(counts),
        "cv_imbalance": coeff_variation(counts),
    }

def write_csv_summary(out_path: Path, rows: List[Dict[str, object]]) -> None:
    if not rows:
        return
    fieldnames = list(rows[0].keys())
    with out_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(rows)

def write_csv_per_server(out_path: Path, file_name: str, reqs: List[Req]) -> None:
    per_srv: Dict[str, int] = {}
    for r in reqs:
        per_srv[r.srv] = per_srv.get(r.srv, 0) + 1
    rows = [{"file": file_name, "srv": srv, "requests": cnt} for srv, cnt in sorted(per_srv.items())]
    with out_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["file", "srv", "requests"])
        w.writeheader()
        w.writerows(rows)

def collect_log_files(input_path: Path) -> List[Path]:
    if input_path.is_file():
        return [input_path]
    files = sorted([p for p in input_path.rglob("*.log") if p.is_file()])
    return files

def main():
    ap = argparse.ArgumentParser(description="Parse HAProxy logs (custom log-format) and compute statistics.")
    ap.add_argument("input", type=str, help="Path to a .log file or a directory containing .log files")
    ap.add_argument("--outdir", type=str, default="results_out", help="Output directory for CSVs")
    ap.add_argument("--exclude", type=str, default="/stats", help="Comma-separated path prefixes to exclude (e.g. /stats,/metrics)")
    ap.add_argument("--time-field", type=str, default="tr", choices=["tr", "tt"], help="Use 'tr' (HTTP request time) or 'tt' (TCP session time)")
    args = ap.parse_args()

    input_path = Path(args.input)
    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)

    exclude_prefixes = [x.strip() for x in args.exclude.split(",") if x.strip()]

    log_files = collect_log_files(input_path)
    if not log_files:
        print(f"No .log files found under: {input_path}")
        return

    summary_rows: List[Dict[str, object]] = []

    for lf in log_files:
        reqs = read_requests_from_file(lf, exclude_prefixes=exclude_prefixes, time_field=args.time_field)
        s = summarize(reqs)
        s = {"file": lf.name, **s}
        summary_rows.append(s)

        # per-server distribution file per input
        write_csv_per_server(outdir / f"{lf.stem}_per_server.csv", lf.name, reqs)

    write_csv_summary(outdir / "summary.csv", summary_rows)

    print(f"Processed {len(log_files)} log file(s).")
    print(f"Saved: {outdir / 'summary.csv'}")
    print(f"Saved per-server CSV(s): {outdir}")

if __name__ == "__main__":
    main()

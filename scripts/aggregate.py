#!/usr/bin/env python3
"""Build summaries/latest.csv and summaries/leaderboard.md from results/**/*.json.

Stdlib only. Every number in the summaries comes straight from the raw result
JSON files, so the tables are never hand-edited.

Usage:
  python3 scripts/aggregate.py [--results results] [--out summaries]
"""
import argparse
import csv
import glob
import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SIZES = ["2k", "8k", "32k", "64k", "128k"]

CSV_COLUMNS = [
    "date_local", "status", "machine_id", "chip", "memory_gib", "arch", "macos_version", "macos_build",
    "iogpu_wired_limit_mb", "runtime", "runtime_version", "runtime_commit", "model_name", "quant", "draft_model",
    "kv_cache", "server_flags", "harness_version", "prompt_suite_version", "test_case", "runs",
    "prompt_tokens", "cached_tokens", "cache_hit_pct", "output_tokens", "prefill_tok_s", "prefill_tok_s_min",
    "prefill_tok_s_max", "client_ttft_ms", "server_ttft_ms", "decode_tok_s", "decode_tok_s_min", "decode_tok_s_max",
    "aggregate_output_tok_s", "per_stream_decode_tok_s", "wall_s", "execution", "draft_acceptance_rate",
    "output_tokens_per_cycle", "server_peak_gb", "smoke_score", "notes", "result_file",
]


def is_concurrent_coding(res):
    """Receipts from bench_concurrent_coding.py (1- and 4-stream coding tests).

    They use their own schema: no 'meta' block, 'concurrency' is a list of stream
    counts, and results are keyed '<sampling>/<prompt>/c<streams>'.
    """
    return res.get("script") == "bench_concurrent_coding.py" or (
        "meta" not in res and isinstance(res.get("concurrency"), list) and "summary" in res)


def concurrent_coding_base(res, path):
    name = os.path.basename(path)
    m = re.search(r"_([a-z0-9]+)-([0-9][0-9.]*)_", name)
    runtime = m.group(1) if m else ""
    rv = res.get("runtime_version") or (m.group(2) if m else "")
    summ = res.get("summary") or {}
    return {
        "date_local": (res.get("started_at") or "")[:19].replace("T", " "),
        "status": "ok" if summ and all((v or {}).get("runs_ok") for v in summ.values()) else "check",
        "machine_id": name.split("_")[0],
        "runtime": runtime,
        "runtime_version": rv,
        "model_name": res.get("model"),
        "harness_version": res.get("script_version"),
        "result_file": path,
    }


def concurrent_coding_cases(res):
    """Yield (key, sampling, prompt, streams, summary, median wall_s)."""
    for key, s in (res.get("summary") or {}).items():
        parts = key.split("/")
        if len(parts) != 3:
            continue
        sampling, prompt, c = parts
        streams = int(c.lstrip("c")) if c.lstrip("c").isdigit() else None
        runs = [r for r in ((res.get("results") or {}).get(key) or []) if r.get("status") == "ok"]
        walls = sorted(r["wall_s"] for r in runs if isinstance(r.get("wall_s"), (int, float)))
        wall = None
        if walls:
            n = len(walls)
            wall = walls[n // 2] if n % 2 else (walls[n // 2 - 1] + walls[n // 2]) / 2.0
        yield key, sampling, prompt, streams, s or {}, wall


def concurrent_coding_rows(res, path):
    b = concurrent_coding_base(res, path)
    rows = []
    for key, sampling, prompt, streams, s, wall in concurrent_coding_cases(res):
        rows.append({**b,
                     "test_case": "concurrent coding %s %s c%s" % (sampling, prompt, streams),
                     "runs": s.get("runs_ok"),
                     "output_tokens": s.get("median_total_output_tokens"),
                     "client_ttft_ms": s.get("median_ttft_ms"),
                     "decode_tok_s": s.get("median_aggregate_decode_tok_s"),
                     "aggregate_output_tok_s": s.get("median_aggregate_output_tok_s"),
                     "per_stream_decode_tok_s": s.get("median_per_stream_decode_tok_s"),
                     "wall_s": round(wall, 3) if wall is not None else None,
                     "execution": "single" if streams == 1 else "concurrent",
                     "notes": "max_tokens=%s; medians of %s repeats" % (res.get("max_tokens"), res.get("repeats"))})
    return rows


def started_key(res):
    return ((res.get("meta") or {}).get("started_local") or res.get("started_at") or "")


def med(summary, key):
    s = (summary or {}).get(key)
    return s.get("median") if isinstance(s, dict) else None


def mn(summary, key, which):
    s = (summary or {}).get(key)
    return s.get(which) if isinstance(s, dict) else None


def base_row(res, path):
    m = res.get("meta", {})
    env = (res.get("environment") or {}).get("before") or {}
    rv = env.get("runtime_version") or ""
    return {
        "date_local": (m.get("started_local") or "")[:19].replace("T", " "),
        "status": res.get("status"),
        "machine_id": m.get("machine_id"),
        "chip": env.get("chip"),
        "memory_gib": env.get("memory_gib"),
        "arch": env.get("arch"),
        "macos_version": env.get("macos_version"),
        "macos_build": env.get("macos_build"),
        "iogpu_wired_limit_mb": env.get("iogpu_wired_limit_mb"),
        "runtime": m.get("runtime"),
        "runtime_version": rv.replace("Splash ", "") if isinstance(rv, str) else rv,
        "runtime_commit": (env.get("runtime_commit") or "")[:12],
        "model_name": m.get("model_name"),
        "quant": m.get("quant"),
        "draft_model": m.get("draft_model"),
        "kv_cache": m.get("kv_cache"),
        "server_flags": m.get("server_flags"),
        "harness_version": res.get("harness_version"),
        "prompt_suite_version": res.get("prompt_suite_version"),
        "result_file": path,
    }


def rows_for(res, path):
    if is_concurrent_coding(res):
        return concurrent_coding_rows(res, path)
    rows = []
    b = base_row(res, path)
    mem = res.get("memory") or {}
    for size in SIZES:
        e = (res.get("context_scaling") or {}).get(size)
        if not e:
            continue
        s = e.get("summary") or {}
        okr = [r for r in e.get("runs", []) if r.get("status") == "ok"]
        dm = mem.get("during_%s" % size) or {}
        note = []
        if e.get("status") != "ok":
            note.append("status=%s: %s" % (e.get("status"), e.get("failure") or ""))
        if e.get("all_uncached") is False:
            note.append("WARNING cached tokens on uncached run")
        dt = ((res.get("draft_telemetry") or {}).get("per_context") or {}).get(size) or {}
        rows.append({**b, "status": b["status"] if e.get("status") == "ok" else e.get("status"),
                     "test_case": "%s uncached" % size.upper(),
                     "runs": len(okr),
                     "prompt_tokens": med(s, "prompt_tokens"),
                     "cached_tokens": 0 if okr else None,
                     "output_tokens": okr[0].get("completion_tokens") if okr else None,
                     "prefill_tok_s": med(s, "prefill_tok_s"),
                     "prefill_tok_s_min": mn(s, "prefill_tok_s", "min"),
                     "prefill_tok_s_max": mn(s, "prefill_tok_s", "max"),
                     "client_ttft_ms": med(s, "client_ttft_ms"),
                     "server_ttft_ms": med(s, "server_ttft_ms"),
                     "decode_tok_s": med(s, "decode_tok_s"),
                     "decode_tok_s_min": mn(s, "decode_tok_s", "min"),
                     "decode_tok_s_max": mn(s, "decode_tok_s", "max"),
                     "draft_acceptance_rate": dt.get("acceptance_rate"),
                     "output_tokens_per_cycle": med(dt, "output_tokens_per_cycle"),
                     "server_peak_gb": dm.get("server_current_gb_max"),
                     "notes": "; ".join(n for n in note if n)})
    for size, e in (res.get("cached_followups") or {}).items():
        if e.get("status") == "skipped":
            rows.append({**b, "test_case": "follow-up %s cached" % size.upper(), "status": "skipped",
                         "notes": e.get("reason")})
            continue
        fu = e.get("follow_up") or {}
        rows.append({**b, "test_case": "follow-up %s cached" % size.upper(),
                     "runs": 1,
                     "prompt_tokens": fu.get("prompt_tokens"),
                     "cached_tokens": fu.get("cached_tokens"),
                     "cache_hit_pct": fu.get("cache_hit_pct"),
                     "output_tokens": fu.get("completion_tokens"),
                     "client_ttft_ms": fu.get("client_ttft_ms"),
                     "server_ttft_ms": fu.get("server_ttft_ms"),
                     "decode_tok_s": fu.get("decode_tok_s"),
                     "draft_acceptance_rate": fu.get("draft_acceptance_rate"),
                     "output_tokens_per_cycle": fu.get("output_tokens_per_cycle"),
                     "notes": e.get("cache_location")})
    for c, e in (res.get("concurrency") or {}).items():
        rows.append({**b, "test_case": "concurrency %s (~2K)" % c.upper(),
                     "runs": 1,
                     "prompt_tokens": (e.get("per_stream") or [{}])[0].get("prompt_tokens"),
                     "output_tokens": e.get("total_output_tokens"),
                     "client_ttft_ms": e.get("median_ttft_ms"),
                     "aggregate_output_tok_s": e.get("aggregate_output_tok_s"),
                     "per_stream_decode_tok_s": e.get("mean_per_stream_decode_tok_s"),
                     "wall_s": e.get("wall_s"),
                     "execution": e.get("execution")})
    for tid, e in (res.get("smoke_tests") or {}).items():
        req = e.get("request") or {}
        rows.append({**b, "test_case": "smoke %s" % tid, "runs": 1,
                     "prompt_tokens": req.get("prompt_tokens"),
                     "cached_tokens": req.get("cached_tokens"),
                     "output_tokens": req.get("completion_tokens"),
                     "client_ttft_ms": req.get("client_ttft_ms"),
                     "decode_tok_s": req.get("decode_tok_s"),
                     "smoke_score": e.get("score"),
                     "notes": e.get("reason")})
    return rows


def fmt(v, nd=1):
    if v is None or v == "":
        return "-"
    if isinstance(v, float):
        return ("%%.%df" % nd) % v
    return str(v)


def leaderboard(results):
    out = []
    out.append("# Leaderboard\n")
    out.append("Auto-generated by 'scripts/aggregate.py' from 'results/**/*.json'. Do not edit by hand.\n")
    out.append("## Runs\n")
    out.append("| Date (local) | Status | Machine | Runtime | Model | Harness | Result file |")
    out.append("|---|---|---|---|---|---|---|")
    for path, res in results:
        b = concurrent_coding_base(res, path) if is_concurrent_coding(res) else base_row(res, path)
        out.append("| %s | %s | %s | %s %s | %s (%s) | %s | '%s' |" % (
            b["date_local"], b["status"], b["machine_id"], b["runtime"], b["runtime_version"],
            b["model_name"], b.get("quant") or "-", b["harness_version"], path))
    out.append("")
    out.append("## Context scaling (uncached, medians)\n")
    out.append("| Machine | Runtime | Model | Context | Runs | Prompt tok | Prefill tok/s | TTFT ms | Decode tok/s | Decode min-max | Draft accept | Server mem peak GB |")
    out.append("|---|---|---|---|---:|---:|---:|---:|---:|---|---:|---:|")
    for path, res in results:
        b = base_row(res, path)
        for size in SIZES:
            e = (res.get("context_scaling") or {}).get(size)
            if not e:
                continue
            s = e.get("summary") or {}
            okr = [r for r in e.get("runs", []) if r.get("status") == "ok"]
            dt = ((res.get("draft_telemetry") or {}).get("per_context") or {}).get(size) or {}
            dm = (res.get("memory") or {}).get("during_%s" % size) or {}
            if not okr:
                out.append("| %s | %s %s | %s | %s | 0 | - | - | - | - | %s | - | - |" % (
                    b["machine_id"], b["runtime"], b["runtime_version"], b["model_name"], size.upper(),
                    (e.get("failure") or e.get("status") or "").replace("|", "/")))
                continue
            dmin, dmax = mn(s, "decode_tok_s", "min"), mn(s, "decode_tok_s", "max")
            out.append("| %s | %s %s | %s | %s | %d | %s | %s | %s | %s | %s-%s | %s | %s |" % (
                b["machine_id"], b["runtime"], b["runtime_version"], b["model_name"], size.upper(), len(okr),
                fmt(med(s, "prompt_tokens"), 0), fmt(med(s, "prefill_tok_s")), fmt(med(s, "client_ttft_ms")),
                fmt(med(s, "decode_tok_s"), 2), fmt(dmin, 1), fmt(dmax, 1),
                fmt(dt.get("acceptance_rate"), 3), fmt(dm.get("server_current_gb_max"), 2)))
    out.append("")
    out.append("## Cached prefix follow-ups (RAM KV cache)\n")
    out.append("| Machine | Runtime | Model | After | Prompt tok | Cached tok | Cache hit % | TTFT ms | Decode tok/s |")
    out.append("|---|---|---|---|---:|---:|---:|---:|---:|")
    for path, res in results:
        b = base_row(res, path)
        for size, e in (res.get("cached_followups") or {}).items():
            fu = e.get("follow_up") or {}
            if e.get("status") == "skipped":
                out.append("| %s | %s %s | %s | %s | - | - | - | - | skipped |" % (
                    b["machine_id"], b["runtime"], b["runtime_version"], b["model_name"], size.upper()))
                continue
            out.append("| %s | %s %s | %s | %s | %s | %s | %s | %s | %s |" % (
                b["machine_id"], b["runtime"], b["runtime_version"], b["model_name"], size.upper(),
                fmt(fu.get("prompt_tokens"), 0), fmt(fu.get("cached_tokens"), 0), fmt(fu.get("cache_hit_pct")),
                fmt(fu.get("client_ttft_ms")), fmt(fu.get("decode_tok_s"), 2)))
    out.append("")
    out.append("## Concurrency (~2K prompt, 256 output tokens per stream)\n")
    out.append("| Machine | Runtime | Model | Streams | Wall s | Aggregate output tok/s | Per-stream decode tok/s | Median TTFT ms | Execution |")
    out.append("|---|---|---|---:|---:|---:|---:|---:|---|")
    for path, res in results:
        if is_concurrent_coding(res):
            continue
        b = base_row(res, path)
        for c, e in (res.get("concurrency") or {}).items():
            out.append("| %s | %s %s | %s | %d | %s | %s | %s | %s | %s |" % (
                b["machine_id"], b["runtime"], b["runtime_version"], b["model_name"], e.get("streams", 0),
                fmt(e.get("wall_s"), 2), fmt(e.get("aggregate_output_tok_s")),
                fmt(e.get("mean_per_stream_decode_tok_s")), fmt(e.get("median_ttft_ms")), e.get("execution")))
    out.append("")
    out.append("## Concurrent coding (1 and 4 streams, 1,024 output tokens per stream, medians)\n")
    out.append("| Machine | Runtime | Model | Script | Sampling | Prompt | Streams | Runs | Aggregate output tok/s | Aggregate decode tok/s | Per-stream decode tok/s | Median TTFT ms |")
    out.append("|---|---|---|---|---|---|---:|---:|---:|---:|---:|---:|")
    for path, res in results:
        if not is_concurrent_coding(res):
            continue
        b = concurrent_coding_base(res, path)
        for key, sampling, prompt, streams, s_, wall in concurrent_coding_cases(res):
            out.append("| %s | %s %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
                b["machine_id"], b["runtime"], b["runtime_version"], b["model_name"], b["harness_version"],
                sampling, prompt, streams, s_.get("runs_ok"), fmt(s_.get("median_aggregate_output_tok_s")),
                fmt(s_.get("median_aggregate_decode_tok_s")), fmt(s_.get("median_per_stream_decode_tok_s")),
                fmt(s_.get("median_ttft_ms"))))
    out.append("")
    out.append("## Smoke tests (quality sanity checks)\n")
    out.append("| Machine | Runtime | Model | json_tool_call | needle_64k | multifile_diff |")
    out.append("|---|---|---|---|---|---|")
    for path, res in results:
        if is_concurrent_coding(res):
            continue
        b = base_row(res, path)
        st = res.get("smoke_tests") or {}
        out.append("| %s | %s %s | %s | %s | %s | %s |" % (
            b["machine_id"], b["runtime"], b["runtime_version"], b["model_name"],
            (st.get("json_tool_call") or {}).get("score", "-"), (st.get("needle_64k") or {}).get("score", "-"),
            (st.get("multifile_diff") or {}).get("score", "-")))
    out.append("")
    out.append("## Memory and swap check\n")
    out.append("| Machine | Runtime | Model | Server baseline GB | Server peak GB | Swapouts delta (pages) | Pages in compressor delta | System free % before / after |")
    out.append("|---|---|---|---:|---:|---:|---:|---|")
    for path, res in results:
        if is_concurrent_coding(res):
            continue
        b = base_row(res, path)
        mem = res.get("memory") or {}
        env = res.get("environment") or {}
        vd = env.get("vm_stat_delta") or {}
        out.append("| %s | %s %s | %s | %s | %s | %s | %s | %s / %s |" % (
            b["machine_id"], b["runtime"], b["runtime_version"], b["model_name"],
            fmt((mem.get("baseline") or {}).get("server_current_gb"), 2),
            fmt((mem.get("whole_run") or {}).get("server_current_gb_max"), 2),
            fmt(vd.get("swapouts"), 0), fmt(vd.get("pages_stored_in_compressor"), 0),
            fmt((env.get("before") or {}).get("memory_pressure_free_pct"), 0),
            fmt((env.get("after") or {}).get("memory_pressure_free_pct"), 0)))
    out.append("")
    cav = []
    for path, res in results:
        for c in res.get("caveats") or []:
            cav.append("- '%s': %s" % (path, c))
    out.append("## Caveats\n")
    out.extend(cav or ["- none recorded"])
    out.append("")
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", default=os.path.join(ROOT, "results"))
    ap.add_argument("--out", default=os.path.join(ROOT, "summaries"))
    a = ap.parse_args()
    files = sorted(glob.glob(os.path.join(a.results, "**", "*.json"), recursive=True))
    results = []
    for f in files:
        with open(f) as fh:
            results.append((os.path.relpath(f, ROOT), json.load(fh)))
    results.sort(key=lambda pr: (started_key(pr[1]), pr[0]))
    os.makedirs(a.out, exist_ok=True)
    rows = []
    for path, res in results:
        rows.extend(rows_for(res, path))
    csv_path = os.path.join(a.out, "latest.csv")
    with open(csv_path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=CSV_COLUMNS, extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in CSV_COLUMNS})
    md_path = os.path.join(a.out, "leaderboard.md")
    with open(md_path, "w") as fh:
        fh.write(leaderboard(results))
    print("wrote %s (%d rows) and %s from %d result file(s)" % (csv_path, len(rows), md_path, len(results)))


if __name__ == "__main__":
    main()

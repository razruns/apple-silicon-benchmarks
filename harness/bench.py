#!/usr/bin/env python3
"""apple-silicon-benchmarks harness v1.0 - single-command reproducible runner.

Stdlib only, Python 3.9+. Talks to an already-running OpenAI-compatible local
server (developed against Splash) on the same Mac and writes one standardized
JSON result file.

Suite (harness v1.0.0, prompt suite v1, smoke suite v1)
-------------------------------------------------------
warmup              1 short request (~512-token prompt, 64 output tokens), excluded
context scaling     uncached: 2K x3, 8K x3, 32K x3, 64K x2, 128K x1 (2 if fast);
                    256 output tokens, temperature 0, thinking off, ignore_eos,
                    unique nonce + fresh cache_salt per run (cached_tokens must be 0)
cached follow-ups   RAM prefix cache: first turn, then a chat follow-up with the
                    same cache_salt, after 8K, 32K and 64K; 128 output tokens
concurrency         C=1, C=2, C=4 simultaneous streams, ~2K prompt, 256 output
                    tokens each, unique nonce + cache_salt per stream
smoke tests         json_tool_call, needle_64k, multifile_diff -> Pass/Degraded/Broken
telemetry           env_capture.sh before/after (vm_stat, memory_pressure, swap),
                    server /status memory + engine RSS sampled every 0.25 s,
                    speculative-decoding draft/acceptance counters per request

Example
-------
  python3 harness/bench.py --base-url http://127.0.0.1:18010 \
      --machine-id mac-studio-m5-ultra-512gb --runtime splash \
      --runtime-bin /path/to/splash --model-dir /path/to/model \
      --draft-dir /path/to/draft --model-name Qwen4-35B-A3B-mlx-8bit \
      --draft-name Qwen4-35B-A3B-DFlash2 --quant "MLX 8-bit" \
      --server-flags "--offline --kv-format int8 ..." \
      --serve-log /path/to/serve.log --out results/2026-12/result.json

Non-Splash runtimes (harness v1.1.0)
-----------------------------------
  python3 harness/bench.py --base-url http://127.0.0.1:18010 --runtime mlx-lm \
      --runtime-version 0.32.3 --model-dir /path/to/model --model-name <name> \
      --quant "<quant>" --serve-pid <server pid> --out <Bench>/runs/<result>.json

Any --runtime other than "splash" (for example mlx-lm or omlx), or --compat generic,
switches on compatibility mode for generic OpenAI-compatible servers:
  * cache_salt is not sent (uncached runs still use a unique nonce line)
  * if /v1/chat/completions/count_tokens is missing, prompts are sized with
    usage.prompt_tokens from 1-token probe requests
  * if the server sends no timings, prefill tok/s = prompt tokens / client TTFT and
    decode tok/s = (output tokens - 1) / (last token - first token), both measured
    client-side on the same Mac and labelled in prefill_source / decode_source
  * if the server rejects ignore_eos, stream_options or chat_template_kwargs, the
    rejected field is dropped and the request retried
  * if the server has no Splash /status memory endpoint, peak memory falls back to
    the RSS of --serve-pid and its children
  * --api-key or --api-key-env NAME sends "Authorization: Bearer <key>"
Splash runs keep the v1.0.0 behaviour and request bodies unchanged.

Local paths passed on the command line are only used to hash files; they are
never written to the result. The result is scrubbed of hostnames, user names
and home-directory paths before it is saved.
"""
import argparse
import concurrent.futures
import hashlib
import json
import os
import platform
import re
import socket
import statistics
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "prompts"))
import generator  # noqa: E402

HARNESS_VERSION = "v1.1.0"
SCHEMA_VERSION = "apple-silicon-benchmarks/result-1.0"

CONTEXT_PLAN = [("2k", 2048, 3), ("8k", 8192, 3), ("32k", 32768, 3), ("64k", 65536, 2), ("128k", 131072, 1)]
FOLLOWUP_AFTER = ["8k", "32k", "64k"]


# --------------------------------------------------------------------------- utils
def sh(cmd, timeout=60):
    try:
        return subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout).stdout.strip()
    except Exception as e:  # pragma: no cover
        return "error: %s" % e


def r2(x, n=2):
    return round(x, n) if isinstance(x, (int, float)) else None


def summarize(runs, key):
    vals = [r[key] for r in runs if isinstance(r.get(key), (int, float))]
    if not vals:
        return None
    return {"median": round(statistics.median(vals), 2), "min": min(vals), "max": max(vals),
            "all": vals, "n": len(vals)}


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


class Scrubber:
    """Remove hostnames, user names and local paths from anything written out."""

    def __init__(self, extra=()):
        toks = set()
        for t in list(extra) + [platform.node(), socket.gethostname(), os.environ.get("USER", ""),
                                os.environ.get("LOGNAME", ""), os.path.basename(os.path.expanduser("~"))]:
            t = (t or "").strip()
            if len(t) >= 3:
                toks.add(t)
                if "." in t:
                    toks.add(t.split(".")[0])
        self.tokens = sorted(toks, key=len, reverse=True)
        self.home = os.path.expanduser("~")

    def text(self, s):
        if not isinstance(s, str):
            return s
        s = re.sub(r"/(?:Users|home)/[^\s\"'\x60)\]:,;]+", "<local-path>", s)
        s = re.sub(r"/private/var/[^\s\"'\x60)\]:,;]+", "<local-path>", s)
        s = re.sub(r"/Volumes/[^\s\"'\x60)\]:,;]+", "<local-path>", s)
        for t in self.tokens:
            s = re.sub(r"(?<![A-Za-z0-9])%s(?![A-Za-z0-9])" % re.escape(t), "<redacted>", s, flags=re.I)
        return s

    def obj(self, o):
        if isinstance(o, dict):
            return {self.text(k) if isinstance(k, str) else k: self.obj(v) for k, v in o.items()}
        if isinstance(o, list):
            return [self.obj(v) for v in o]
        return self.text(o)


# --------------------------------------------------------------------------- client
class Client:
    def __init__(self, base_url, model, compat="splash", api_key=None, use_cache_salt=None):
        self.base = base_url.rstrip("/")
        self.model = model
        self.compat = compat  # "splash" or "generic"
        self.api_key = api_key or None
        self.use_cache_salt = (compat == "splash") if use_cache_salt is None else use_cache_salt
        self.count_method = None  # "count_tokens endpoint" or "usage probe (max_tokens=1)"
        self.dropped_fields = set()  # optional request fields the server rejected
        self.saw_timings = False
        self.saw_draft = False

    def headers(self, extra=None):
        h = dict(extra or {})
        if self.api_key:
            h["Authorization"] = "Bearer " + self.api_key
        return h

    def post(self, path, body, timeout=1800):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(),
                                     headers=self.headers({"Content-Type": "application/json"}), method="POST")
        return urllib.request.urlopen(req, timeout=timeout)

    def get(self, path, timeout=10):
        req = urllib.request.Request(self.base + path, headers=self.headers(), method="GET")
        return urllib.request.urlopen(req, timeout=timeout)

    def get_json(self, path, timeout=10):
        with self.get(path, timeout) as r:
            return json.loads(r.read())

    def count_tokens(self, messages):
        if self.count_method != "usage probe (max_tokens=1)":
            try:
                with self.post("/v1/chat/completions/count_tokens", {"model": self.model, "messages": messages},
                               timeout=300) as r:
                    d = json.loads(r.read())
                for k in ("input_tokens", "total_tokens", "prompt_tokens", "count", "tokens"):
                    if isinstance(d.get(k), int):
                        self.count_method = "count_tokens endpoint"
                        return d[k]
                raise RuntimeError("unexpected count_tokens reply: %r" % d)
            except urllib.error.HTTPError as e:
                if self.compat == "splash" or e.code not in (400, 404, 405, 422, 500, 501):
                    raise
                self.count_method = "usage probe (max_tokens=1)"
        return self.probe_prompt_tokens(messages)

    def probe_prompt_tokens(self, messages):
        """Count prompt tokens with a 1-token completion and read usage.prompt_tokens."""
        body = {"model": self.model, "messages": messages, "max_tokens": 1, "temperature": 0, "stream": False}
        if "chat_template_kwargs" not in self.dropped_fields:
            body["chat_template_kwargs"] = {"enable_thinking": False}
        for _ in range(3):
            try:
                with self.post("/v1/chat/completions", body, timeout=1800) as r:
                    d = json.loads(r.read())
                n = (d.get("usage") or {}).get("prompt_tokens")
                if isinstance(n, int):
                    return n
                raise RuntimeError("usage.prompt_tokens missing from probe reply")
            except urllib.error.HTTPError as e:
                detail = ""
                try:
                    detail = e.read().decode("utf-8", "replace")
                except Exception:
                    pass
                if "chat_template_kwargs" in body and "chat_template_kwargs" in detail:
                    body.pop("chat_template_kwargs", None)
                    self.dropped_fields.add("chat_template_kwargs")
                    continue
                raise RuntimeError("token probe failed: HTTP %s: %s" % (e.code, detail[:300]))
        raise RuntimeError("token probe failed")

    def stream(self, messages, max_tokens, cache_salt, ignore_eos=True, temperature=0):
        """Stream a chat completion. Never raises for server/HTTP errors: returns status."""
        body = {
            "model": self.model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": True,
            "stream_options": {"include_usage": True},
            "chat_template_kwargs": {"enable_thinking": False},
        }
        if ignore_eos:
            body["ignore_eos"] = True
        if cache_salt is not None and self.use_cache_salt:
            body["cache_salt"] = cache_salt
        n_chunks = 0
        t0 = time.perf_counter()
        epoch0 = time.time()
        first = None
        text = []
        usage = timings = metrics = None
        finish = None
        err = None
        try:
            resp = None
            for _attempt in range(5):
                send = dict(body)
                for f in self.dropped_fields:
                    send.pop(f, None)
                try:
                    resp = self.post("/v1/chat/completions", send)
                    break
                except urllib.error.HTTPError as e:
                    if self.compat == "splash" or e.code not in (400, 404, 422, 500):
                        raise
                    try:
                        detail = e.read().decode("utf-8", "replace")
                    except Exception:
                        detail = ""
                    dropped = False
                    for f in ("ignore_eos", "stream_options", "chat_template_kwargs", "cache_salt"):
                        if f in send and f in detail:
                            self.dropped_fields.add(f)
                            dropped = True
                    if not dropped:
                        err = "HTTP %s: %s" % (e.code, detail[:600])
                        break
            if resp is None and err is None:
                err = "server kept rejecting optional request fields"
            if resp is not None:
                with resp as r:
                    for raw in r:
                        line = raw.decode("utf-8", "replace").strip()
                        if not line.startswith("data:"):
                            continue
                        payload = line[5:].strip()
                        if payload == "[DONE]":
                            break
                        d = json.loads(payload)
                        if d.get("error"):
                            err = json.dumps(d["error"])[:600]
                        for ch in d.get("choices") or []:
                            delta = ch.get("delta") or {}
                            piece = (delta.get("content") or "") + (delta.get("reasoning_content") or "")
                            if piece:
                                if first is None:
                                    first = time.perf_counter()
                                text.append(piece)
                                n_chunks += 1
                            if ch.get("finish_reason"):
                                finish = ch["finish_reason"]
                        if d.get("usage"):
                            usage = d["usage"]
                        if d.get("timings"):
                            timings = d["timings"]
                        if d.get("metrics"):
                            metrics = d["metrics"]
        except urllib.error.HTTPError as e:
            try:
                detail = e.read().decode("utf-8", "replace")[:600]
            except Exception:
                detail = ""
            err = "HTTP %s: %s" % (e.code, detail)
        except Exception as e:
            err = "%s: %s" % (type(e).__name__, e)
        t1 = time.perf_counter()
        out = "".join(text)
        res = {
            "status": "ok" if (err is None and first is not None) else "error",
            "client_ttft_ms": r2((first - t0) * 1000) if first else None,
            "client_wall_ms": r2((t1 - t0) * 1000),
            "finish_reason": finish,
            "output_sha1": hashlib.sha1(out.encode()).hexdigest()[:12],
            "output_chars": len(out),
            "output_text": out,
            "_t_start": epoch0,
            "_t_first": (epoch0 + (first - t0)) if first else None,
            "_t_end": epoch0 + (t1 - t0),
        }
        if err:
            res["error"] = err
        if usage:
            res["prompt_tokens"] = usage.get("prompt_tokens")
            res["completion_tokens"] = usage.get("completion_tokens")
            res["cached_tokens"] = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
            res["reasoning_tokens"] = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
        if timings:
            self.saw_timings = True
            res["server_ttft_ms"] = r2(timings.get("prompt_ms"))
            res["prefill_tok_s"] = r2(timings.get("prompt_per_second"), 1)
            res["decode_tok_s"] = r2(timings.get("predicted_per_second"))
            res["decode_ms"] = r2(timings.get("predicted_ms"))
            if timings.get("draft_n") is not None:
                res["draft_n"] = timings.get("draft_n")
                res["draft_n_accepted"] = timings.get("draft_n_accepted")
        if metrics:
            if metrics.get("prefill"):
                res["prefill_tokens_computed"] = metrics["prefill"].get("tokens")
            spec = metrics.get("speculation")
            if spec:
                res["draft_n"] = spec.get("drafted_tokens", res.get("draft_n"))
                res["draft_n_accepted"] = spec.get("accepted_draft_tokens", res.get("draft_n_accepted"))
                res["draft_cycles"] = spec.get("cycles")
            lat = metrics.get("request_latency") or {}
            if lat.get("queue_to_start_ms") is not None:
                res["queue_to_start_ms"] = r2(lat.get("queue_to_start_ms"))
            cache = metrics.get("cache") or {}
            if cache.get("status") is not None:
                res["cache_status"] = cache.get("status")
        if res.get("draft_n"):
            self.saw_draft = True
            res["draft_acceptance_rate"] = r2((res.get("draft_n_accepted") or 0) / res["draft_n"], 4)
            if res.get("draft_cycles"):
                res["accepted_draft_tokens_per_cycle"] = r2((res.get("draft_n_accepted") or 0) / res["draft_cycles"], 3)
                if res.get("completion_tokens"):
                    res["output_tokens_per_cycle"] = r2(res["completion_tokens"] / res["draft_cycles"], 3)
        if res.get("completion_tokens") is None and n_chunks:
            res["completion_tokens"] = n_chunks
            res["completion_tokens_source"] = "streamed chunks (server sent no usage)"
        if res.get("client_ttft_ms") and res.get("prompt_tokens"):
            uncached = res["prompt_tokens"] - (res.get("cached_tokens") or 0)
            res["client_prefill_tok_s"] = r2(uncached / (res["client_ttft_ms"] / 1000.0), 1)
        if (self.compat != "splash" or not timings) and first and res.get("completion_tokens") and t1 > first:
            res["client_decode_tok_s"] = r2((res["completion_tokens"] - 1) / (t1 - first))
        if not timings:
            if res.get("client_prefill_tok_s") is not None:
                res["prefill_tok_s"] = res["client_prefill_tok_s"]
                res["prefill_source"] = "client: prompt tokens / client TTFT"
            if res.get("client_decode_tok_s") is not None:
                res["decode_tok_s"] = res["client_decode_tok_s"]
                res["decode_source"] = "client: (output tokens - 1) / (last token - first token)"
        elif self.compat != "splash":
            res["prefill_source"] = "server timings"
            res["decode_source"] = "server timings"
        if res.get("prompt_tokens"):
            res["cache_hit_pct"] = r2(100.0 * (res.get("cached_tokens") or 0) / res["prompt_tokens"], 2)
        return res


def fill_prompt_tokens(r, counted):
    """Use the sizing count when the server reports no usage.prompt_tokens."""
    if r.get("prompt_tokens") is None and isinstance(counted, int):
        r["prompt_tokens"] = counted
        r["prompt_tokens_source"] = "prompt sizing count (server sent no usage)"
        if r.get("client_ttft_ms"):
            r["client_prefill_tok_s"] = r2(counted / (r["client_ttft_ms"] / 1000.0), 1)
            if r.get("prefill_source", "").startswith("client") or r.get("prefill_tok_s") is None:
                if "server_ttft_ms" not in r:
                    r["prefill_tok_s"] = r["client_prefill_tok_s"]
                    r["prefill_source"] = "client: prompt tokens / client TTFT"
    return r


def strip_private(res):
    for k in ("_t_start", "_t_first", "_t_end"):
        res.pop(k, None)
    return res


# --------------------------------------------------------------------------- prompt sizing
class Prompts:
    def __init__(self, client):
        self.c = client
        self.cache = {}

    def lines_for_target(self, target, kind="context"):
        key = (target, kind)
        if key in self.cache:
            return self.cache[key]
        nonce = "sizing-nonce-000000"
        def msgs(n):
            if kind == "context":
                return [{"role": "user", "content": generator.context_prompt(nonce, n)}]
            return [{"role": "user", "content": generator.needle_prompt(n)[0]}]
        lo, hi = 1, 4
        while self.c.count_tokens(msgs(hi)) < target:
            hi *= 2
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self.c.count_tokens(msgs(mid)) <= target:
                lo = mid
            else:
                hi = mid - 1
        self.cache[key] = lo
        return lo

    def context(self, target, nonce):
        n = self.lines_for_target(target, "context")
        m = [{"role": "user", "content": generator.context_prompt(nonce, n)}]
        return m, self.c.count_tokens(m), n


# --------------------------------------------------------------------------- memory sampler
class MemSampler(threading.Thread):
    def __init__(self, client, root_pid=None, interval=0.25):
        super().__init__(daemon=True)
        self.client = client
        self.root_pid = root_pid
        self.interval = interval
        self.samples = []
        self.status_ok = None
        self.rss_fallback = False  # generic mode: use process RSS when /status is missing
        self._stop_evt = threading.Event()

    def tree_pids(self):
        if not self.root_pid:
            return []
        out = subprocess.run(["ps", "-axo", "pid=,ppid="], capture_output=True, text=True).stdout
        kids = {}
        for ln in out.splitlines():
            p = ln.split()
            if len(p) == 2:
                kids.setdefault(int(p[1]), []).append(int(p[0]))
        seen, stack = [], [int(self.root_pid)]
        while stack:
            pid = stack.pop()
            if pid in seen:
                continue
            seen.append(pid)
            stack.extend(kids.get(pid, []))
        return seen

    def rss(self):
        total = {}
        for pid in self.tree_pids():
            o = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
            if o:
                total[str(pid)] = int(o) * 1024
        return total

    def snapshot(self):
        s = {"t": time.time()}
        try:
            st = self.client.get_json("/status", timeout=5)
            ma = st.get("memory_actual") or {}
            s["server_current_bytes"] = ma.get("current_bytes")
            s["server_peak_bytes"] = ma.get("peak_bytes")
            s["server_memory_pressure"] = st.get("memory_pressure")
            self.status_ok = True
        except Exception as e:
            s["status_error"] = str(e)[:200]
            if self.status_ok is None:
                self.status_ok = False
        s["rss_bytes"] = self.rss()
        if self.rss_fallback and self.status_ok is False and s["rss_bytes"]:
            # no Splash /status endpoint: use the server process tree RSS instead
            s["server_current_bytes"] = sum(s["rss_bytes"].values())
            s["memory_source"] = "rss of --serve-pid and children"
        return s

    def run(self):
        while not self._stop_evt.is_set():
            self.samples.append(self.snapshot())
            self._stop_evt.wait(self.interval)

    def stop(self):
        self._stop_evt.set()

    def window(self, t_from=None, t_to=None):
        seg = [s for s in self.samples if (t_from is None or s["t"] >= t_from) and (t_to is None or s["t"] <= t_to)]
        if not seg:
            return None
        rss_peak = {}
        for s in seg:
            for pid, v in (s.get("rss_bytes") or {}).items():
                rss_peak[pid] = max(rss_peak.get(pid, 0), v)
        cur = [s.get("server_current_bytes") for s in seg if s.get("server_current_bytes") is not None]
        pk = [s.get("server_peak_bytes") for s in seg if s.get("server_peak_bytes") is not None]
        pressures = sorted({s.get("server_memory_pressure") for s in seg if s.get("server_memory_pressure")})
        return {
            "samples": len(seg),
            "server_current_bytes_max": max(cur) if cur else None,
            "server_peak_bytes_max": max(pk) if pk else None,
            "server_memory_pressure_seen": pressures,
            "rss_bytes_max_by_pid": rss_peak,
            "rss_bytes_sum_max": max([sum((s.get("rss_bytes") or {}).values()) for s in seg] or [0]),
        }


def gb(b):
    """Decimal GB (1e9 bytes), matching how the earlier Raz Labs baselines were reported."""
    return round(b / 1e9, 2) if isinstance(b, (int, float)) else None


def add_gb(d):
    if not d:
        return d
    for k in list(d.keys()):
        if not isinstance(d[k], (int, float)):
            continue
        if k.endswith("_bytes_max"):
            d[k[:-len("_bytes_max")] + "_gb_max"] = gb(d[k])
        elif k.endswith("_bytes"):
            d[k[:-len("_bytes")] + "_gb"] = gb(d[k])
    return d


# --------------------------------------------------------------------------- env capture
def env_capture(a, label):
    cmd = ["sh", os.path.join(HERE, "env_capture.sh"), "--label", label]
    if a.machine_id:
        cmd += ["--machine-id", a.machine_id]
    if a.runtime_bin:
        cmd += ["--runtime-bin", a.runtime_bin]
    if a.model_dir:
        cmd += ["--model-dir", a.model_dir]
    if a.draft_dir:
        cmd += ["--draft-dir", a.draft_dir]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=120).stdout
        return json.loads(out)
    except Exception as e:
        return {"label": label, "error": "%s: %s" % (type(e).__name__, e)}


def fill_runtime_version(env, version):
    if version and isinstance(env, dict) and not env.get("runtime_version"):
        env["runtime_version"] = version
    return env


def vm_delta(before, after):
    b = (before or {}).get("vm_stat") or {}
    c = (after or {}).get("vm_stat") or {}
    d = {}
    for k in ("swapouts", "swapins", "pageins", "pageouts", "compressions", "pages_stored_in_compressor",
              "pages_occupied_by_compressor"):
        if isinstance(b.get(k), int) and isinstance(c.get(k), int):
            d[k] = c[k] - b[k]
    ps = c.get("page_size_bytes") or 16384
    if "swapouts" in d:
        d["swapout_gb"] = round(d["swapouts"] * ps / 1024 ** 3, 3)
    d["swapped_or_compressed_during_run"] = bool(d.get("swapouts", 0) > 0)
    return d


# --------------------------------------------------------------------------- smoke scoring
def score_json_tool_call(text, expected):
    raw = text.strip()
    try:
        obj = json.loads(raw)
        if obj == expected:
            return "Pass", "exact raw JSON object"
    except Exception:
        obj = None
    m = re.search(r"\{.*\}", raw, re.S)
    if m:
        try:
            obj = json.loads(m.group(0))
        except Exception:
            obj = None
        if isinstance(obj, dict):
            if obj == expected:
                return "Degraded", "correct JSON object but wrapped in extra text or code fences"
            if obj.get("tool") == expected["tool"] or (isinstance(obj.get("arguments"), dict) and
                                                        obj["arguments"].get("city") == expected["arguments"]["city"]):
                return "Degraded", "JSON parsed but keys/values differ from the schema: %s" % json.dumps(obj)[:200]
    return "Broken", "no valid JSON tool-call object"


def score_needle(text, token):
    raw = text.strip()
    if raw == token:
        return "Pass", "exact token only"
    if token in raw:
        return "Degraded", "token returned with extra text"
    if token.lower() in raw.lower():
        return "Degraded", "token returned with wrong casing"
    return "Broken", "token not found in reply"


def score_diff(text, files):
    raw = text
    missing = []
    for f in files:
        if not re.search(r"^--- (a/)?%s\b" % re.escape(f), raw, re.M) or \
           not re.search(r"^\+\+\+ (b/)?%s\b" % re.escape(f), raw, re.M):
            missing.append(f)
    hunks = len(re.findall(r"^@@ ", raw, re.M))
    if not missing and hunks >= 2:
        fenced = raw.strip().startswith("\x60\x60\x60")
        prose = bool(re.match(r"^\s*(?!---|diff |\x60\x60\x60)", raw))
        if fenced or prose:
            return "Degraded", "valid two-file diff wrapped in code fences or prose (%d hunks)" % hunks
        return "Pass", "unified diff with ---/+++ headers for both files and %d @@ hunks" % hunks
    if hunks >= 1 and len(missing) < len(files):
        return "Degraded", "diff present but missing headers for %s" % ", ".join(missing)
    if "welcome" in raw:
        return "Degraded", "change described but not as a unified diff"
    return "Broken", "no unified diff found"


# --------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base-url", default="http://127.0.0.1:18010")
    ap.add_argument("--model", default=None, help="model id sent in API requests (default: first id from /v1/models)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--machine-id", default="mac-studio-m5-ultra-512gb")
    ap.add_argument("--runtime", default="splash")
    ap.add_argument("--runtime-bin", default=None)
    ap.add_argument("--model-dir", default=None)
    ap.add_argument("--draft-dir", default=None)
    ap.add_argument("--model-name", default="Qwen4-35B-A3B-mlx-8bit")
    ap.add_argument("--draft-name", default=None)
    ap.add_argument("--quant", default="MLX 8-bit")
    ap.add_argument("--server-flags", default="", help="public server flags, recorded verbatim")
    ap.add_argument("--kv-cache", default="int8")
    ap.add_argument("--serve-pid", type=int, default=None, help="PID of the benchmark server (RSS of it + children)")
    ap.add_argument("--serve-log", default=None, help="server log; scanned for errors/OOM lines during the run")
    ap.add_argument("--output-tokens", type=int, default=256)
    ap.add_argument("--runs-128k", type=int, default=0, help="0 = auto (2 if the first 128K run is fast), 1 or 2")
    ap.add_argument("--skip-smoke", action="store_true")
    ap.add_argument("--redact", default="", help="extra comma-separated words to scrub from the result")
    ap.add_argument("--notes", default="")
    ap.add_argument("--compat", choices=["auto", "splash", "generic"], default="auto",
                    help="auto (default): splash when --runtime is splash, generic otherwise")
    ap.add_argument("--cache-salt", choices=["auto", "on", "off"], default="auto",
                    help="send cache_salt (auto: only in splash mode)")
    ap.add_argument("--api-key", default=None, help="sent as Authorization: Bearer <key>; never written to the result")
    ap.add_argument("--api-key-env", default=None, help="name of an environment variable holding the API key")
    ap.add_argument("--runtime-version", default=None,
                    help="runtime version to record when --runtime-bin cannot report it (e.g. mlx-lm 0.32.3)")
    a = ap.parse_args()

    compat = a.compat
    if compat == "auto":
        compat = "splash" if a.runtime.strip().lower() == "splash" else "generic"
    use_salt = None if a.cache_salt == "auto" else (a.cache_salt == "on")
    api_key = a.api_key or (os.environ.get(a.api_key_env) if a.api_key_env else None)
    if a.api_key_env and not api_key:
        print("warning: %s is not set; sending no API key" % a.api_key_env, file=sys.stderr)

    scrub = Scrubber([x for x in a.redact.split(",") if x.strip()])
    client = Client(a.base_url, a.model or "", compat=compat, api_key=api_key, use_cache_salt=use_salt)
    if not a.model:
        try:
            models = client.get_json("/v1/models")
            client.model = models["data"][0]["id"]
        except Exception as e:
            print("could not discover model id: %s" % e, file=sys.stderr)
            sys.exit(2)
    prompts = Prompts(client)
    run_id = uuid.uuid4().hex[:8]
    log_offset = os.path.getsize(a.serve_log) if a.serve_log and os.path.exists(a.serve_log) else 0

    env_before = fill_runtime_version(env_capture(a, "before"), a.runtime_version)
    started = now_iso()
    t_run0 = time.time()

    sampler = MemSampler(client, a.serve_pid)
    sampler.rss_fallback = compat != "splash"
    sampler.start()
    time.sleep(1.0)
    baseline = add_gb(sampler.snapshot())
    baseline.pop("t", None)

    results = {
        "schema_version": SCHEMA_VERSION,
        "harness_version": HARNESS_VERSION,
        "prompt_suite_version": generator.PROMPT_SUITE_VERSION,
        "meta": {
            "run_id": run_id,
            "started_local": started,
            "machine_id": a.machine_id,
            "runtime": a.runtime,
            "model_name": a.model_name,
            "quant": a.quant,
            "draft_model": a.draft_name,
            "kv_cache": a.kv_cache,
            "server_flags": a.server_flags,
            "thermal_state": "warm (after server startup warmup + 1 discarded harness warmup request)",
            "request_settings": {"temperature": 0, "enable_thinking": False, "stream": True,
                                 "ignore_eos": True, "output_tokens": a.output_tokens,
                                 "fresh_nonce_and_cache_salt_per_uncached_run": True},
            "notes": a.notes,
        },
        "environment": {"before": env_before},
        "memory": {"baseline": baseline},
        "warmup": None,
        "context_scaling": {},
        "cached_followups": {},
        "concurrency": {},
        "smoke_tests": {},
        "errors": [],
    }
    if not client.use_cache_salt:
        rs = results["meta"]["request_settings"]
        rs["fresh_nonce_and_cache_salt_per_uncached_run"] = False
        rs["fresh_nonce_per_uncached_run"] = True

    def log(msg):
        print(msg, flush=True)

    # ---- warmup (discarded)
    wm, _, _ = prompts.context(512, "warmup-%s" % run_id)
    w = client.stream(wm, 64, "warmup-%s" % run_id)
    w.pop("output_text", None)
    results["warmup"] = {"excluded_from_stats": True, **strip_private(w)}
    log("[warmup] prompt=%s ttft=%s decode=%s" % (w.get("prompt_tokens"), w.get("client_ttft_ms"), w.get("decode_tok_s")))

    # ---- context scaling
    stored = {}
    for name, target, n_runs in CONTEXT_PLAN:
        runs = []
        t_start = time.time()
        status = "ok"
        i = 0
        planned = n_runs
        while i < planned:
            nonce = "%s-%s-%d-%s" % (name, run_id, i, uuid.uuid4().hex[:8])
            try:
                msgs, counted, nlines = prompts.context(target, nonce)
            except Exception as e:
                results["errors"].append({"phase": "context_scaling", "size": name, "stage": "prompt_sizing",
                                          "error": "%s: %s" % (type(e).__name__, e)})
                status = "error"
                break
            salt = "cold-%s" % nonce
            r = client.stream(msgs, a.output_tokens, salt)
            fill_prompt_tokens(r, counted)
            r.update({"run": i + 1, "nonce": nonce, "counted_prompt_tokens": counted,
                      "prompt_lines": nlines, "prompt_sha1": generator.sha1_12(msgs[0]["content"])})
            if client.use_cache_salt:
                r["cache_salt"] = salt
            if r["status"] == "ok" and r.get("cached_tokens"):
                r["WARNING"] = "prefix cache reuse on an uncached run"
            log("[%s] run %d: status=%s prompt=%s cached=%s ttft=%s ms prefill=%s tok/s decode=%s tok/s out=%s%s" % (
                name, i + 1, r["status"], r.get("prompt_tokens"), r.get("cached_tokens"), r.get("client_ttft_ms"),
                r.get("prefill_tok_s"), r.get("decode_tok_s"), r.get("completion_tokens"),
                (" error=" + r["error"][:200]) if r.get("error") else ""))
            if i == 0 and r["status"] == "ok":
                stored[name] = (msgs, r.get("output_text"))
            if name == "128k" and i == 0 and a.runs_128k == 0 and r["status"] == "ok" and \
                    (r.get("client_wall_ms") or 1e9) < 90000:
                planned = 2  # fast enough: take a second run for a min/max
            if name == "128k" and a.runs_128k in (1, 2):
                planned = a.runs_128k
            ok = r["status"] == "ok"
            r.pop("output_text", None)
            runs.append(strip_private(r))
            if not ok:
                status = "error" if not any(x["status"] == "ok" for x in runs) else "partial"
                results["errors"].append({"phase": "context_scaling", "size": name, "run": i + 1,
                                          "error": r.get("error"), "finish_reason": r.get("finish_reason")})
                break
            i += 1
        okr = [x for x in runs if x["status"] == "ok"]
        entry = {
            "target_tokens": target,
            "planned_runs": planned,
            "status": status if runs else "error",
            "runs": runs,
            "all_uncached": all((x.get("cached_tokens") or 0) == 0 for x in okr) if okr else None,
            "summary": {
                "prompt_tokens": summarize(okr, "prompt_tokens"),
                "client_ttft_ms": summarize(okr, "client_ttft_ms"),
                "server_ttft_ms": summarize(okr, "server_ttft_ms"),
                "prefill_tok_s": summarize(okr, "prefill_tok_s"),
                "client_prefill_tok_s": summarize(okr, "client_prefill_tok_s"),
                "decode_tok_s": summarize(okr, "decode_tok_s"),
                "draft_acceptance_rate": summarize(okr, "draft_acceptance_rate"),
                "output_tokens_per_cycle": summarize(okr, "output_tokens_per_cycle"),
            },
        }
        if not okr and runs:
            entry["failure"] = runs[-1].get("error") or "no tokens produced"
        elif not runs:
            entry["failure"] = "prompt could not be built or counted"
        results["context_scaling"][name] = entry
        results["memory"]["during_%s" % name] = add_gb(sampler.window(t_start, time.time()))
        if name == "128k" and not okr:
            try:
                client.get_json("/health", timeout=5)
                entry["server_alive_after"] = True
            except Exception as e:
                entry["server_alive_after"] = False
                results["errors"].append({"phase": "health_after_128k", "error": str(e)[:200]})

    # ---- cached prefix follow-ups
    for name in FOLLOWUP_AFTER:
        if name not in stored:
            results["cached_followups"][name] = {"status": "skipped", "reason": "%s context run did not succeed" % name}
            continue
        msgs, _ = stored[name]
        salt = "follow-%s-%s-%s" % (name, run_id, uuid.uuid4().hex[:6])
        first = client.stream(msgs, a.output_tokens, salt)
        reply = first.pop("output_text", "") or ""
        follow_msgs = list(msgs) + [
            {"role": "assistant", "content": reply},
            {"role": "user", "content": generator.FOLLOWUP_INSTRUCTION},
        ]
        fu = client.stream(follow_msgs, 128, salt)
        fu.pop("output_text", None)
        results["cached_followups"][name] = {
            "status": fu["status"], "cache_location": "RAM prefix cache",
            "first_turn": strip_private(first), "follow_up": strip_private(fu)}
        if client.use_cache_salt:
            results["cached_followups"][name]["cache_salt"] = salt
            results["cached_followups"][name]["cache_location"] = "RAM (server disk cache disabled)"
        log("[follow %s] first: prompt=%s cached=%s | follow-up: prompt=%s cached=%s (%.1f%%) ttft=%s ms decode=%s" % (
            name, first.get("prompt_tokens"), first.get("cached_tokens"), fu.get("prompt_tokens"),
            fu.get("cached_tokens"), fu.get("cache_hit_pct") or 0.0, fu.get("client_ttft_ms"), fu.get("decode_tok_s")))

    # ---- concurrency
    conc_mem_start = time.time()
    for c in (1, 2, 4):
        jobs = []
        for s in range(c):
            nonce = "conc-c%d-s%d-%s-%s" % (c, s, run_id, uuid.uuid4().hex[:8])
            msgs, counted, _ = prompts.context(2048, nonce)
            jobs.append((msgs, "cold-%s" % nonce, nonce))
        barrier = threading.Barrier(c)

        def one(job):
            msgs, salt, nonce = job
            barrier.wait()
            r = client.stream(msgs, a.output_tokens, salt)
            r["nonce"] = nonce
            if client.use_cache_salt:
                r["cache_salt"] = salt
            r.pop("output_text", None)
            return r

        tw0 = time.perf_counter()
        with concurrent.futures.ThreadPoolExecutor(max_workers=c) as ex:
            outs = list(ex.map(one, jobs))
        wall = time.perf_counter() - tw0
        ok = [o for o in outs if o["status"] == "ok"]
        total_out = sum(o.get("completion_tokens") or 0 for o in ok)
        dec_rates = []
        for o in ok:
            if o.get("_t_first") and o.get("completion_tokens") and o["_t_end"] > o["_t_first"]:
                dec_rates.append((o["completion_tokens"] - 1) / (o["_t_end"] - o["_t_first"]))
        mode = "single"
        overlap = None
        if c > 1 and len(ok) == c and all(o.get("_t_first") for o in ok):
            starts = [o["_t_start"] for o in ok]
            firsts = [o["_t_first"] for o in ok]
            ends = [o["_t_end"] for o in ok]
            latest_first = max(firsts)
            earliest_end = min(ends)
            ov = max(0.0, earliest_end - latest_first)
            decode_span = max(ends) - min(firsts)
            frac = ov / decode_span if decode_span > 0 else 0
            spread_first = max(firsts) - min(firsts)
            if frac >= 0.5:
                mode = "concurrent (batched)"
            elif frac > 0.05:
                mode = "partially overlapping"
            else:
                mode = "queued (serialized)"
            overlap = {"decode_overlap_s": round(ov, 3), "decode_span_s": round(decode_span, 3),
                       "overlap_fraction": round(frac, 3), "first_token_spread_s": round(spread_first, 3),
                       "start_spread_s": round(max(starts) - min(starts), 4)}
        base = min(x["_t_start"] for x in outs)
        streams = []
        for idx, o in enumerate(outs):
            o = dict(o)
            o["start_offset_s"] = round(o["_t_start"] - base, 3)
            o["first_token_offset_s"] = round(o["_t_first"] - base, 3) if o.get("_t_first") else None
            o["end_offset_s"] = round(o["_t_end"] - base, 3)
            o["stream"] = idx + 1
            streams.append(strip_private(o))
        ttfts = [o["client_ttft_ms"] for o in ok if o.get("client_ttft_ms") is not None]
        results["concurrency"]["c%d" % c] = {
            "streams": c,
            "status": "ok" if len(ok) == c else ("partial" if ok else "error"),
            "wall_s": round(wall, 3),
            "total_output_tokens": total_out,
            "aggregate_output_tok_s": round(total_out / wall, 2) if wall > 0 else None,
            "aggregate_decode_tok_s": round(sum(o.get("decode_tok_s") or 0 for o in ok), 2) if ok else None,
            "mean_per_stream_decode_tok_s": r2(statistics.mean([o["decode_tok_s"] for o in ok if o.get("decode_tok_s") is not None])) if ok else None,
            "mean_per_stream_client_decode_tok_s": r2(statistics.mean(dec_rates)) if dec_rates else None,
            "median_ttft_ms": r2(statistics.median(ttfts)) if ttfts else None,
            "max_ttft_ms": max(ttfts) if ttfts else None,
            "execution": mode,
            "overlap": overlap,
            "per_stream": streams,
        }
        cc = results["concurrency"]["c%d" % c]
        log("[concurrency c=%d] wall=%.2fs aggregate_out=%s tok/s per-stream decode=%s ttft median=%s mode=%s" % (
            c, wall, cc["aggregate_output_tok_s"], cc["mean_per_stream_decode_tok_s"], cc["median_ttft_ms"], mode))
    results["memory"]["during_concurrency"] = add_gb(sampler.window(conc_mem_start, time.time()))

    # ---- smoke tests
    smoke_scores = {}
    if not a.skip_smoke:
        with open(os.path.join(HERE, "prompts", "smoke_tests.json")) as f:
            smoke = json.load(f)
        results["smoke_suite_version"] = smoke.get("smoke_suite_version")
        for t in smoke["tests"]:
            tid = t["id"]
            salt = "smoke-%s-%s-%s" % (tid, run_id, uuid.uuid4().hex[:6])
            extra = {}
            try:
                if tid == "needle_64k":
                    n = prompts.lines_for_target(t["target_prompt_tokens"], "needle")
                    text, token, pos = generator.needle_prompt(n, t.get("depth", 0.5), seed=t.get("needle_seed", "needle-v1"))
                    msgs = [{"role": "user", "content": text}]
                    extra = {"needle_token": token, "needle_line_index": pos, "needle_depth": t.get("depth", 0.5),
                             "prompt_lines": n}
                else:
                    msgs = t["messages"]
                r = client.stream(msgs, t["max_tokens"], salt, ignore_eos=False)
            except Exception as e:
                r = {"status": "error", "error": "%s: %s" % (type(e).__name__, e)}
            out = r.pop("output_text", "") or ""
            if r["status"] != "ok":
                score, why = "Broken", "request error: %s" % (r.get("error") or "no output")
            elif tid == "json_tool_call":
                score, why = score_json_tool_call(out, t["expected"])
            elif tid == "needle_64k":
                score, why = score_needle(out, extra["needle_token"])
            else:
                score, why = score_diff(out, t["expected_files"])
            smoke_scores[tid] = score
            results["smoke_tests"][tid] = {"score": score, "reason": why, "output_text": out[:4000],
                                           "request": strip_private(r), **extra}
            log("[smoke %s] %s - %s" % (tid, score, why))

    # ---- memory / telemetry end
    time.sleep(0.5)
    end_snap = add_gb(sampler.snapshot())
    end_snap.pop("t", None)
    sampler.stop()
    sampler.join(timeout=5)
    results["memory"]["end"] = end_snap
    results["memory"]["whole_run"] = add_gb(sampler.window())
    results["memory"]["rss_pids_note"] = "RSS of the benchmark server process and its children only"
    env_after = fill_runtime_version(env_capture(a, "after"), a.runtime_version)
    results["environment"]["after"] = env_after
    results["environment"]["vm_stat_delta"] = vm_delta(env_before, env_after)

    if a.serve_log and os.path.exists(a.serve_log):
        try:
            with open(a.serve_log, "r", errors="replace") as f:
                f.seek(log_offset)
                lines = f.read().splitlines()
            pat = re.compile(r"error|oom|out of memory|memory|refus|exceed|fail|crash|abort|too long|limit", re.I)
            hits = [ln for ln in lines if pat.search(ln) and "memory holds" not in ln]
            results["server_log_notices"] = hits[-40:]
            results["server_log_lines_during_run"] = len(lines)
        except Exception as e:
            results["server_log_notices_error"] = str(e)

    # ---- draft telemetry rollup
    draft = {"per_context": {}}
    tot_d = tot_a = tot_c = 0
    tot_out = 0
    for name, entry in results["context_scaling"].items():
        okr = [x for x in entry["runs"] if x["status"] == "ok" and x.get("draft_n")]
        if not okr:
            continue
        d = sum(x["draft_n"] for x in okr)
        ac = sum(x.get("draft_n_accepted") or 0 for x in okr)
        cy = sum(x.get("draft_cycles") or 0 for x in okr)
        tot_d += d
        tot_a += ac
        tot_c += cy
        tot_out += sum(x.get("completion_tokens") or 0 for x in okr if x.get("draft_cycles"))
        draft["per_context"][name] = {
            "drafted_tokens": d, "accepted_draft_tokens": ac,
            "acceptance_rate": r2(ac / d, 4) if d else None,
            "draft_cycles": cy or None,
            "accepted_draft_tokens_per_cycle": r2(ac / cy, 3) if cy else None,
            "output_tokens_per_cycle": summarize(okr, "output_tokens_per_cycle"),
        }
    draft["context_scaling_total"] = {
        "drafted_tokens": tot_d, "accepted_draft_tokens": tot_a,
        "acceptance_rate": r2(tot_a / tot_d, 4) if tot_d else None,
        "draft_cycles": tot_c or None,
        "accepted_draft_tokens_per_cycle": r2(tot_a / tot_c, 3) if tot_c else None,
        "output_tokens_per_cycle": r2(tot_out / tot_c, 3) if tot_c else None,
    }
    draft["source"] = "per-request response fields timings.draft_n / timings.draft_n_accepted and metrics.speculation.cycles"
    results["draft_telemetry"] = draft

    # ---- overall status
    cs = results["context_scaling"]
    ctx_ok = [k for k, v in cs.items() if v["status"] == "ok"]
    smoke_bad = [k for k, v in smoke_scores.items() if v != "Pass"]
    if len(ctx_ok) == len(CONTEXT_PLAN) and not smoke_bad:
        overall = "working"
    elif ctx_ok:
        overall = "working with caveats"
    else:
        overall = "broken"
    results["status"] = overall
    caveats = []
    for k, v in cs.items():
        if v["status"] != "ok":
            caveats.append("%s context: %s" % (k, v.get("failure") or v["status"]))
        if v.get("all_uncached") is False:
            caveats.append("%s context: prefix cache reuse detected on an uncached run" % k)
    for k, v in smoke_scores.items():
        if v != "Pass":
            caveats.append("smoke %s: %s" % (k, v))
    vd = results["environment"]["vm_stat_delta"]
    if vd.get("swapouts", 0) > 0:
        caveats.append("swapouts increased by %d pages during the run" % vd["swapouts"])
    results["caveats"] = caveats

    compat_info = {
        "mode": compat,
        "cache_salt_sent": client.use_cache_salt,
        "prompt_token_counting": client.count_method,
        "server_timings_seen": client.saw_timings,
        "draft_telemetry_seen": client.saw_draft,
        "status_memory_endpoint": sampler.status_ok,
        "rejected_request_fields": sorted(client.dropped_fields),
        "api_key_sent": bool(api_key),
    }
    if compat != "splash":
        results["compatibility"] = compat_info
        if not client.saw_timings:
            caveats.append("server sent no timings: prefill tok/s = prompt tokens / client TTFT, decode tok/s = "
                           "(output tokens - 1) / (last token - first token), measured client-side")
        if not client.saw_draft:
            caveats.append("no speculative-decoding draft telemetry reported by this runtime")
        if client.count_method == "usage probe (max_tokens=1)":
            caveats.append("prompt tokens counted with usage.prompt_tokens from 1-token probe requests "
                           "(no /v1/chat/completions/count_tokens endpoint)")
        if sampler.status_ok is False:
            caveats.append("no server /status memory endpoint: peak memory is the RSS of the server process "
                           "and its children" if a.serve_pid else
                           "no server /status memory endpoint and no --serve-pid: server peak memory not recorded")
        if client.dropped_fields:
            caveats.append("server rejected request fields, dropped: %s" % ", ".join(sorted(client.dropped_fields)))
        results["memory"]["source"] = ("server /status memory_actual" if sampler.status_ok else
                                       "rss of --serve-pid and children" if a.serve_pid else "not recorded")
    results["caveats"] = caveats

    results["meta"]["finished_local"] = now_iso()
    results["meta"]["duration_s"] = round(time.time() - t_run0, 1)
    results = scrub.obj(results)
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    with open(a.out, "w") as f:
        json.dump(results, f, indent=2)
    log("saved %s (status=%s, %.1f s)" % (a.out, overall, results["meta"]["duration_s"]))


if __name__ == "__main__":
    main()

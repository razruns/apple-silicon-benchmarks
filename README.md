# apple-silicon-benchmarks

Reproducible local AI inference benchmarks on high-memory Apple Silicon, focused on flagship open-weight models, high-bit quants, large MoEs, speculative decoding and long-context workloads up to 128K. Published by **Raz Labs** ([@razruns](https://x.com/razruns)).

Every chart posted on X ([@razruns](https://x.com/razruns)) is generated directly from the raw JSON logs in this repository. No cherry-picked peak runs, no hidden flags.

The goal is a dataset that inference engineers and runtime maintainers can trust: every number in the summaries and charts is generated directly from the raw JSON result files, and every result records the exact hardware, macOS build, runtime version and commit, model hashes, server flags, and run-to-run spread. Failures, regressions and quality problems are recorded, not hidden.

The layout is multi-machine ready: each result carries a public machine_id (for example mac-studio-m5-ultra-512gb), so Mac mini and MacBook results can be added later without changing the schema.

The raw results and summaries are also mirrored to the Hugging Face dataset [razruns/apple-silicon-benchmarks](https://huggingface.co/datasets/razruns/apple-silicon-benchmarks). More from Raz Labs is on the [razruns Hugging Face profile](https://huggingface.co/razruns).

## Latest results at a glance

*All speeds are medians across repeated runs. Full breakdowns are in the detailed tables below and in [summaries/leaderboard.md](summaries/leaderboard.md).*

| Date | Model & quant | Runtime | Draft / spec | Peak prefill (8K) | Peak decode (2K) | 64K cached TTFT | Peak memory | Status | Receipts |
| :--- | :--- | :--- | :--- | ---: | ---: | ---: | ---: | :---: | :--- |
| 2026-12-21 | Qwen4-35B-A3B (MLX 8-bit) | Splash 1.9.1 | DFlash2 | 11,569.9 tok/s | 252.18 tok/s | 33.1 ms | 49.58 GB | Working with caveats | [JSON](results/2026-12/mac-studio-m5-ultra-512gb_splash-1.9.1_qwen4-35b-a3b-mlx-8bit.json) |
| 2026-12-21 | Qwen4-35B-A3B (MLX 8-bit) | Splash 1.9.0 | DFlash2 | 11,427.2 tok/s | 247.05 tok/s | 33.7 ms | 49.74 GB | Working with caveats | [JSON](results/2026-12/mac-studio-m5-ultra-512gb_splash-1.9.0_qwen4-35b-a3b-mlx-8bit.json) |

The caveat on both runs is the multifile_diff smoke test, which returned a correct diff wrapped in a Markdown code fence.

## Hardware baseline

| machine_id | Chip | Memory | Arch | GPU cores | macOS | GPU wired limit |
|---|---|---|---|---:|---|---|
| mac-studio-m5-ultra-512gb | Apple M5 Ultra | 512 GB unified | arm64 | 80 | 27.2.1 (26B131) | 475136 MB |

## Latest results

### Splash 1.9.1

Splash 1.9.1, Qwen4-35B-A3B-mlx-8bit (MLX 8-bit) with the Qwen4-35B-A3B-DFlash2 draft model, harness v1.0.0, 2026-12-21.

Server flags: --offline --host 127.0.0.1 --port 18010 --no-webui --idle-release off --kv-format int8 --activations bf16 --max-memory 72G --max-cache-disk 0

#### Context scaling (uncached, medians)

| Context | Runs | Prompt tok | Prefill tok/s | TTFT ms | Decode tok/s | Decode min-max | Draft acceptance |
|---|---:|---:|---:|---:|---:|---|---:|
| 2K | 3 | 2,053 | 11,254.4 | 187.9 | 252.18 | 245.4-273.4 | 0.311 |
| 8K | 3 | 8,193 | 11,569.9 | 715.1 | 252.58 | 238.6-260.0 | 0.309 |
| 32K | 3 | 32,748 | 11,244.9 | 2,928.8 | 270.28 | 259.7-280.5 | 0.338 |
| 64K | 2 | 65,526 | 10,947.4 | 6,018.4 | 235.57 | 235.3-235.8 | 0.285 |
| 128K | 2 | 131,067 | 10,614.6 | 12,412.6 | 253.47 | 243.5-263.4 | 0.328 |

#### Cached prefix follow-ups (RAM KV cache)

| After | Prompt tok | Cached tok | Cache hit | TTFT ms | Decode tok/s |
|---|---:|---:|---:|---:|---:|
| 8K | 8,480 | 8,448 | 99.6% | 25.8 | 238.27 |
| 32K | 33,034 | 32,992 | 99.9% | 29.3 | 247.06 |
| 64K | 65,813 | 65,760 | 99.9% | 33.1 | 223.62 |

#### Concurrency (~2K prompt, 256 output tokens per stream)

| Streams | Wall s | Aggregate output tok/s | Per-stream decode tok/s | Median TTFT ms | Execution |
|---|---:|---:|---:|---:|---|
| C=1 | 1.42 | 180.6 | 208.8 | 193.9 | single |
| C=2 | 1.91 | 268.4 | 162.2 | 311.3 | concurrent (batched) |
| C=4 | 2.72 | 376.2 | 131.8 | 605.0 | partially overlapping |

#### Smoke tests and memory

| json_tool_call | needle_64k | multifile_diff | Server memory baseline | Server memory peak | Swapouts during run |
|---|---|---|---:|---:|---:|
| Pass | Pass | Degraded | 39.65 GB | 49.58 GB | 0 |

Caveat: multifile_diff produced a correct two-file unified diff, but wrapped it in a Markdown code fence, which the strict scoring marks Degraded.

### Splash 1.9.0 baseline

Splash 1.9.0, Qwen4-35B-A3B-mlx-8bit (MLX 8-bit) with the Qwen4-35B-A3B-DFlash2 draft model, harness v1.0.0, 2026-12-21.

Server flags: --offline --host 127.0.0.1 --port 18010 --no-webui --idle-release off --kv-format int8 --activations bf16 --max-memory 72G --max-cache-disk 0

#### Context scaling (uncached, medians)

| Context | Runs | Prompt tok | Prefill tok/s | TTFT ms | Decode tok/s | Decode min-max | Draft acceptance |
|---|---:|---:|---:|---:|---:|---|---:|
| 2K | 3 | 2,053 | 11,033.7 | 188.4 | 247.05 | 235.7-263.2 | 0.318 |
| 8K | 3 | 8,193 | 11,427.2 | 723.7 | 244.82 | 240.2-257.1 | 0.298 |
| 32K | 3 | 32,747 | 10,918.9 | 3,023.4 | 229.50 | 227.2-256.8 | 0.300 |
| 64K | 2 | 65,526 | 10,690.0 | 6,176.1 | 244.26 | 233.4-255.2 | 0.308 |
| 128K | 2 | 131,068 | 10,397.4 | 12,694.9 | 231.32 | 219.3-243.3 | 0.309 |

#### Cached prefix follow-ups (RAM KV cache)

| After | Prompt tok | Cached tok | Cache hit | TTFT ms | Decode tok/s |
|---|---:|---:|---:|---:|---:|
| 8K | 8,481 | 8,448 | 99.6% | 27.3 | 222.24 |
| 32K | 33,034 | 32,992 | 99.9% | 28.9 | 217.45 |
| 64K | 65,813 | 65,760 | 99.9% | 33.7 | 228.65 |

#### Concurrency (~2K prompt, 256 output tokens per stream)

| Streams | Wall s | Aggregate output tok/s | Per-stream decode tok/s | Median TTFT ms | Execution |
|---|---:|---:|---:|---:|---|
| C=1 | 1.29 | 198.4 | 233.1 | 187.0 | single |
| C=2 | 1.77 | 289.2 | 175.7 | 295.3 | concurrent (batched) |
| C=4 | 2.67 | 384.1 | 139.0 | 584.9 | concurrent (batched) |

#### Smoke tests and memory

| json_tool_call | needle_64k | multifile_diff | Server memory baseline | Server memory peak | Swapouts during run |
|---|---|---|---:|---:|---:|
| Pass | Pass | Degraded | 39.82 GB | 49.74 GB | 0 |

Caveat: multifile_diff produced a correct two-file unified diff, but wrapped it in a Markdown code fence, which the strict scoring marks Degraded.

Full tables: [summaries/leaderboard.md](summaries/leaderboard.md) and [summaries/latest.csv](summaries/latest.csv). Raw data: [results/2026-12/](results/2026-12/).

## Methodology (harness v1.0.0, non-Splash support since v1.1.0)

- **Warm state.** The server does its own startup warmup, then the harness sends one short warmup request that is excluded from the statistics.
- **Requests.** Streaming chat completions, temperature 0, thinking disabled, ignore_eos enabled for the speed tests.
- **Prompts.** Deterministic filler text from harness/prompts/generator.py (prompt suite v1). Each prompt is sized with the server's own token counter so it lands just under the target length.
- **Uncached runs.** Every uncached run starts with a unique nonce line and uses a fresh cache_salt. The harness records cached_tokens and flags any prefix-cache reuse.
- **Context scaling.** 2K, 8K and 32K run 3 times each; 64K runs twice; 128K runs once, or twice if the first run is fast. If a size fails (for example out of memory or a refused request), the error is recorded in the JSON.
- **Statistics.** Median plus min and max across runs; every individual run is kept in the JSON.
- **Timing.** Client TTFT is measured from request start to the first streamed token. Server TTFT, prefill tok/s and decode tok/s come from the server's timings fields.
- **Non-Splash runtimes (v1.1.0).** The harness also runs against `mlx-lm` (`mlx_lm.server`), oMLX and other OpenAI-compatible servers. Any `--runtime` other than `splash` turns on compatibility mode: `cache_salt` is not sent (uncached runs still use a unique nonce line), prompts are sized with `usage.prompt_tokens` from 1-token probe requests when the server has no `/v1/chat/completions/count_tokens` endpoint, and when the server sends no `timings`, prefill tok/s is prompt tokens divided by client TTFT and decode tok/s is (output tokens - 1) divided by the time from the first to the last streamed token. Those client-side measurements are labelled in `prefill_source` and `decode_source`. If the server has no Splash `/status` memory endpoint, peak memory is the RSS of `--serve-pid` and its children. Optional request fields the server rejects are dropped and recorded. Each non-Splash result carries a `compatibility` block and caveats for any Splash-only metric that was unavailable. `--api-key` or `--api-key-env NAME` sends an `Authorization: Bearer` header; the key is never written to the result. Splash runs keep the v1.0.0 behaviour.
- **Cached follow-ups.** A first turn fills the RAM prefix cache, then a chat follow-up reuses the same conversation and cache_salt. The harness records cached tokens, cache hit percentage, TTFT and decode speed.
- **Concurrency.** C=1, C=2 and C=4 streams start together behind a barrier. The harness records aggregate output tok/s, per-stream decode tok/s, median TTFT, wall time, and whether streams ran concurrently (batched) or queued, based on decode overlap.
- **Speculative decoding.** Drafted tokens, accepted draft tokens, acceptance rate and draft cycles are taken from each response, and output tokens per cycle is derived from them.
- **Memory.** Server-reported memory and the RSS of the benchmark server process tree are sampled every 0.25 s. vm_stat (swapouts, swapins, pageins, compressor pages) and memory_pressure are captured before and after the run.
- **Environment.** harness/env_capture.sh records chip, memory, architecture, macOS version and build, GPU wired limit, runtime version and commit, runtime binary hashes, and model config hash and weight size.
- **Smoke tests.** Three deterministic quality checks scored Pass / Degraded / Broken (harness/prompts/smoke_tests.json):
  1. json_tool_call: return only a raw JSON tool-call object matching a given schema.
  2. needle_64k: retrieve a code token placed at about 50% depth in a ~64K-token prompt and return only that token.
  3. multifile_diff: return a unified diff touching app.py and utils.py.
- **Units.** GB means decimal GB (bytes / 1e9). Token counts are as reported by the server.
- **Privacy.** Results use public machine ids only. The harness scrubs hostnames, user names and local paths before saving.

## Repository layout

~~~text
apple-silicon-benchmarks/
├── README.md
├── CHANGELOG.md
├── harness/
│   ├── bench.py               # v1.0 runner, writes one standardized JSON result
│   ├── env_capture.sh         # hardware / OS / runtime / memory capture (JSON)
│   └── prompts/
│       ├── generator.py       # deterministic versioned prompt generator
│       └── smoke_tests.json   # smoke test definitions
├── results/
│   └── 2026-12/               # raw result JSON files
├── summaries/
│   ├── latest.csv             # master table, generated from results/**/*.json
│   └── leaderboard.md         # Markdown tables, generated from results/**/*.json
└── scripts/
    ├── aggregate.py           # builds summaries/ from results/**/*.json
    └── plot.py                # Apple keynote-style Liquid Glass PNG charts from raw JSON
~~~

## How to run

Requirements: macOS on Apple Silicon, Python 3.9 or newer (the harness uses only the standard library), and a running OpenAI-compatible local server. Chart generation (scripts/plot.py) renders HTML/CSS in headless Google Chrome or Chromium and needs no Python packages.

1. Start the runtime you want to benchmark on a local port, with the model and flags you want to record.

2. Run the harness on the same Mac:

~~~bash
python3 harness/bench.py \
  --base-url http://127.0.0.1:18010 \
  --machine-id mac-studio-m5-ultra-512gb \
  --runtime splash \
  --runtime-bin /path/to/runtime/launcher \
  --model-dir /path/to/model \
  --draft-dir /path/to/draft-model \
  --model-name Qwen4-35B-A3B-mlx-8bit \
  --draft-name Qwen4-35B-A3B-DFlash2 \
  --quant "MLX 8-bit" \
  --server-flags "--offline --kv-format int8 --activations bf16 ..." \
  --serve-pid <server pid> \
  --serve-log /path/to/server.log \
  --out results/2026-12/mac-studio-m5-ultra-512gb_<runtime>-<version>_<model>.json
~~~

Local paths are only used to compute hashes and are never written to the result. Use --redact to add extra words that must be scrubbed.

For a non-Splash runtime such as `mlx-lm` or oMLX, start its OpenAI-compatible server on a local port and tag the runtime:

~~~bash
python3 harness/bench.py \
  --base-url http://127.0.0.1:18010 \
  --machine-id mac-studio-m5-ultra-512gb \
  --runtime mlx-lm \
  --runtime-version 0.32.3 \
  --model-dir /path/to/model \
  --model-name <model-name> \
  --quant "MLX 8-bit" \
  --serve-pid <server pid> \
  --serve-log /path/to/server.log \
  --out results/2026-12/mac-studio-m5-ultra-512gb_mlx-lm-<version>_<model>.json
~~~

Use `--runtime omlx` for oMLX. If the server requires an API key, pass `--api-key-env <VAR>` with the name of an environment variable that holds it.

3. Rebuild the summaries:

~~~bash
python3 scripts/aggregate.py
~~~

4. Render charts:

~~~bash
python3 scripts/plot.py --mode single results/2026-12/<result>.json --out charts/card.png
~~~

~~~bash
python3 scripts/plot.py --mode diff results/2026-12/<before>.json results/2026-12/<after>.json --out charts/diff.png
~~~

Capture the environment on its own:

~~~bash
sh harness/env_capture.sh --machine-id mac-studio-m5-ultra-512gb --runtime-bin /path/to/runtime/launcher
~~~

## Versioning

The harness version (currently v1.1.0) and the prompt suite version (currently v1) are stored in every result. If prompt content, lengths or measurement logic change, the version is bumped and noted in [CHANGELOG.md](CHANGELOG.md), so comparisons across a version change are not mistaken for apples-to-apples.

## Reporting regressions and requests

If a number here looks wrong, or a runtime release changes performance on Apple Silicon, open an issue with the runtime version, model, and the result JSON or command used. Reports that include raw JSON are the easiest to reproduce.

## License

The code and results in this repository are released under the [MIT License](LICENSE).

The bundled Satoshi font files (scripts/assets/Satoshi-Regular.woff2 and Satoshi-Medium.woff2) are not covered by the MIT License. Satoshi is designed by the Indian Type Foundry and distributed through Fontshare.

---

Built by Raz ([@razruns](https://x.com/razruns)) · RAZ LABS (Raz Ventures LLC) · MIT License

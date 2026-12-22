# Changelog

All notable changes to the harness, prompt suites, and published results are recorded here.

## v1.1.0 - 2026-12-22

### Added

- Non-Splash support in `harness/bench.py`: `mlx-lm` (`mlx_lm.server`), oMLX and other OpenAI-compatible servers. Any `--runtime` other than `splash`, or `--compat generic`, turns on compatibility mode.
- Prompt sizing from `usage.prompt_tokens` of 1-token probe requests when the server has no `/v1/chat/completions/count_tokens` endpoint.
- Client-side prefill and decode tok/s from the streamed response when the server sends no `timings`, labelled in `prefill_source` and `decode_source`.
- Peak memory from the RSS of `--serve-pid` and its children when the server has no Splash `/status` memory endpoint.
- `--api-key` and `--api-key-env` for servers that require an `Authorization: Bearer` header (the key is never written to the result), `--runtime-version` to record a runtime version, and `--compat` and `--cache-salt` overrides.
- A `compatibility` block in non-Splash results, plus caveats for missing server timings, missing draft telemetry, probe-based token counting, RSS memory and rejected request fields.
- Optional request fields (`ignore_eos`, `stream_options`, `chat_template_kwargs`, `cache_salt`) are dropped and retried when a non-Splash server rejects them.

### Changed

- `cache_salt` is only sent in Splash mode.
- Splash runs keep the v1.0.0 request bodies and result fields unchanged. The result schema stays `apple-silicon-benchmarks/result-1.0`.

## v1.0.0 - 2026-12-21

### Added

- Benchmark harness v1.0.0 (`harness/bench.py`): warmup, uncached context scaling (`2K`, `8K`, `32K`, `64K`, `128K`), cached RAM prefix follow-ups (`8K`, `32K`, `64K`), concurrency (`C=1`, `C=2`, `C=4`), speculative-decoding draft telemetry, memory/`vm_stat` sampling, and a 3-prompt smoke test suite.
- Environment capture script (`harness/env_capture.sh`) recording hardware, macOS build, wired memory limit, runtime version/hashes, and model config/weight hashes.
- Deterministic prompt suite v1 (`harness/prompts/generator.py`) and smoke tests (`harness/prompts/smoke_tests.json`).
- Summary aggregator (`scripts/aggregate.py`) generating `summaries/latest.csv` and `summaries/leaderboard.md` directly from raw JSON results.
- Chart generator (`scripts/plot.py`) rendering 2x Retina (3200x1800) single-run and release-diff cards with bundled Satoshi fonts and Raz Labs brand mark.
- MIT `LICENSE` and `README.md`.

### Results

- Splash 1.9.0 baseline on `mac-studio-m5-ultra-512gb` (`Qwen4-35B-A3B-mlx-8bit` + `Qwen4-35B-A3B-DFlash2`): `results/2026-12/mac-studio-m5-ultra-512gb_splash-1.9.0_qwen4-35b-a3b-mlx-8bit.json`.
- Splash 1.9.1 comparison on `mac-studio-m5-ultra-512gb` (`Qwen4-35B-A3B-mlx-8bit` + `Qwen4-35B-A3B-DFlash2`), identical harness and flags: `results/2026-12/mac-studio-m5-ultra-512gb_splash-1.9.1_qwen4-35b-a3b-mlx-8bit.json`.

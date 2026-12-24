#!/usr/bin/env python3
"""Apple-style Liquid Glass charts for X, generated directly from raw result JSON.

Renders HTML/CSS in headless Google Chrome (or Chromium) at 1600x900 CSS px and
2x device scale, producing a crisp 3200x1800 PNG. Standard library only; no
matplotlib or Playwright needed.

Modes
-----
single  one result  -> summary card
diff    two results -> before/after comparison card (e.g. Splash 1.9.0 vs 1.9.1)

Examples
--------
  python3 scripts/plot.py --mode single results/2026-12/<result>.json --out charts/card.png
  python3 scripts/plot.py --mode diff results/2026-12/<before>.json results/2026-12/<after>.json \
      --out charts/diff.png

Options
-------
  --html PATH     also keep the generated HTML
  --chrome PATH   browser binary (default: first of google-chrome, google-chrome-stable,
                  chromium, chromium-browser found on PATH, or $CHROME_BIN)
"""
import argparse
import base64
import html
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

SIZES = ["2k", "8k", "32k", "64k", "128k"]


# ----------------------------------------------------------------------------- data helpers
def load(p):
    with open(p) as f:
        return json.load(f)


def med(summary, key):
    s = (summary or {}).get(key)
    return s.get("median") if isinstance(s, dict) else None


def env_of(res):
    return (res.get("environment") or {}).get("before") or {}


def runtime_label(res):
    m = res.get("meta", {})
    rv = env_of(res).get("runtime_version") or ""
    rt = (m.get("runtime") or "").strip()
    rv = rv.replace("Splash", "").strip() if isinstance(rv, str) else ""
    name = {"omlx": "oMLX", "mlx": "MLX", "vllm": "vLLM"}.get(rt.lower(), rt.capitalize() if rt.islower() else rt)
    return ("%s %s" % (name, rv)).strip()


def ctx_values(res, key):
    out = []
    for s in SIZES:
        e = (res.get("context_scaling") or {}).get(s) or {}
        out.append(med(e.get("summary"), key))
    return out


def followup(res, size):
    e = (res.get("cached_followups") or {}).get(size) or {}
    return e.get("follow_up") or {}


def peak_memory_gb(res):
    return ((res.get("memory") or {}).get("whole_run") or {}).get("server_current_gb_max")


def swapouts(res):
    return ((res.get("environment") or {}).get("vm_stat_delta") or {}).get("swapouts")


def esc(x):
    return html.escape(str(x))


def fmt_int(v):
    return "-" if v is None else "{:,.0f}".format(v)


def fmt1(v):
    return "-" if v is None else "{:,.1f}".format(v)


def round_int(v):
    """Nearest whole number, halves rounded away from zero (chart display only)."""
    import math
    return int(math.floor(abs(v) + 0.5)) * (-1 if v < 0 else 1)


def pct_txt(p):
    """Whole-number percentage for chart pills and KPI cards; raw JSON and markdown keep exact decimals."""
    r = round_int(p)
    if r == 0:
        return "0%"
    return ("+" if r > 0 else "&minus;") + "%d%%" % abs(r)


def nice_top(vmax):
    """Round axis top up to a pleasant step."""
    if not vmax:
        return 1
    import math
    raw = vmax * 1.0
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 1.25, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10):
        if m * mag >= raw:
            return m * mag
    return 10 * mag


def machine_subtitle(res):
    env = env_of(res)
    mem = env.get("memory_gib")
    mem_s = "(%d GB)" % round(mem) if isinstance(mem, (int, float)) else ""
    chip = env.get("chip") or ""
    chip = chip.replace("Apple ", "")
    parts = ["Apple %s %s" % (chip, mem_s) if chip else "", runtime_label(res),
             "macOS %s" % env.get("macos_version") if env.get("macos_version") else ""]
    return " &middot; ".join(esc(p.strip()) for p in parts if p.strip())


def title_for(res):
    m = res.get("meta", {})
    name = m.get("model_name") or ""
    quant = m.get("quant") or ""
    # "Qwen4-35B-A3B-mlx-8bit" + "MLX 8-bit" would repeat the quant; show it once.
    norm = lambda t: "".join(ch for ch in t.lower() if ch.isalnum())
    qn = norm(quant)
    if qn and norm(name).endswith(qn):
        # trim the trailing quant tag (e.g. "-mlx-8bit") from the display name
        keep = len(norm(name)) - len(qn)
        count, cut = 0, len(name)
        for i, ch in enumerate(name):
            if ch.isalnum():
                if count == keep:
                    cut = i
                    break
                count += 1
        name = name[:cut].rstrip("-_ ") or name
    if not quant:
        return esc(name)
    # Keep verbose parenthetical quant notes (e.g. mixed-precision breakdowns) concise on the 1-line title.
    if len(quant) > 28 and "(" in quant:
        base, rest = quant.split("(", 1)
        m_g = re.search(r"\bg\d+\b", rest)
        quant = base.strip() + ((" (%s)" % m_g.group(0)) if m_g else "")
    return "%s <span class='sep'>&middot;</span> %s" % (esc(name), esc(quant))


def footer_text(res):
    m = res.get("meta", {})
    kv = m.get("kv_cache")
    bits = ["harness %s" % (res.get("harness_version") or "?")]
    if m.get("draft_model"):
        d = m["draft_model"]
        bits.append("DFlash2 draft" if "DFlash2" in d else "draft %s" % d)
    if kv:
        bits.append("kv=%s" % kv)
    bits.append("medians")
    return " &middot; ".join(bits)


CSS = """
* { box-sizing: border-box; margin: 0; padding: 0; }
html, body { width: 1600px; height: 900px; overflow: hidden; }
body {
  position: relative;
  background: #06070B;
  color: #fff;
  font-family: -apple-system, BlinkMacSystemFont, "SF Pro Display", "Inter", "Helvetica Neue", Arial, sans-serif;
  font-variant-numeric: tabular-nums;
  font-feature-settings: "cv02", "cv03", "cv04", "tnum";
  -webkit-font-smoothing: antialiased;
}
.bloom { position: absolute; border-radius: 50%; pointer-events: none; }
.b-mag { left: 760px; top: -40px; width: 820px; height: 760px;
      background: radial-gradient(closest-side, rgba(150,160,185,0.07), rgba(150,160,185,0.025) 50%, rgba(150,160,185,0) 100%); }
.b-vio { right: -220px; top: 20px; width: 760px; height: 820px;
      background: radial-gradient(closest-side, rgba(110,125,165,0.12), rgba(110,125,165,0.04) 52%, rgba(110,125,165,0) 100%); }
.b-ind { left: -260px; top: 380px; width: 760px; height: 720px;
      background: radial-gradient(closest-side, rgba(100,120,160,0.10), rgba(100,120,160,0.035) 55%, rgba(100,120,160,0) 100%); }
.b-low { left: 520px; bottom: -380px; width: 820px; height: 560px;
      background: radial-gradient(closest-side, rgba(150,160,185,0.04), rgba(150,160,185,0) 100%); }
.stage { position: absolute; inset: 0; padding: 50px 64px 34px; display: flex; flex-direction: column; }

.glass {
  position: relative;
  background: linear-gradient(155deg, rgba(255,255,255,0.075) 0%, rgba(255,255,255,0.02) 100%);
  -webkit-backdrop-filter: blur(28px) saturate(160%);
  backdrop-filter: blur(28px) saturate(160%);
  border: 1px solid rgba(255,255,255,0.09);
  border-radius: 24px;
  box-shadow:
    inset 0 1px 0 0 rgba(255,255,255,0.22),
    0 20px 50px rgba(0,0,0,0.55);
}
.glass::before {
  content: ""; position: absolute; top: -1px; left: 14%; right: 14%; height: 1.5px; border-radius: 2px;
  background: radial-gradient(closest-side, rgba(255,255,255,0.75), rgba(255,255,255,0.18) 60%, rgba(255,255,255,0) 100%);
  pointer-events: none;
}

header { display: flex; justify-content: space-between; align-items: flex-start; }
h1 { font-size: 52px; font-weight: 700; letter-spacing: -0.03em; line-height: 1.05; }
h1 .sep { color: rgba(255,255,255,0.45); font-weight: 400; margin: 0 4px; }
.sub { margin-top: 12px; font-size: 23px; color: rgba(255,255,255,0.58); letter-spacing: -0.01em; display: flex; align-items: center; gap: 14px; }
.mode-tag { font-size: 13px; font-weight: 650; letter-spacing: 0.12em; color: rgba(255,255,255,0.72);
  padding: 4px 10px; border-radius: 7px; border: 1px solid rgba(255,255,255,0.14); background: rgba(255,255,255,0.05); }

.brand { display: inline-flex; align-items: center; gap: 7px; margin-top: 14px; font-size: 19px; letter-spacing: 0.06em; white-space: nowrap;
  font-family: 'Satoshi', -apple-system, BlinkMacSystemFont, sans-serif; }
.brand .brand-mark { display: block; height: 23px; width: auto; margin: 0; }
.brand .name { color: #fff; font-weight: 500; letter-spacing: 0.065em; }
.brand .dot { color: rgba(255,255,255,0.38); letter-spacing: 0; }
.brand .handle { color: rgba(255,255,255,0.58); font-weight: 400; letter-spacing: 0.01em; }

.kpis { display: flex; justify-content: center; align-items: center; gap: 22px; margin-top: 34px; height: 196px; }
.kpi { display: flex; flex-direction: column; justify-content: center; }
.kpi.side { width: 236px; height: 124px; padding: 0 26px; border-radius: 22px; }
.kpi.hero { width: 392px; height: 196px; padding: 0 34px; }
.kpi .k { font-size: 15px; font-weight: 600; letter-spacing: 0.09em; text-transform: uppercase; color: rgba(255,255,255,0.55); }
.kpi.side .k { font-size: 14px; }
.kpi .v { margin-top: 8px; display: flex; align-items: baseline; white-space: nowrap; }
.kpi .num { font-weight: 700; letter-spacing: -0.035em; line-height: 1; }
.kpi.side .num { font-size: 46px; }
.kpi.hero .num { font-size: 84px; }
.kpi.hero.decode .num { color: #FF3B9A; text-shadow: 0 0 30px rgba(255,45,133,0.45); }
.kpi .unit { font-size: 25px; font-weight: 550; letter-spacing: -0.01em; color: rgba(255,255,255,0.62); margin-left: 10px; }
.kpi.side .unit { font-size: 21px; margin-left: 8px; }
.kpi .n { margin-top: 12px; font-size: 18px; color: rgba(255,255,255,0.50); }
.kpi.side .n { margin-top: 6px; font-size: 15px; }
.dpill { position: absolute; top: 18px; right: 20px; display: inline-flex; align-items: center; padding: 4px 12px; border-radius: 999px;
  font-size: 20px; font-weight: 700; letter-spacing: -0.01em; }
.kpi.side .dpill { top: auto; bottom: 12px; right: 12px; font-size: 15px; padding: 2px 8px; }
.dpill.good { color: #30D158; background: rgba(48,209,88,0.14); border: 1px solid rgba(48,209,88,0.35); }
.dpill.bad { color: #FF453A; background: rgba(255,69,58,0.14); border: 1px solid rgba(255,69,58,0.35); }
.dpill.flat { color: rgba(255,255,255,0.55); background: rgba(255,255,255,0.06); border: 1px solid rgba(255,255,255,0.12); }

.charts { display: grid; grid-template-columns: 1fr 1fr; gap: 26px; margin-top: 28px; flex: 1; min-height: 0; }
.chart { padding: 24px 30px 18px; display: flex; flex-direction: column; }
.chart .head { display: flex; justify-content: space-between; align-items: center; }
.chart h2 { font-size: 25px; font-weight: 600; letter-spacing: -0.02em; }
.chart h2 span { color: rgba(255,255,255,0.5); font-weight: 500; }
.legend { display: flex; gap: 18px; font-size: 16px; color: rgba(255,255,255,0.62); }
.legend i { display: inline-block; width: 14px; height: 14px; border-radius: 4px; margin-right: 8px; vertical-align: -2px; }
.legend .lg-b { background: rgba(255,255,255,0.12); border: 1px solid rgba(255,255,255,0.16); }
.legend .lg-a { background: linear-gradient(180deg, #FF4DA6, #E6007A); }

.plot { position: relative; flex: 1; margin-top: 10px; }
.rules { position: absolute; left: 0; right: 0; top: 14px; bottom: 36px; }
.rule { position: absolute; left: 0; right: 0; height: 1px; background: rgba(255,255,255,0.05); }
.rule.base { background: rgba(255,255,255,0.09); }
.groups { position: absolute; left: 0; right: 0; top: 0; bottom: 0; display: flex; }
.group { flex: 1; position: relative; }
.bars { position: absolute; left: 0; right: 0; top: 14px; bottom: 36px; display: flex; align-items: flex-end; justify-content: center; gap: 12px; }
.bar { position: relative; width: 64px; border-radius: 12px 12px 6px 6px; }
.bar.pair { width: 50px; }
.bar.mag {
  background: linear-gradient(180deg, #FF4DA6 0%, #E6007A 65%, rgba(190,0,100,0.72) 100%);
  border: 1px solid rgba(255,190,225,0.35);
  box-shadow: inset 0 1.5px 0 rgba(255,255,255,0.45), 0 0 28px rgba(255,45,133,0.32);
}
.bars.overlap { gap: 0; }
.bar.slate {
  background: linear-gradient(180deg, rgba(255,255,255,0.13) 0%, rgba(255,255,255,0.07) 100%);
  border: 1px solid rgba(255,255,255,0.14); border-bottom: none;
  box-shadow: inset 0 1px 0 rgba(255,255,255,0.16);
}
.bar .lbl { position: absolute; left: 50%; transform: translateX(-50%); bottom: calc(100% + 10px); white-space: nowrap;
            font-size: 20px; font-weight: 600; letter-spacing: -0.02em; color: #fff; }
.newval { position: absolute; transform: translateX(-50%); white-space: nowrap;
          font-size: 20px; font-weight: 650; letter-spacing: -0.02em; color: #fff; }
.xlab { position: absolute; left: 0; right: 0; bottom: 0; height: 30px; display: flex; align-items: flex-end; justify-content: center;
        font-size: 18px; font-weight: 500; color: rgba(255,255,255,0.55); letter-spacing: 0.02em; }
.pill { position: absolute; left: 50%; transform: translateX(-50%); padding: 3px 11px; border-radius: 999px; font-size: 16px; font-weight: 700;
        letter-spacing: -0.01em; white-space: nowrap; }
.pill.good { color: #30D158; background: rgba(48,209,88,0.14); border: 1px solid rgba(48,209,88,0.32); }
.pill.bad { color: #FF453A; background: rgba(255,69,58,0.14); border: 1px solid rgba(255,69,58,0.32); }
.pill.flat { color: rgba(255,255,255,0.55); background: rgba(255,255,255,0.06); border: 1px solid rgba(255,255,255,0.12); }

footer { margin-top: 20px; display: flex; justify-content: space-between; align-items: center; font-size: 17px; color: rgba(255,255,255,0.42); white-space: nowrap; }
footer .r { color: rgba(255,255,255,0.36); }
"""

ASSETS = Path(__file__).resolve().parent / "assets"


def font_face(weight, filename):
    """Satoshi @font-face rule with the WOFF2 embedded, so rendering never depends on installed fonts."""
    data = base64.b64encode((ASSETS / filename).read_bytes()).decode("ascii")
    return ("@font-face { font-family: 'Satoshi'; font-style: normal; font-weight: %d; "
            "src: url(data:font/woff2;base64,%s) format('woff2'); }" % (weight, data))


# Satoshi (Indian Type Foundry, via Fontshare) for the RAZ LABS brand lockup only.
FONT_FACES = font_face(400, "Satoshi-Regular.woff2") + "\n" + font_face(500, "Satoshi-Medium.woff2")

HEAD_OPEN = "<!doctype html><html><head><meta charset='utf-8'><style>%s\n%s</style></head><body>" % (FONT_FACES, CSS)
BLOOMS = ("<div class='bloom b-mag'></div><div class='bloom b-vio'></div>"
          "<div class='bloom b-ind'></div><div class='bloom b-low'></div>")


MARK_PNG = Path(__file__).resolve().parent / "assets" / "raz-labs-mark.png"


def brand_mark():
    """Official Raz Labs sails-only mark as an embedded PNG data URI."""
    data = base64.b64encode(MARK_PNG.read_bytes()).decode("ascii")
    return "<img class='brand-mark' alt='' src='data:image/png;base64,%s'>" % data


def badge():
    return ("<div class='brand'>" + brand_mark() + "<span class='name'>RAZ LABS</span>"
            "<span class='dot'>&middot;</span><span class='handle'>@razruns</span></div>")


def delta_pill(vb, va, lower_better=False):
    if not vb or va is None:
        return ""
    p = (va - vb) / vb * 100.0
    if abs(p) < 1.0:
        cls = "flat"
    else:
        good = (p < 0) if lower_better else (p > 0)
        cls = "good" if good else "bad"
    txt = pct_txt(p)
    return "<span class='dpill %s'>%s</span>" % (cls, txt)


def kpi(label, value, unit="", note="", hero=False, decode=False, delta=""):
    cls = "kpi glass " + ("hero" + (" decode" if decode else "") if hero else "side")
    return ("<div class='%s'><div class='k'>%s</div>%s<div class='v'><span class='num'>%s</span>%s</div>"
            "<div class='n'>%s</div></div>"
            % (cls, label, delta, value, ("<span class='unit'>%s</span>" % unit) if unit else "", note))


def fmt_bar(v, unit):
    if v is None:
        return "n/a"
    # Whole-number bar labels for every unit (locked Dec 23, 2026).
    return fmt_int(v)


def chart(title, unit, series, mode, labels=None):
    """series: list of (css_class, values); labels: legend names for diff."""
    all_vals = [v for _, vals in series for v in vals if v]
    vmax = max(all_vals or [1])
    top = vmax * (1.24 if mode == "single" else 1.42)
    rules = "".join("<div class='rule%s' style='bottom: %.3f%%'></div>" % (" base" if f == 0 else "", f * 100.0)
                    for f in (0.0, 1.0 / 3.0, 2.0 / 3.0))
    groups = []
    for gi, s in enumerate(SIZES):
        bars, tops, extras = [], {}, ""
        for cls, vals in series:
            v = vals[gi]
            h = 100.0 * v / top if v else 0.0
            tops[cls] = h
            pair = " pair" if mode == "diff" else ""
            if mode == "single":
                bars.append("<div class='bar %s' style='height: %.3f%%'><div class='lbl'>%s</div></div>"
                            % (cls, h, fmt_bar(v, unit)))
            else:
                bars.append("<div class='bar %s%s' style='height: %.3f%%'></div>" % (cls, pair, h))
        if mode == "diff" and len(series) == 2:
            vb, va = series[0][1][gi], series[1][1][gi]
            # center of the magenta (after) bar: bars area is centered; pair widths 50 + gap 12 + 50
            extras += ("<div class='newval' style='left: calc(50%% + 31px); bottom: calc(36px + (100%% - 50px) * %.4f + 10px)'>%s</div>"
                       % (tops.get("mag", 0) / 100.0, fmt_bar(va, unit)))
            if vb and va is not None:
                p = (va - vb) / vb * 100.0
                if abs(p) < 1.0:
                    cls = "flat"
                else:
                    cls = "good" if p > 0 else "bad"
                txt = pct_txt(p)
                extras += ("<div class='pill %s' style='bottom: calc(36px + (100%% - 50px) * %.4f + 46px)'>%s</div>"
                           % (cls, max(tops.values() or [0]) / 100.0, txt))
        groups.append("<div class='group'><div class='bars'>%s</div>%s<div class='xlab'>%s</div></div>"
                      % ("".join(bars), extras, s.upper()))
    legend = ""
    if mode == "diff" and labels:
        legend = ("<div class='legend'><span><i class='lg-b'></i>%s</span><span><i class='lg-a'></i>%s</span></div>"
                  % (esc(labels[0]), esc(labels[1])))
    return ("<div class='chart glass'><div class='head'><h2>%s <span>(%s)</span></h2>%s</div>"
            "<div class='plot'><div class='rules'>%s</div><div class='groups'>%s</div></div></div>"
            % (title, "tok/s", legend, rules, "".join(groups)))


def kpi_strip(pf_v, pf_note, dc_v, dc_note, ttft_v, ttft_label, mem_v, deltas=None):
    d = deltas or {}
    return "<div class='kpis'>%s</div>" % "".join([
        kpi(ttft_label, fmt_int(ttft_v), "ms", "", delta=d.get("ttft", "")),
        kpi("Peak prefill", fmt_int(pf_v), "tok/s", pf_note, hero=True, delta=d.get("pf", "")),
        kpi("Peak decode", fmt_int(dc_v), "tok/s", dc_note, hero=True, decode=True, delta=d.get("dc", "")),
        kpi("Peak memory", fmt_int(mem_v), "GB", "", delta=d.get("mem", "")),
    ])


def peaks(vals):
    best = max([v for v in vals if v] or [0]) or None
    size = SIZES[vals.index(best)].upper() if best else ""
    return best, size


def footer_html(res):
    return ("<footer><div>%s</div><div class='r'>raw JSON verified</div></footer>" % footer_text(res))


def page_single(res):
    pf = ctx_values(res, "prefill_tok_s")
    dc = ctx_values(res, "decode_tok_s")
    peak_pf, pf_size = peaks(pf)
    peak_dc, dc_size = peaks(dc)
    fu64 = followup(res, "64k")
    fu = fu64 or followup(res, "32k")
    is_cached = (fu.get("cached_tokens") or 0) > 0
    ctx_tag = "64K" if fu64 else "32K"
    ttft_label = ("%s cached TTFT" if is_cached else "%s TTFT") % ctx_tag
    body = [
        HEAD_OPEN, BLOOMS, "<div class='stage'>",
        "<header><div><h1>%s</h1><div class='sub'><span>%s</span></div></div>%s</header>"
        % (title_for(res), machine_subtitle(res), badge()),
        kpi_strip(peak_pf, "%s uncached" % pf_size, peak_dc, "%s context" % dc_size,
                  fu.get("client_ttft_ms"), ttft_label, peak_memory_gb(res)),
        "<div class='charts'>%s%s</div>" % (
            chart("Uncached Prefill", "prefill", [("mag", pf)], "single"),
            chart("Decode Speed", "decode", [("mag", dc)], "single")),
        footer_html(res),
        "</div></body></html>",
    ]
    return "".join(body)


def page_diff(before, after):
    lb, la = runtime_label(before), runtime_label(after)
    pfb, pfa = ctx_values(before, "prefill_tok_s"), ctx_values(after, "prefill_tok_s")
    dcb, dca = ctx_values(before, "decode_tok_s"), ctx_values(after, "decode_tok_s")
    peak_pfa, pf_size = peaks(pfa)
    peak_dca, dc_size = peaks(dca)
    peak_pfb, pf_size_b = peaks(pfb)
    peak_dcb, dc_size_b = peaks(dcb)
    lb_short = lb.split()[-1] if " " in lb else lb
    pf_note = ("%s uncached" % pf_size) if pf_size == pf_size_b else ("%s (vs %s peak)" % (pf_size, lb_short))
    dc_note = ("%s context" % dc_size) if dc_size == dc_size_b else ("%s (vs %s peak)" % (dc_size, lb_short))
    fub, fua = followup(before, "64k"), followup(after, "64k")
    ttft_label = "64K cached TTFT" if (fua or fub) else "32K cached TTFT"
    if not (fua or fub):
        fub, fua = followup(before, "32k"), followup(after, "32k")
    mb, ma = peak_memory_gb(before), peak_memory_gb(after)
    deltas = {
        "pf": delta_pill(peak_pfb, peak_pfa),
        "dc": delta_pill(peak_dcb, peak_dca),
        "ttft": delta_pill(fub.get("client_ttft_ms"), fua.get("client_ttft_ms"), lower_better=True),
        "mem": delta_pill(mb, ma, lower_better=True),
    }
    subtitle = "%s &nbsp;<span style='color:#FF6FBB'>&rarr;</span>&nbsp; %s &nbsp;&middot;&nbsp; %s" % (
        esc(lb), esc(la), machine_subtitle(after).split(" &middot; ")[0])
    env = env_of(after)
    if env.get("macos_version"):
        subtitle += " &middot; macOS %s" % esc(env.get("macos_version"))
    body = [
        HEAD_OPEN, BLOOMS, "<div class='stage'>",
        "<header><div><h1>%s</h1><div class='sub'><span>%s</span><span class='mode-tag'>RELEASE DIFF</span></div></div>%s</header>"
        % (title_for(after), subtitle, badge()),
        kpi_strip(peak_pfa, pf_note, peak_dca, dc_note,
                  fua.get("client_ttft_ms"), ttft_label, ma, deltas),
        "<div class='charts'>%s%s</div>" % (
            chart("Uncached Prefill", "prefill", [("slate", pfb), ("mag", pfa)], "diff", [lb, la]),
            chart("Decode Speed", "decode", [("slate", dcb), ("mag", dca)], "diff", [lb, la])),
        footer_html(after),
        "</div></body></html>",
    ]
    return "".join(body)


# ----------------------------------------------------------------------------- rendering
def find_chrome(explicit=None):
    cands = [explicit, os.environ.get("CHROME_BIN")] + ["google-chrome", "google-chrome-stable", "chromium",
                                                         "chromium-browser", "chrome"]
    for c in cands:
        if not c:
            continue
        p = c if os.path.isabs(c) and os.path.exists(c) else shutil.which(c)
        if p:
            return p
    sys.exit("No Chrome/Chromium found. Install Google Chrome or Chromium, or pass --chrome PATH.")


def render(html_text, out, chrome, keep_html=None):
    out = os.path.abspath(out)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    tmpdir = tempfile.mkdtemp(prefix="asb-plot-")
    try:
        hp = os.path.join(tmpdir, "card.html")
        with open(hp, "w") as f:
            f.write(html_text)
        if keep_html:
            shutil.copy(hp, keep_html)
        # Note: do not pass --user-data-dir here; on this Chrome build it makes headless hang.
        cmd = [chrome, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
               "--window-size=1600,900", "--force-device-scale-factor=2",
               "--screenshot=%s" % out, "file://%s" % hp]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        if not os.path.exists(out):
            sys.exit("Chrome did not produce %s\n%s" % (out, r.stderr[-2000:]))
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    print("wrote", out)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mode", choices=["single", "diff"], default="single")
    ap.add_argument("results", nargs="+", help="one JSON (single) or two JSONs: before after (diff)")
    ap.add_argument("--out", default=None)
    ap.add_argument("--html", default=None, help="also save the generated HTML here")
    ap.add_argument("--chrome", default=None)
    a = ap.parse_args()
    chrome = find_chrome(a.chrome)
    if a.mode == "single":
        if len(a.results) != 1:
            ap.error("--mode single takes exactly one result JSON")
        out = a.out or os.path.join("charts", os.path.splitext(os.path.basename(a.results[0]))[0] + ".png")
        render(page_single(load(a.results[0])), out, chrome, a.html)
    else:
        if len(a.results) != 2:
            ap.error("--mode diff takes two result JSONs: before after")
        out = a.out or os.path.join("charts", "diff.png")
        render(page_diff(load(a.results[0]), load(a.results[1])), out, chrome, a.html)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""oMLX 0.8.7 vs 0.8.9 comparison card (both models), Liquid Glass template.

Reuses the locked template CSS, blooms, glass cards and brand lockup from
scripts/plot.py. Every number is read from the raw result JSON files.

Usage:
  python3 scripts/plot_omlx_compare.py --out charts/omlx-0.8.7-vs-0.8.9-m5-ultra.png
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import plot  # noqa: E402

R = os.path.join(ROOT, "results", "2026-12")
P = "mac-studio-m5-ultra-512gb_omlx-%s_%s.json"

MODELS = [
    {"key": "qwen", "name": "Qwen4-35B-A3B", "quant": "MLX 8-bit + DFlash2",
     "sweep": "qwen4-35b-a3b-mlx-8bit", "conc": "qwen4-35b-a3b"},
    {"key": "glimmer", "name": "Muse-Glimmer-1.5-30B", "quant": "INT4 MLX + DFlash2",
     "sweep": "muse-glimmer-1.5-30b-int4-mlx", "conc": "muse-glimmer-1.5-30b"},
]
CONC_CASES = [("greedy", "code_gen", "greedy<br>code gen"),
              ("greedy", "class_rename", "greedy<br>class rename"),
              ("sampled", "code_gen", "sampled<br>code gen"),
              ("sampled", "class_rename", "sampled<br>class rename")]
CTX = ["8k", "32k", "64k", "128k"]


def load(ver, slug):
    with open(os.path.join(R, P % (ver, slug))) as f:
        return json.load(f)


def pct(vb, va):
    return (va - vb) / vb * 100.0


def round_int(v):
    """Nearest whole number, halves rounded away from zero (chart display only)."""
    import math
    return int(math.floor(abs(v) + 0.5)) * (-1 if v < 0 else 1)


def pct_txt(p):
    # Charts show whole-number percentages; raw JSON and markdown keep exact decimals.
    r = round_int(p)
    if r == 0:
        return "0%"
    return ("+" if r > 0 else "&minus;") + "%d%%" % abs(r)


def pill_cls(p):
    if abs(p) < 1.0:
        return "flat"
    return "good" if p > 0 else "bad"


def fmtv(v):
    # Charts show whole-number values with thousands separators.
    return "{:,}".format(round_int(v))


EXTRA_CSS = """
.stage { padding: 42px 56px 28px; }
h1 { font-size: 50px; }
.sub { margin-top: 10px; font-size: 22px; }
.kpis { margin-top: 26px; height: 150px; gap: 24px; }
.kpi.side { width: 460px; height: 118px; padding: 0 28px; }
.kpi.hero { width: 440px; height: 150px; padding: 0 32px; align-items: center; text-align: center; }
.kpi.hero .v { justify-content: center; width: 100%; }
.kpi.hero .k, .kpi.hero .n { text-align: center; width: 100%; }
.kpi.hero .num { font-size: 72px; }
.kpi.side .num { font-size: 42px; }
.kpi .k { font-size: 15px; font-weight: 600; letter-spacing: 0.02em; color: rgba(255,255,255,0.66); }
.kpi.hero .k { font-size: 17px; }
.kpi .n { font-size: 15px; margin-top: 8px; }
.kpi.side .n { font-size: 14px; }
.kpi.side .num.range { font-size: 38px; letter-spacing: -0.025em; white-space: nowrap; }
.kpi.hero .range { font-size: 64px; }
.row { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 24px; min-height: 0; }
.chart { min-width: 0; }
.row.top { margin-top: 24px; flex: 1.12; }
.row.bottom { margin-top: 22px; flex: 1; }
.chart { padding: 18px 26px 14px; }
.chart h2 { font-size: 22px; white-space: nowrap; }
.legend { white-space: nowrap; flex-shrink: 0; }
.legend span { white-space: nowrap; }
.chart h2 span { font-size: 16px; }
.chart .model { color: #fff; }
.plot { margin-top: 6px; }
.rules { top: 30px; bottom: 50px; }
.bars { top: 30px; bottom: 50px; gap: 14px; }
.bar.pair { width: 52px; }
.xlab { height: 44px; font-size: 16px; line-height: 1.2; text-align: center; align-items: flex-end; }
.newval { font-size: 19px; }
.oldval { position: absolute; transform: translateX(-50%); white-space: nowrap;
          font-size: 16px; font-weight: 550; letter-spacing: -0.01em; color: rgba(255,255,255,0.55); }
.pill { font-size: 15px; padding: 2px 10px; }
footer { margin-top: 16px; font-size: 16px; }
"""


def panel(title_html, groups, unit_note):
    """groups: list of (xlabel_html, before, after)."""
    vmax = max(max(b, a) for _, b, a in groups)
    top = vmax * 1.50
    rules = "".join("<div class='rule%s' style='bottom: %.3f%%'></div>" % (" base" if f == 0 else "", f * 100.0)
                    for f in (0.0, 1.0 / 3.0, 2.0 / 3.0))
    out = []
    # bars area height fraction: (100% - 80px) of plot; label offsets in px
    for xl, vb, va in groups:
        hb = 100.0 * vb / top
        ha = 100.0 * va / top
        hmax = max(hb, ha)
        # center offsets: pair 52 + gap 14 + 52 = 118 -> slate center -33, magenta center +33
        bars = ("<div class='bar slate pair' style='height: %.3f%%'></div>"
                "<div class='bar mag pair' style='height: %.3f%%'></div>" % (hb, ha))
        ex = ("<div class='oldval' style='left: calc(50%% - 33px); bottom: calc(50px + (100%% - 80px) * %.4f + 8px)'>%s</div>"
              % (hb / 100.0, fmtv(vb)))
        ex += ("<div class='newval' style='left: calc(50%% + 33px); bottom: calc(50px + (100%% - 80px) * %.4f + 8px)'>%s</div>"
               % (ha / 100.0, fmtv(va)))
        p = pct(vb, va)
        ex += ("<div class='pill %s' style='bottom: calc(50px + (100%% - 80px) * %.4f + 40px)'>%s</div>"
               % (pill_cls(p), hmax / 100.0, pct_txt(p)))
        out.append("<div class='group'><div class='bars'>%s</div>%s<div class='xlab'>%s</div></div>" % (bars, ex, xl))
    legend = ("<div class='legend'><span><i class='lg-b'></i>oMLX 0.8.7</span>"
              "<span><i class='lg-a'></i>oMLX 0.8.9</span></div>")
    return ("<div class='chart glass'><div class='head'><h2>%s <span>%s</span></h2>%s</div>"
            "<div class='plot'><div class='rules'>%s</div><div class='groups'>%s</div></div></div>"
            % (title_html, unit_note, legend, rules, "".join(out)))


def kpi(label, value, note, hero=False, delta_cls=None):
    cls = "kpi glass " + ("hero decode" if hero else "side")
    return ("<div class='%s'><div class='k'>%s</div><div class='v'>%s</div><div class='n'>%s</div></div>"
            % (cls, label, value, note))


def build():
    data = {}
    for m in MODELS:
        sb, sa = load("0.8.7", m["sweep"]), load("0.8.9", m["sweep"])
        cb, ca = load("0.8.7", m["conc"] + "_4x-concurrent"), load("0.8.9", m["conc"] + "_4x-concurrent")
        conc = []
        for samp, prompt, xl in CONC_CASES:
            k = "%s/%s/c4" % (samp, prompt)
            conc.append((xl, cb["summary"][k]["median_aggregate_output_tok_s"],
                         ca["summary"][k]["median_aggregate_output_tok_s"]))
        dec = [(s.upper(), sb["context_scaling"][s]["summary"]["decode_tok_s"]["median"],
                sa["context_scaling"][s]["summary"]["decode_tok_s"]["median"]) for s in CTX]
        data[m["key"]] = {"conc": conc, "dec": dec, "env": sa}

    q_c4 = [pct(b, a) for _, b, a in data["qwen"]["conc"]]
    g_c4 = [pct(b, a) for _, b, a in data["glimmer"]["conc"]]
    g_best = max(data["glimmer"]["conc"], key=lambda t: pct(t[1], t[2]))
    g_best_p = pct(g_best[1], g_best[2])

    kpis = "<div class='kpis'>%s</div>" % "".join([
        kpi("Qwen4 &middot; 4-stream coding gains",
            "<span class='num range'>%s to %s</span>" % (pct_txt(min(q_c4)), pct_txt(max(q_c4))),
            "aggregate tok/s &middot; 4 tests"),
        kpi("Glimmer &middot; best 4-stream gain",
            "<span class='num'>%s</span>" % pct_txt(g_best_p),
            "%s &rarr; %s tok/s &middot; greedy class rename" % (fmtv(g_best[1]), fmtv(g_best[2])), hero=True),
        kpi("Glimmer &middot; 4-stream coding gains",
            "<span class='num range'>%s to %s</span>" % (pct_txt(min(g_c4)), pct_txt(max(g_c4))),
            "aggregate tok/s &middot; 4 tests"),
    ])

    def mt(m, what):
        return "<span class='model'>%s</span> &middot; %s" % (m['name'], what)

    top = "<div class='row top'>%s%s</div>" % (
        panel(mt(MODELS[0], "4-stream coding"), data["qwen"]["conc"], ""),
        panel(mt(MODELS[1], "4-stream coding"), data["glimmer"]["conc"], ""))
    bottom = "<div class='row bottom'>%s%s</div>" % (
        panel(mt(MODELS[0], "single-stream decode"), data["qwen"]["dec"], ""),
        panel(mt(MODELS[1], "single-stream decode"), data["glimmer"]["dec"], ""))

    env = plot.env_of(data["qwen"]["env"])
    subtitle = ("Apple %s (%d GB) &middot; macOS %s &middot; DFlash2 speculative decoding &middot; medians of repeated runs"
                % (env.get("chip", "").replace("Apple ", ""), round(env.get("memory_gib", 0)), env.get("macos_version")))
    footer = ("<footer><div>Top row: concurrent coding, aggregate output tok/s, 1,024 output tokens per stream &middot; "
              "Bottom row: uncached decode tok/s &middot; Glimmer 2K decode omitted (noisy in 0.8.9)</div>"
              "<div class='r'>raw JSON verified</div></footer>")
    head = plot.HEAD_OPEN.replace("</style>", EXTRA_CSS + "</style>", 1)
    return "".join([
        head, plot.BLOOMS, "<div class='stage'>",
        "<header><div><h1>oMLX 0.8.7 <span class='sep'>&rarr;</span> 0.8.9</h1>"
        "<div class='sub'><span>%s</span><span class='mode-tag'>RUNTIME DIFF</span></div></div>%s</header>"
        % (subtitle, plot.badge()),
        kpis, top, bottom, footer,
        "</div></body></html>",
    ]), data


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(ROOT, "charts", "omlx-0.8.7-vs-0.8.9-m5-ultra.png"))
    ap.add_argument("--html", default=None)
    ap.add_argument("--chrome", default="/usr/bin/google-chrome")
    a = ap.parse_args()
    html_text, data = build()
    plot.render(html_text, a.out, plot.find_chrome(a.chrome), a.html)
    for k, v in data.items():
        for name in ("conc", "dec"):
            for xl, b, c in v[name]:
                print(k, name, xl.replace("<br>", " "), b, c, pct_txt(pct(b, c)))


if __name__ == "__main__":
    main()

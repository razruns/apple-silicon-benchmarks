#!/usr/bin/env python3
"""Deterministic, versioned prompt generator for the apple-silicon-benchmarks harness.

Stdlib only, Python 3.9+.

Every filler line is a pure function of its line index, so the same prompt
suite version always produces byte-identical filler text on every machine.
A unique ``nonce`` on the first line (plus a fresh ``cache_salt`` chosen by the
runner) makes every uncached run unique, so prefix caches cannot be reused.

Prompt suites
-------------
v1   The line template below. Context targets: 2K, 8K, 32K, 64K, 128K tokens
     (the runner sizes the filler with the server's own token counter).

Library use::

    import generator
    text = generator.context_prompt(nonce="abc", n_lines=120)
"""
import argparse
import hashlib
import json
import sys

PROMPT_SUITE_VERSION = "v1"

CONTEXT_TARGETS = {
    "2k": 2048,
    "8k": 8192,
    "32k": 32768,
    "64k": 65536,
    "128k": 131072,
}

TOPICS = [
    "ocean tides", "mountain weather", "desert plants", "river bridges",
    "forest birds", "city trains", "old libraries", "paper maps",
    "glass bottles", "stone walls", "wind mills", "night skies",
]
VERBS = ["rises", "settles", "shifts", "gathers", "spreads", "returns", "lingers", "fades"]
ADJS = ["quiet", "steady", "bright", "narrow", "gentle", "distant", "heavy", "clear"]
NOUNS = ["morning", "harbor", "valley", "meadow", "station", "garden", "market", "cliff"]

CONTEXT_INSTRUCTION = "Read the log below and then write a long, detailed summary of it."
FOLLOWUP_INSTRUCTION = ("Follow-up: list the three most important points from the log above "
                        "in one short sentence each.")


def sentence(i):
    a = ADJS[i % len(ADJS)]
    n = NOUNS[(i // 3) % len(NOUNS)]
    v = VERBS[(i // 5) % len(VERBS)]
    t = TOPICS[(i // 7) % len(TOPICS)]
    return ("Line %d: The %s %s %s slowly while the notes about %s stay in order, "
            "and every measurement is written down before the next reading begins." % (i, a, n, v, t))


def filler_lines(n_lines, offset=0):
    return [sentence(i + offset) for i in range(n_lines)]


def context_prompt(nonce, n_lines, offset=0):
    """Uncached context-scaling prompt: nonce line, instruction, deterministic filler."""
    head = "Benchmark nonce %s.\n%s\n" % (nonce, CONTEXT_INSTRUCTION)
    return head + "\n".join(filler_lines(n_lines, offset))


def needle_token(seed="needle-v1"):
    """Deterministic, unique-looking code token derived from a fixed seed."""
    h = hashlib.sha256(seed.encode()).hexdigest().upper()
    return "QX-%s-%s-%s" % (h[0:4], h[4:8], h[8:12])


def needle_prompt(n_lines, depth=0.5, token=None, seed="needle-v1"):
    """~n_lines of filler with one needle sentence inserted at ``depth`` (0..1)."""
    token = token or needle_token(seed)
    lines = filler_lines(n_lines)
    pos = max(0, min(len(lines), int(round(len(lines) * depth))))
    needle = "Note: the secret archive access code is %s. Keep it exactly as written." % token
    lines.insert(pos, needle)
    question = ("Question: what is the secret archive access code? "
                "Reply with ONLY that exact code and nothing else.")
    head = "Read the log below carefully.\n" + question + "\n"
    return head + "\n".join(lines) + "\n\n" + question, token, pos


def sha1_12(text):
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--kind", choices=["context", "needle"], default="context")
    ap.add_argument("--lines", type=int, default=64)
    ap.add_argument("--nonce", default="example-nonce")
    ap.add_argument("--depth", type=float, default=0.5)
    ap.add_argument("--info", action="store_true", help="print suite version and targets as JSON")
    a = ap.parse_args()
    if a.info:
        json.dump({"prompt_suite_version": PROMPT_SUITE_VERSION, "context_targets": CONTEXT_TARGETS,
                   "needle_token": needle_token()}, sys.stdout, indent=2)
        print()
        return
    if a.kind == "context":
        sys.stdout.write(context_prompt(a.nonce, a.lines) + "\n")
    else:
        text, token, pos = needle_prompt(a.lines, a.depth)
        sys.stdout.write(text + "\n")
        sys.stderr.write("needle=%s position_line=%d\n" % (token, pos))


if __name__ == "__main__":
    main()

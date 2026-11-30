#!/usr/bin/env python3
"""
netsub_cli.py -- ROFNET netsub orchestration glue (used by rofnet-hourly.sh).

outbound: parse 128 outbound artifacts (nt.<base> files + Nsubs.READ), dedupe
          against state, emit concatenated -NetSubs- records for board II's n.temp.
inbound:  parse a DS2 n.<node> batch, drop board III-origin records, map to 128
          bases, emit per-base nr. batch files + a map of CBM filenames.
"""
from __future__ import annotations
import sys, os, json, argparse
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import netsub_bridge as nb

def load_state(p):
    if os.path.exists(p):
        return json.load(open(p))
    return {"relayed": []}

def save_state(p, st):
    tmp = p + ".tmp"
    json.dump(st, open(tmp, "w"), indent=1)
    os.replace(tmp, p)

def cmd_outbound(a):
    st = load_state(a.state)
    seen = {tuple(k) for k in st["relayed"]}
    msgs = []
    for spec in a.nt or []:
        path, base = spec.rsplit(":", 1)
        if os.path.exists(path) and os.path.getsize(path):
            msgs += nb.parse_nt(open(path, "rb").read(), base)
    if a.nsubs_read and os.path.exists(a.nsubs_read) and os.path.getsize(a.nsubs_read):
        msgs += nb.parse_nsubs_read(open(a.nsubs_read, "rb").read())
    new, out, skipped = [], [], 0
    for m in msgs:
        if m.key() in seen or m.key() in {x.key() for x in new}:
            continue
        rec = nb.build_netsubs(m)
        if rec is None:
            skipped += 1
            print(f"  skip (no DS2 base): [{m.base}] {m.title}")
            continue
        new.append(m); out.append(rec)
        print(f"  NEW: [{m.base}] {m.author}: {m.title}")
    open(a.out, "wb").write(b"".join(out))
    print(f"outbound: {len(out)} new record(s), {skipped} skipped, -> {a.out}")
    if a.commit and new:
        st["relayed"] += [list(m.key()) for m in new]
        save_state(a.state, st)
        print(f"state: {len(st['relayed'])} total relayed")

def cmd_inbound(a):
    bases = [b for b in a.bases.split("|") if b]
    data = open(a.infile, "rb").read()
    msgs = nb.parse_netsubs(data)
    groups = {}
    dropped = unmapped = 0
    for m in msgs:
        if m.origin.strip().lower() == nb.ROF3_ORIGIN.lower():
            dropped += 1; continue
        b128 = nb.map_to_128_base(m.base, bases)
        if b128 is None:
            unmapped += 1
            print(f"  unmapped sub {m.base!r}: {m.title}")
            continue
        groups.setdefault(b128, []).append(m)
    os.makedirs(a.outdir, exist_ok=True)
    mapf = open(os.path.join(a.outdir, "nr-map.txt"), "w")
    n = 0
    for b128, ms in groups.items():
        fn = os.path.join(a.outdir, "nr-%02d.bin" % n)
        open(fn, "wb").write(nb.build_nr_batch(ms, b128))
        cbm = ("nr." + b128)[:16]
        mapf.write(f"{fn}\t{cbm}\n")
        print(f"  [{b128}] {len(ms)} msg(s) -> {fn}  (cbm: {cbm!r})")
        n += 1
    mapf.close()
    print(f"inbound: {sum(len(v) for v in groups.values())} msg(s) in {n} base batch(es); "
          f"dropped {dropped} ROF3-origin, {unmapped} unmapped")

def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    o = sub.add_parser("outbound")
    o.add_argument("--state", required=True)
    o.add_argument("--out", required=True)
    o.add_argument("--nt", action="append", help="hostfile:BaseName (repeatable)")
    o.add_argument("--nsubs-read")
    o.add_argument("--commit", action="store_true")
    i = sub.add_parser("inbound")
    i.add_argument("--infile", required=True)
    i.add_argument("--bases", required=True, help="pipe-separated 128 base names")
    i.add_argument("--outdir", required=True)
    a = ap.parse_args()
    (cmd_outbound if a.cmd == "outbound" else cmd_inbound)(a)

if __name__ == "__main__":
    main()

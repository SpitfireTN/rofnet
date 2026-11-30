#!/usr/bin/env python3
"""
wall_bridge.py  --  Prototype orchestrator for the C-Net oneliner-wall bridge.

Pipeline (per run):
    1. EXTRACT  each board's wall file (read-only) via cmdhd_seq.*
    2. PARSE    to CanonicalOneliner lists (oneliner_bridge.parse_*)
    3. DEDUPE   by (handle, message) key -- an entry already present on the
                target board, or already relayed per the state file, is skipped.
                This is also the loop-breaker: once a quip lives on both walls,
                neither side sees it as "new", so it never ping-pongs.
    4. TRANSLATE the genuinely-new entries into the target board's byte format
    5. EMIT     the record bytes to post on each board + a rebuilt "merged wall"
                preview, and update the state file.

SAFETY: this prototype NEVER writes to a live image. Extraction is read-only.
Injection is deliberately a reviewed stub (see inject_*), because writing into
a live CMD-HD image under a running C-Net risks block/BAM corruption -- the
production inject path should be the board's own net-receive, or a brief
stopped-board window. Run with --verify-on-backup to prove the emitted bytes
re-parse correctly from a rebuilt wall.
"""
from __future__ import annotations
import argparse, json, os, sys, datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import oneliner_bridge as ob
from oneliner_bridge import CanonicalOneliner

# cmdhd_seq is produced/verified separately; import lazily so --self-test of the
# translator half works even before the reader is deployed.
try:
    import cmdhd_seq
except Exception:
    cmdhd_seq = None

STATE_PATH_DEFAULT = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                  "bridge-state.json")

# Board descriptors
DS2  = "ds2_cnet64"
C128 = "cnet128_v72"

# board III (the C-Net 128 board) stamps THIS identity as the origin on every
# oneliner it feeds into the DS2 network -- exactly parallel to board II's own
# stamp bn$ = "board II" (SYS.NETCONFIGURE field 1). The DS2 net carries
# the oneliner origin as a free-text field that survives every hop intact (only
# the date is re-stamped by relaying nodes), so this string identifies board III
# to the whole network. Full-name convention -- do NOT use a 3-char code (those
# are sub-board codes in this net, not node/origin IDs).
# NB: "board III" collides with "board II" at left$(name,14) --
# fine for the origin field (full string used), but if board III is ever
# registered as a ROUTED node on the same hub, give it a node name distinct in
# the first 14 chars (e.g. "RoF III"); the origin stamp below can stay verbose.
try:
    from rofnet_config import ROF3_ORIGIN as ROF3_NET_NAME, ROF3_LOCATION
except ImportError:
    ROF3_NET_NAME = "My BBS III"
    ROF3_LOCATION = "Your City, ST"

# ---- wall origin display tags -----------------------------------------------
# Each sys.wall post shows the BBS it came from (like the DS2 net wall). The
# canonical origin may be a verbose net name ("Reign of Fire II") or a node code;
# ORIGIN_WALL_TAGS maps those to the short label shown after the handle, e.g.
# "--RUG RAT @RoF II". A local 128 post (origin "") is treated as THIS board.
# Unmapped origins are shown truncated to WALL_TAG_MAX so the handle line can't
# blow the 40-col width budget.
try:
    from rofnet_config import ORIGIN_WALL_TAGS
except ImportError:
    ORIGIN_WALL_TAGS = {}
WALL_TAG_MAX = 16   # cap so a long name can't blow the 40-col handle line

def wall_origin_tag(origin: str) -> str:
    """Short display tag for the originating BBS, shown after the handle as
    '--HANDLE @<tag>'. '' (a local post) -> THIS board. Mapped names win; anything
    else is shown as-is minus a leading '@' node-code marker (so '@RAD' -> 'RAD',
    not '@@RAD') and capped to WALL_TAG_MAX."""
    o = origin or ROF3_NET_NAME
    if o in ORIGIN_WALL_TAGS:
        return ORIGIN_WALL_TAGS[o]
    return o.lstrip("@")[:WALL_TAG_MAX]


def load_state(path: str) -> dict:
    if os.path.exists(path):
        with open(path) as f:
            return json.load(f)
    return {"relayed": {DS2: [], C128: []}, "seen_ds2": [], "runs": []}

def save_state(path: str, state: dict) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, indent=2)
    os.replace(tmp, path)


def keyset(entries: list[CanonicalOneliner]) -> set:
    return {e.key() for e in entries}


def ensure_sentinel(wall: bytes) -> bytes:
    """A real wall always ends with the 0x5E 0x0D record terminator. Guarantee it
    before appending, so a base missing its final sentinel can't swallow the first
    appended record."""
    if not wall:
        return wall
    return wall if wall.endswith(ob.REC_END) else wall + ob.REC_END


def compute_crosspost(src_entries, dst_entries, already_relayed_keys):
    """Entries present on src but not on dst and not previously relayed to dst."""
    dst_keys = keyset(dst_entries) | set(map(tuple, already_relayed_keys))
    fresh = []
    for e in src_entries:
        if e.key() not in dst_keys:
            fresh.append(e)
    return fresh


def newest_union(lists, cap):
    """Dedup by (handle,message) across lists (later lists win shared keys),
    sort by date ascending (newest last, as sys.wall stores), keep newest `cap`."""
    seen = {}
    for lst in lists:
        for e in lst:
            seen[e.key()] = e
    # Deterministic order independent of input order, so an unchanged content
    # SET rebuilds byte-identically (stable fixpoint -> hourly no-op, no needless
    # board restart). Date is the only reliable time key; handle+message break
    # same-date ties consistently.
    uniq = sorted(seen.values(), key=lambda e: (e.date or "", e.handle.lower(), e.message.lower()))
    return uniq[-cap:] if cap else uniq


def to_ds2_bytes(entry: CanonicalOneliner, *, route_flag="9", when=None) -> bytes:
    # A 128-originated post enters the DS2 net AS board III: stamp the
    # origin (3rd field) + board-city locator (4th field) so the whole network
    # knows it came from board III, parallel to board II's bn$/ci$. The poster's
    # handle and message are preserved; the 128's internal node code is dropped.
    # 128 entries carry no date; stamp the bridge date on import to DS2.
    d = {**entry.__dict__, "origin": ROF3_NET_NAME, "location": ROF3_LOCATION}
    if not entry.date and when:
        d["date"] = when
    return ob.build_ds2(CanonicalOneliner(**d), route_flag=route_flag)


def run(args):
    state = load_state(args.state)
    today = datetime.date.today().isoformat() if not args.date else args.date

    # ---- EXTRACT ----
    # DS2 wall (NET.ONELINERS): CMD-HD SEQ via cmdhd_seq, or a pre-extracted file.
    if args.ds2_bytes:
        ds2_raw = open(args.ds2_bytes, "rb").read()
    else:
        if cmdhd_seq is None:
            sys.exit("cmdhd_seq not available; pass --ds2-bytes <file> or deploy the reader")
        ds2_raw = cmdhd_seq.read_enet_oneliners(args.ds2_image)
    # 128 wall = sys.wall (P1). Extract it with c1541 (`-read "sys.wall,s" f`) and
    # pass via --c128-bytes; the bridge stays pure (no subprocess), the c1541
    # read/write is done by the orchestration around it.
    if not args.c128_bytes:
        sys.exit('pass --c128-bytes <sys.wall file>  (c1541 -attach <img> 8 -read "sys.wall,s" <file>)')
    wall_raw = open(args.c128_bytes, "rb").read()

    ds2 = ob.parse_ds2(ds2_raw)
    wall = ob.parse_syswall(wall_raw)
    print(f"[extract] DS2 oneliners: {len(ds2)}   128 sys.wall entries: {len(wall)}")

    # ---- 128 -> DS2: push 128-LOCAL posts up to the DS2 net (stamped board III) ----
    # ECHO GUARD: exclude anything EVER seen on the DS2 side (cumulative), not just
    # the current DS2 wall -- entries that rotate/weed off the DS2 wall must never
    # be "rediscovered" as 128-local and pushed back to the network.
    seen_ds2 = set(map(tuple, state.get("seen_ds2", [])))
    cur_ds2 = {e.key() for e in ds2}
    block = state["relayed"][DS2] + [list(k) for k in (seen_ds2 | cur_ds2)]
    to_ds2 = compute_crosspost(wall, ds2, block)
    ds2_records = [to_ds2_bytes(e, when=today) for e in to_ds2]

    # ---- DS2 -> 128: rebuild sys.wall as the newest CAP of the networked set ----
    # (DS2 net oneliners + any fresh board III local posts). DS2 wins shared keys.
    union = newest_union([wall, ds2], cap=ob.SYSWALL_CAP)
    # Stamp each post's display origin into its handle so the wall shows the
    # source BBS ("--HANDLE @RoF II"). Deterministic (map/truncate only), so an
    # unchanged content set still rebuilds byte-identically -> hourly stays a no-op.
    import dataclasses
    union = [dataclasses.replace(e, origin=wall_origin_tag(e.origin)) for e in union]
    new_wall = ob.build_syswall(union, cap=ob.SYSWALL_CAP)

    print(f"[plan] push -> DS2 net: {len(to_ds2)}    128 sys.wall rebuilt to newest {len(union)} "
          f"(cap {ob.SYSWALL_CAP})")

    # ---- EMIT ----
    outdir = args.out
    os.makedirs(outdir, exist_ok=True)
    open(os.path.join(outdir, "sys.wall.new"), "wb").write(new_wall)          # c1541-write this to the 128
    open(os.path.join(outdir, "post-to-ds2.bin"), "wb").write(b"".join(ds2_records))

    print(f"\n--- 128 sys.wall (newest {len(union)}, newest last) ---")
    for e in union:
        print(f"  {e.date or '----------'}  {e.handle}: {e.message[:56]}")
    print(f"--- push to DS2 net (stamped origin: {ROF3_NET_NAME}) ---")
    for e in to_ds2:
        print(f"  [{ROF3_NET_NAME}] {e.handle}: {e.message[:56]}")

    # ---- VERIFY (re-parse the rebuilt wall + the DS2-bound records) ----
    if args.verify_on_backup:
        rw = ob.parse_syswall(new_wall)
        ok = True
        rw_keys = keyset(rw)
        for e in union:
            if e.key() not in rw_keys:
                ok = False; print(f"  VERIFY FAIL sys.wall missing: {e.handle}: {e.message[:40]}")
        if len(rw) != len(union):
            ok = False; print(f"  VERIFY FAIL sys.wall count {len(rw)} != {len(union)}")
        for rec in ds2_records:
            p = ob.parse_ds2(rec)
            if not p or p[0].origin != ROF3_NET_NAME:
                ok = False; print(f"  VERIFY FAIL DS2 record origin not {ROF3_NET_NAME}")
        print(f"\n[verify-on-backup] rebuilt sys.wall + DS2 records re-parse cleanly: {'PASS' if ok else 'FAIL'}")
        if not ok:
            sys.exit(1)

    # ---- INJECT (stubbed) ----
    if args.inject:
        print("\n[inject] NOT performed by the prototype. For the 128 wall: c1541-write")
        print("         sys.wall.new to the image (board quiesced). For the DS2 net:")
        print("         route post-to-ds2.bin into board II's N.FILES / net-receive path.")

    # ---- STATE (idempotency / loop-prevention for the push-up) ----
    if args.commit_state:
        state["seen_ds2"] = [list(k) for k in (seen_ds2 | cur_ds2)]
        state["relayed"][DS2] += [list(e.key()) for e in to_ds2]
        state["runs"].append({"date": today, "to_ds2": len(to_ds2), "wall": len(union)})
        save_state(args.state, state)
        print(f"\n[state] recorded; total pushed -> DS2 net: {len(state['relayed'][DS2])}")
    print(f"\n[done] sys.wall.new + post-to-ds2.bin written under {outdir}/")


def main():
    ap = argparse.ArgumentParser(description="C-Net oneliner-wall bridge (prototype)")
    ap.add_argument("--ds2-image", required=False, help="DS2 CMD-HD image path")
    ap.add_argument("--c128-image", required=False, help="C-Net 128 CMD-HD image path")
    ap.add_argument("--ds2-bytes", help="use a pre-extracted NET.ONELINERS file instead of reading the image")
    ap.add_argument("--c128-bytes", help='pre-extracted 128 sys.wall file (c1541 -read "sys.wall,s")')
    ap.add_argument("--out", default="/tmp/wall-bridge-out")
    ap.add_argument("--state", default=STATE_PATH_DEFAULT)
    ap.add_argument("--date", help="override bridge date (YYYY-MM-DD)")
    ap.add_argument("--verify-on-backup", action="store_true")
    ap.add_argument("--commit-state", action="store_true", help="record relayed keys (idempotency)")
    ap.add_argument("--inject", action="store_true", help="(stub) show the live-inject refusal")
    run(ap.parse_args())


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""
netsub_bridge.py -- ROFNET message-base (netsub) translator.

128 -> DS2:  parse the C-Net 128's outbound artifacts
               nt.<base>   (pre-compile per-base spool; base from FILENAME)
               Nsubs.READ  (post-compile batch; base from header line 2)
             -> DS2 -NetSubs- records (origin "board III"), to be
             appended to board II's n.temp on the .d81 (net.sort files + forwards).

DS2 -> 128:  parse -NetSubs- records (from board II's n.<node> file on the .d81)
             -> per-base nr.<basename> spool records for the 128 (its own
             net-assemble/net-subs files them natively; batch ends "^^^").

All PETSCII shifted-mode, CR(0x0D) line ends. Formats verified against live
captures + de-tokenized BASIC (prg.subs 62675-62685, prg.net-subs 61060-62115,
net-unpack 61100, net.sort 890-1060, dsp.subs 1015-1030) on 2026-11-29.
"""
from __future__ import annotations
from dataclasses import dataclass
import sys, os, re
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from oneliner_bridge import petscii_to_text, text_to_petscii

CR = b"\x0d"

# Host/board-specific values live in rofnet_config.py (copy rofnet_config.example.py);
# fall back to generic placeholders so the self-tests run on a fresh clone.
try:
    from rofnet_config import ROF3_ORIGIN, ROF3_LOCATION, DS2_CODES
except ImportError:
    ROF3_ORIGIN   = "My BBS III"
    ROF3_LOCATION = "Your City, ST"
    # 3-char base codes, EXACT case, matching left$(basename,3) on both boards
    # (case matters: net.sort does a byte-exact compare -- e.g. "BBS", not "Bbs").
    DS2_CODES = ["For","BBS","Emu","Doo","Pro","Gam","New","Mus","Mov","Spo","Sci","DS2"]

# Networked posts carry their origin BBS name on the reader's "Orgin:" line, but
# it is truncated to 15 chars -- so two boards whose names share the first 15
# chars (e.g. "<Board> II" and "<Board> III") both show the SAME truncated origin
# and become indistinguishable. ORIGIN_SHORT maps long origin names (lower-cased
# key) to short, distinct display tags; it lives in rofnet_config (git-ignored).
try:
    from rofnet_config import ORIGIN_SHORT
except ImportError:
    ORIGIN_SHORT = {}      # e.g. {"my bbs ii": "BBS II", "my bbs iii": "BBS III"}
def _short_origin(o: str) -> str:
    v = (o or "").strip()
    return ORIGIN_SHORT.get(v.lower(), v)

def ds2_subname(base128: str) -> str | None:
    """Map a 128 base name to the DS2 subname (the 3-char code, exact case).
    None = no DS2 counterpart (e.g. 'UD Files on RoFIII') -> do not relay."""
    key = base128.strip()[:3].lower()
    for c in DS2_CODES:
        if c.lower() == key:
            return c
    return None


@dataclass
class NetMsg:
    base: str          # 128 base name (or DS2 subname on inbound)
    title: str
    author: str        # bare handle, no "@ node" suffix
    date: str          # YYYY-MM-DD ("" if unknown)
    body: list         # list[str] body lines (no "!" prefix, no color codes)
    stamp: str = ""    # original 15- or 11-digit stamp (dedupe key material)
    origin: str = ""   # originating board (inbound)
    response: bool = False   # DS2 side: bare title = response to same-titled post

    def key(self):
        return (self.author.strip().lower(), self.stamp or "",
                re.sub(r"\s+"," ",self.title.strip().lower()))


def _clean_author(a: str) -> str:
    """'USER @ NODE' -> 'USER';  'SYSOP (# 1)' -> 'SYSOP'."""
    a = a.split(" @ ")[0]
    a = re.sub(r"\s*\(.*?\)?\s*$", "", a) if "(" in a else a
    return a.strip()

def _foreign_origin(raw_author: str, nw1: str) -> bool:
    """True if this post was authored on ANOTHER node (handle '@ FOO') rather than
    this board (handle '@ <local>'). Such a post was filed here FROM the network,
    so relaying it back up would echo it to its origin. The local node id comes
    from the record's nw1 field (e.g. 'ROF3/1' -> 'ROF3')."""
    if "@" not in raw_author:
        return False
    node  = raw_author.rsplit("@", 1)[1].strip().upper()
    local = nw1.split("/", 1)[0].strip().upper() if nw1 else ""
    return bool(node) and bool(local) and node != local

def _stamp15_date(s: str) -> str:
    if len(s) >= 7 and s[1:7].isdigit():
        return f"20{s[1:3]}-{s[3:5]}-{s[5:7]}"
    return ""

def _body_line(raw: bytes) -> str:
    """Strip the '!' marker + decode, dropping colour/MCI bytes."""
    if raw.startswith(b"\x21"):
        raw = raw[1:]
    return petscii_to_text(raw)


# ---------------------------------------------------------------------------
# 128 outbound parsing
# ---------------------------------------------------------------------------
def parse_nt(data: bytes, base: str) -> list:
    """Parse an nt.<base> spool (base comes from the filename).
    Record: nw1 / author@tag / nw9 / to / stamp15 / subject / ! / ! / !body...
    Multiple records append; a non-'!' line after body = next record's nw1."""
    lines = data.split(CR)
    msgs, i = [], 0
    while i < len(lines):
        if not lines[i].strip(b"\x20\x00"):
            i += 1; continue
        if i + 7 >= len(lines):
            break
        hdr = lines[i:i+8]
        raw_author = petscii_to_text(hdr[1])
        author = _clean_author(raw_author)
        stamp  = petscii_to_text(hdr[4]).strip()
        title  = petscii_to_text(hdr[5]).strip()
        i += 8
        body = []
        while i < len(lines) and lines[i][:1] == b"\x21":
            body.append(_body_line(lines[i])); i += 1
        while body and not body[-1].strip():
            body.pop()
        if _foreign_origin(raw_author, petscii_to_text(hdr[0])):
            continue   # filed here from the network -> don't echo back up
        msgs.append(NetMsg(base=base, title=title, author=author,
                           date=_stamp15_date(stamp), body=body, stamp=stamp))
    return msgs

def parse_nsubs_read(data: bytes) -> list:
    """Parse the compiled Nsubs.READ batch.
    Record: nw1 / netsubname(=base after nc-fix; 'ROFNET' legacy) / author /
            title / to / stamp15 / subject / sk / !body...  (+'!'+tagline)."""
    lines = data.split(CR)
    msgs, i = [], 0
    while i < len(lines):
        if not lines[i].strip(b"\x20\x00"):
            i += 1; continue
        if i + 7 >= len(lines):
            break
        hdr = lines[i:i+8]
        base   = petscii_to_text(hdr[1]).strip()
        raw_author = petscii_to_text(hdr[2])
        author = _clean_author(raw_author)
        title  = petscii_to_text(hdr[3]).strip()
        stamp  = petscii_to_text(hdr[5]).strip()
        i += 8
        body = []
        while i < len(lines) and lines[i][:1] == b"\x21":
            body.append(_body_line(lines[i])); i += 1
        while body and not body[-1].strip():
            body.pop()
        if _foreign_origin(raw_author, petscii_to_text(hdr[0])):
            continue   # filed here from the network -> don't echo back up
        if base.upper() == "ROFNET":          # pre-nc-fix legacy batch
            base = "For Open Topics"
        msgs.append(NetMsg(base=base, title=title, author=author,
                           date=_stamp15_date(stamp), body=body, stamp=stamp))
    return msgs


# ---------------------------------------------------------------------------
# DS2 -NetSubs- build (128 -> DS2)
# ---------------------------------------------------------------------------
def _date11(msg: NetMsg, route: str = "9") -> str:
    if msg.stamp and len(msg.stamp) == 15 and msg.stamp.isdigit():
        # node + YYMMDD + HHMM-ish from the 128 stamp
        return (route + msg.stamp[1:7] + msg.stamp[7:11])[:11]
    if msg.date and re.match(r"\d{4}-\d{2}-\d{2}", msg.date):
        return route + msg.date[2:4] + msg.date[5:7] + msg.date[8:10] + "0000"
    return route + "0000000000"

def sanitize_title(t: str) -> str:
    """DS2 uses left$(title,14) as a CBM filename -> strip unsafe chars."""
    t = re.sub(r'[:=*?,@"]', "", t).strip()
    return t[:30] if t else "Untitled"

def build_netsubs(msg: NetMsg) -> bytes | None:
    """One DS2 -NetSubs- record (CR lines, no trailing ^-sentinel beyond its own).
    Returns None if the base has no DS2 counterpart."""
    sub = ds2_subname(msg.base)
    if sub is None:
        return None
    title = sanitize_title(msg.title)
    tline = ("" if msg.response else "p.") + title
    parts = [
        text_to_petscii("-NetSubs-"),
        _date11(msg).encode("ascii"),
        text_to_petscii(tline),
        text_to_petscii(f"{msg.author} (RF3# 1)"),
        text_to_petscii(sub),
        text_to_petscii(ROF3_ORIGIN),
        text_to_petscii(ROF3_LOCATION),
    ]
    parts += [text_to_petscii(b) for b in msg.body]
    parts.append(b"\x5e")                      # ^
    return CR.join(parts) + CR


# ---------------------------------------------------------------------------
# DS2 -NetSubs- parse (DS2 -> 128)
# ---------------------------------------------------------------------------
def parse_netsubs(data: bytes) -> list:
    """Parse -NetSubs- records from a DS2 batch (n.<node> / n.files content).
    Record: -NetSubs- / date11 / [p.]title / author (sfx) / subname / origin /
            location / body... / ^ .  Non -NetSubs- records are skipped."""
    out = []
    recs, cur = [], []
    for ln in data.split(CR):
        if ln == b"\x5e":
            recs.append(cur); cur = []
        else:
            cur.append(ln)
    if any(l.strip(b"\x20\x00") for l in cur):
        recs.append(cur)
    for rec in recs:
        while rec and not rec[0].strip(b"\x20\x00"):
            rec.pop(0)
        if not rec:
            continue
        tag = petscii_to_text(rec[0]).strip().lower()
        if tag != "-netsubs-":
            continue
        if len(rec) < 7:
            continue
        date  = petscii_to_text(rec[1]).strip()
        traw  = petscii_to_text(rec[2]).strip()
        resp  = not traw.startswith("p.")
        title = traw[2:] if traw.startswith("p.") else traw
        author= _clean_author(petscii_to_text(rec[3]))
        sub   = petscii_to_text(rec[4]).strip()
        origin= petscii_to_text(rec[5]).strip()
        body  = [petscii_to_text(l) for l in rec[7:]]
        while body and not body[-1].strip():
            body.pop()
        iso = ""
        if len(date) >= 7 and date[1:7].isdigit():
            iso = f"20{date[1:3]}-{date[3:5]}-{date[5:7]}"
        out.append(NetMsg(base=sub, title=title, author=author, date=iso,
                          body=body, stamp=date, origin=origin, response=resp))
    return out


# ---------------------------------------------------------------------------
# 128 nr. spool build (DS2 -> 128)
# ---------------------------------------------------------------------------
def map_to_128_base(ds2_sub: str, bases128: list) -> str | None:
    key = ds2_sub.strip()[:3].lower()
    for b in bases128:
        if b.strip()[:3].lower() == key:
            return b
    return None

def _dow128(ymd: str) -> str:
    """C-Net/128 day-of-week digit for a YYMMDD string (Sun=1..Sat=7). The
    15-digit stamp's LEADING digit MUST be this. An invalid leader (e.g. a
    hardcoded '9') or an out-of-range HHMM wedges the 128 ML message-filer -- the
    board hard-crashes to BASIC and reboots. '1' if the date is unparseable."""
    try:
        import datetime
        d = datetime.date(2000 + int(ymd[0:2]), int(ymd[2:4]), int(ymd[4:6]))
        return str((d.weekday() + 1) % 7 + 1)
    except Exception:
        return "1"

def _stamp15(msg: NetMsg) -> str:
    # DOW(1-7) + YYMMDD + HHMM + "0020"; DOW and an in-range HHMM are mandatory.
    if msg.stamp and len(msg.stamp) == 11 and msg.stamp.isdigit():
        ymd = msg.stamp[1:7]
        hh, mm = msg.stamp[7:9], msg.stamp[9:11]
        if not (int(hh) < 24 and int(mm) < 60):
            hh, mm = "00", "00"
        return (_dow128(ymd) + ymd + hh + mm + "0020")[:15].ljust(15, "0")
    if msg.date and re.match(r"\d{4}-\d{2}-\d{2}", msg.date):
        ymd = msg.date[2:4] + msg.date[5:7] + msg.date[8:10]
        return (_dow128(ymd) + ymd + "00000020")[:15]
    return "100000000000020"

def build_nr(msg: NetMsg, base128: str) -> bytes:
    """One nr.<base> spool message (8 header lines + !body). Caller appends
    messages then terminates the batch file with a '^^^' line."""
    origin_tag = _short_origin(msg.origin or "DS2NET")[:15]   # short tag, <=15 chars
    parts = [
        text_to_petscii(origin_tag),             # tt$ origin-node id line
        text_to_petscii(base128),                # zn$ -- must equal net.Subs field2
        text_to_petscii(f"{msg.author} @ {origin_tag}"),  # full origin after @
        text_to_petscii(sanitize_title(msg.title)),
        text_to_petscii("All Users"),
        _stamp15(msg).encode("ascii"),
        text_to_petscii(sanitize_title(msg.title)),
        b"\x21",                                  # sk$
    ]
    body = [b"\x21" + text_to_petscii(l) for l in msg.body] or [b"\x21"]
    return CR.join(parts + body) + CR

BATCH_END = b"\x5e\x5e\x5e\x0d"   # "^^^" CR

def build_nr_batch(msgs_for_base: list, base128: str) -> bytes:
    return b"".join(build_nr(m, base128) for m in msgs_for_base) + BATCH_END


# ===========================================================================
# self-test with the REAL captured Welcome post bytes (nt.For Open Topi)
# ===========================================================================

def _make_nt_record(author, stamp, title, body, node="LOCL"):
    """Build a synthetic nt.<base> spool record (128 outbound format) for tests.
    `node` is this board's local id; the author handle is stamped '@ <node>' so
    the echo guard treats it as a local post (a different node => foreign)."""
    lines = [text_to_petscii(f"{node}/1"),
             text_to_petscii(f"{author} @ {node}"),
             text_to_petscii(title), text_to_petscii("All Users"),
             stamp.encode("ascii"), text_to_petscii(title), b"\x21", b"\x21"]
    lines += [b"\x21" + text_to_petscii(b) for b in body]
    return CR.join(lines) + CR

def _run_tests():
    ok = [True]
    def check(name, cond, got=None, want=None):
        if cond: print(f"  PASS  {name}")
        else:
            ok[0] = False
            print(f"  FAIL  {name}\n        got : {got!r}\n        want: {want!r}")

    print("[1] parse a 128 nt. outbound record (synthetic)")
    nt = _make_nt_record("TESTER", "126112987100020", "Hello Net",
                         ["First body line.", "Second body line."])
    m = parse_nt(nt, "For Open Topics")[0]
    check("author", m.author == "TESTER", m.author, "TESTER")
    check("title",  m.title == "Hello Net", m.title, "Hello Net")
    check("date",   m.date == "2026-11-29", m.date, "2026-11-29")
    check("stamp",  m.stamp == "126112987100020")
    check("body[0]", m.body[0] == "First body line.", m.body[0])

    print("[2] 128 -> DS2 -NetSubs- build + reparse")
    rec = build_netsubs(m)
    check("built", rec is not None)
    p = parse_netsubs(rec)[0]
    check("sub = For", p.base == "For", p.base, "For")
    check("origin = config", p.origin == ROF3_ORIGIN, p.origin, ROF3_ORIGIN)
    check("new post (p.)", p.response is False)
    check("title rt", p.title == "Hello Net", p.title)
    check("author rt", p.author == "TESTER", p.author)
    check("body survives", p.body[0] == "First body line.", p.body[0])

    print("[3] base-name -> code mapping (case-exact, UD excluded)")
    check("BBS Discussion -> BBS", ds2_subname("BBS Discussion") == "BBS")
    check("DS2 Support -> DS2",    ds2_subname("DS2 Support") == "DS2")
    check("Emulation (VICE) -> Emu", ds2_subname("Emulation (VICE)") == "Emu")
    check("UD Files -> None (local-only)", ds2_subname("UD Files") is None)

    print("[4] DS2 -> 128 nr. batch build + structure")
    dm = NetMsg(base="For", title="Reply from net", author="NODEUSER",
                date="2026-11-29", body=["Hi there!", "Second line."],
                stamp="92611290000", origin="Upstream Hub")
    batch = build_nr_batch([dm], "For Open Topics")
    check("ends ^^^", batch.endswith(BATCH_END))
    lines = batch.split(CR)
    check("zn$ = base name", petscii_to_text(lines[1]) == "For Open Topics",
          petscii_to_text(lines[1]))
    check("stamp15 shape", len(lines[5]) == 15 and lines[5].isdigit(), lines[5])
    check("body ! prefixed", lines[8][:1] == b"\x21")

    print("[5] response (bare title) vs new post (p.)")
    r = NetMsg(base="For", title="Hello Net", author="TESTER", date="2026-11-29",
               body=["me too"], stamp="92611290001", origin=ROF3_ORIGIN, response=True)
    pr = parse_netsubs(build_netsubs(r))[0]
    check("response flag survives", pr.response is True)

    print("[6] echo guard: a post filed FROM the network is not relayed back up")
    local   = _make_nt_record("TESTER", "126112987100020", "Local Post", ["mine"], node="LOCL")
    foreign = _make_nt_record("FARUSER", "126112987100020", "From Afar", ["theirs"], node="LOCL")
    # overwrite the foreign record's author node so handle='@ ELSE' != nw1 'LOCL'
    foreign = foreign.replace(text_to_petscii("FARUSER @ LOCL"),
                              text_to_petscii("FARUSER @ ELSE"))
    check("local kept",   len(parse_nt(local,   "For Open Topics")) == 1)
    check("foreign dropped", len(parse_nt(foreign, "For Open Topics")) == 0)

    print("[7] full origin survives in nr. header (no 4-char truncation)")
    dm2 = NetMsg(base="For", title="Hi", author="HOY BROTHERS", date="2026-11-29",
                 body=["x"], stamp="92611290000", origin="8-Bit Playground")
    hdr2 = build_nr(dm2, "For Open Topics").split(CR)
    check("author@full-origin", petscii_to_text(hdr2[2]) == "HOY BROTHERS @ 8-Bit Playgroun",
          petscii_to_text(hdr2[2]), "HOY BROTHERS @ 8-Bit Playgroun")
    check("no Origin: footer", not any(b"Origin:" in l for l in hdr2))
    check("stamp15 leader is DOW 1-7", hdr2[5][:1] in b"1234567", hdr2[5][:1])

    print("[8] ORIGIN_SHORT resolves the 15-char origin collision")
    a, b = "Example Board II", "Example Board III"           # 16 / 17 chars
    check("raw names collide at 15", a[:15] == b[:15])        # both "Example Board I"
    save = dict(ORIGIN_SHORT)
    ORIGIN_SHORT.clear(); ORIGIN_SHORT.update({a.lower(): "EB II", b.lower(): "EB III"})
    check("mapped distinct", _short_origin(a) != _short_origin(b))
    check("maps a", _short_origin(a) == "EB II", _short_origin(a))
    hb = build_nr(NetMsg(base="For", title="T", author="U", body=["x"], date="2026-11-29",
                         stamp="92611290000", origin=a), "For Open Topics").split(CR)
    check("nr header uses short tag", petscii_to_text(hb[2]) == "U @ EB II", petscii_to_text(hb[2]))
    check("unmapped passes through", _short_origin("13th Floor") == "13th Floor")
    ORIGIN_SHORT.clear(); ORIGIN_SHORT.update(save)

    print("\n" + ("ALL PASS" if ok[0] else "SOME FAILURES"))
    sys.exit(0 if ok[0] else 1)

if __name__ == "__main__":
    _run_tests()

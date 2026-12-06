#!/usr/bin/env python3
"""
oneliner_bridge.py  --  Prototype translator for the C-Net oneliner "wall"
between the a C-Net 64 DS2 net (ENET.ONELINERS) and the
C-Net 128 v7.2 net (NM.WALL).

Both files are PETSCII, stored in C64/C128 "shifted" (lower/UPPER) mode:
    0x41-0x5A -> a-z          0xC1-0xDA -> A-Z          0xA0 -> space
Records are CR(0x0D)-delimited lines, terminated by the 2-byte sentinel
0x5E 0x0D ("^" + CR).  Both formats were reverse-engineered by carving the
live CMD-HD images (read-only) on 2026-11-29; the real first records of each
are embedded below as test fixtures.

This module ONLY translates bytes<->records.  It does not touch any disk
image or board -- that is the job of the bridge orchestrator (Task 3), which
feeds carved bytes in and gets bytes to inject back out.

Design: every entry is normalised to a CanonicalOneliner, so adding a third
board (e.g. the Amiga C-Net) later is just one more parse_/build_ pair.
"""

from __future__ import annotations
from dataclasses import dataclass, field
import re

CR = 0x0D
REC_END = bytes([0x5E, 0x0D])          # "^" + CR  -- record terminator on BOTH boards

# ---------------------------------------------------------------------------
# PETSCII <-> text codec (shifted / lower-UPPER mode, shared by both boards)
# ---------------------------------------------------------------------------
# We only round-trip the "readable" subset (letters, digits, common punct,
# space).  Colour / reverse / graphics / MCI control bytes are classified so
# the parsers can strip or act on them; they are NOT part of the readable text.

_MCI_SEP = 0x85          # C-Net MCI separator seen between city and state on DS2

def _is_ctrl(b: int) -> bool:
    """True for bytes that are display control codes, not readable text."""
    if b in (0x20,) or 0x30 <= b <= 0x3F or b == 0x40:
        return False                              # space, digits, punct, '@'
    if 0x21 <= b <= 0x2F:
        return False                              # ! " # $ % & ' ( ) * + , - . /
    if 0x41 <= b <= 0x5A or 0xC1 <= b <= 0xDA:
        return False                              # letters (both cases)
    if b in (0x5B, 0x5C, 0x5D, 0x5F):
        return False                              # [ \ ] _  (0x5C = C-Net MCI escape)
    if b == 0xA0:
        return False                              # shifted space
    return True                                   # everything else = control

def petscii_to_text(data: bytes, mci_sep_to: str = ",") -> str:
    """Decode a PETSCII byte line (no CRs) to readable str, dropping control."""
    out = []
    for b in data:
        if b == _MCI_SEP:
            out.append(mci_sep_to)
        elif b == 0x20 or b == 0xA0:
            out.append(" ")
        elif 0x41 <= b <= 0x5A:
            out.append(chr(b + 0x20))             # a-z  (0x41 is ASCII 'A' but
                                                  #       means lowercase here)
        elif 0xC1 <= b <= 0xDA:
            out.append(chr(b - 0x80))             # A-Z  (0xC1 -> 'A')
        elif 0x30 <= b <= 0x3F or 0x21 <= b <= 0x2F or b == 0x40 or b in (0x5B, 0x5C, 0x5D, 0x5F):
            out.append(chr(b))                    # digits / punct / @ / brackets / \ (MCI)
        # else: control / colour / graphics byte -> drop
    return "".join(out).rstrip()

def text_to_petscii(s: str) -> bytes:
    """Encode readable str back to shifted-mode PETSCII bytes (no CRs)."""
    out = bytearray()
    for ch in s:
        o = ord(ch)
        if 0x61 <= o <= 0x7A:                     # a-z -> 0x41-0x5A
            out.append(o - 0x20)
        elif 0x41 <= o <= 0x5A:                   # A-Z -> 0xC1-0xDA
            out.append(o + 0x80)
        elif ch == " ":
            out.append(0x20)
        elif 0x30 <= o <= 0x3F or 0x21 <= o <= 0x2F or ch == "@" or ch in "[\\]_":
            out.append(o)
        else:
            out.append(0x3F)                      # '?' for anything unmappable
    return bytes(out)


# ---------------------------------------------------------------------------
# Canonical intermediate record
# ---------------------------------------------------------------------------
@dataclass
class CanonicalOneliner:
    handle: str                 # author handle, e.g. "RUG RAT"
    origin: str                 # originating board/node tag, e.g. "@RAD" or "CIB"
    message: str                # the one-liner text
    location: str = ""          # "City, ST" if known
    date: str = ""              # "YYYY-MM-DD" if known ("" if board carries none)
    # opaque per-board serial/route token, preserved when we know it:
    serial: str = ""

    def key(self) -> tuple:
        """Dedupe key: who said what. Deliberately ignores date/serial/location
        so the same quip relayed through two boards isn't duplicated."""
        norm = re.sub(r"\s+", " ", self.message.strip().lower())
        return (self.handle.strip().lower(), norm)


# ---------------------------------------------------------------------------
# Generic record splitter (shared: both files are records ending in 0x5E 0x0D)
# ---------------------------------------------------------------------------
def split_records(data: bytes) -> list[bytes]:
    """Split a wall file into record byte-blobs (sentinel stripped)."""
    recs, start = [], 0
    i = 0
    while i < len(data) - 1:
        if data[i] == 0x5E and data[i + 1] == 0x0D:
            recs.append(data[start:i])            # content before the "^"
            i += 2
            start = i
        else:
            i += 1
    tail = data[start:]
    if tail.strip(bytes([CR, 0x20, 0xA0])):
        recs.append(tail)                         # trailing record without sentinel
    return [r for r in recs if r.strip(bytes([CR, 0x20, 0xA0]))]

def _lines(rec: bytes) -> list[bytes]:
    """Split a record blob into CR-delimited line blobs (drop empties-only)."""
    return rec.split(bytes([CR]))


# ---------------------------------------------------------------------------
# C-Net 64 DS2  --  ENET.ONELINERS
#   [optional "-NetOneliner-" tag] / DATE(11 digits) / HANDLE / ORIGIN /
#   LOCATION(city 0x85 state) / MESSAGE , each CR-terminated, rec ends 0x5E 0x0D
# ---------------------------------------------------------------------------
_DS2_TAG = re.compile(rb"^-[A-Za-z\xC1-\xDA].*-$")       # e.g. -NetOneliner-
_DIGITS11 = re.compile(rb"^[0-9]{11}$")

def _ds2_tag_is_oneliner(line: bytes) -> bool:
    return petscii_to_text(line).strip().lower() == "-netoneliner-"

def parse_ds2(data: bytes) -> list[CanonicalOneliner]:
    """Parse ENET.ONELINERS, returning ONLY the -NetOneliner- entries."""
    out = []
    for rec in split_records(data):
        lines = _lines(rec)
        # strip leading empty lines
        while lines and not lines[0].strip(bytes([0x20, 0xA0])):
            lines.pop(0)
        if not lines:
            continue
        tagged = bool(_DS2_TAG.match(lines[0].strip()))
        if tagged:
            if not _ds2_tag_is_oneliner(lines[0]):
                continue                          # NetWall / NetSubs / NetUpdate -> skip
            lines = lines[1:]
        else:
            # untagged record: only treat as a oneliner if line0 looks like the
            # 11-digit date header (otherwise it's some other untagged net item)
            if not (lines and _DIGITS11.match(lines[0].strip())):
                continue
        if len(lines) < 5:
            continue
        raw_date, handle, origin, location, message = lines[0], lines[1], lines[2], lines[3], lines[4]
        d = petscii_to_text(raw_date)
        iso = ""
        if len(d) >= 7 and d[1:7].isdigit():
            yy, mm, dd = d[1:3], d[3:5], d[5:7]
            iso = f"20{yy}-{mm}-{dd}"
        out.append(CanonicalOneliner(
            handle=petscii_to_text(handle),
            origin=petscii_to_text(origin),
            location=petscii_to_text(location, mci_sep_to=","),
            message=petscii_to_text(message),
            date=iso,
            serial=d,
        ))
    return out

def build_ds2(entry: CanonicalOneliner, *, tagged: bool = True,
              route_flag: str = "0", hhmm: str = "0000") -> bytes:
    """Build one ENET.ONELINERS record (with 0x5E 0x0D terminator)."""
    # DATE = [1 route/flag digit][YYMMDD][4 digits time] = 11 digits
    if entry.serial and _DIGITS11.match(entry.serial.encode()):
        date11 = entry.serial
    else:
        if entry.date and re.match(r"\d{4}-\d{2}-\d{2}", entry.date):
            yy, mm, dd = entry.date[2:4], entry.date[5:7], entry.date[8:10]
        else:
            yy, mm, dd = "00", "00", "00"
        date11 = f"{route_flag[0]}{yy}{mm}{dd}{hhmm:>04}"[:11].ljust(11, "0")
    # LOCATION: re-insert the 0x85 MCI separator for "City, ST"
    loc = entry.location
    loc_bytes = text_to_petscii(loc)
    m = re.match(r"^(.*?),\s*(.*)$", loc)
    if m:
        loc_bytes = text_to_petscii(m.group(1)) + bytes([_MCI_SEP, 0x20]) + text_to_petscii(m.group(2))
    parts = []
    if tagged:
        parts.append(text_to_petscii("-NetOneliner-"))
    parts += [
        date11.encode("ascii"),
        text_to_petscii(entry.handle),
        text_to_petscii(entry.origin),
        loc_bytes,
        text_to_petscii(entry.message),
    ]
    body = bytes([CR]).join(parts) + bytes([CR])
    return body + REC_END


# ---------------------------------------------------------------------------
# C-Net 128 v7.2  --  NM.WALL
#   SERIAL(11 digits) / <node banner lines...> / {9a}By:{05} HANDLE{1f} @ {05}NODE3 /
#   {5c}Q0 / <message lines...> / [optional sig] , rec ends 0x5E 0x0D
# ---------------------------------------------------------------------------
# attribution line, robust to the colour codes around it:
_C128_BY = re.compile(
    rb"[Bb\xC2][Yy\xD9]\s*:?\s*(?P<handle>.*?)\s*@\s*(?P<node>[^\x00-\x1F\x80-\xFF]{1,8})\s*$"
)
_C128_BODY_START = b"\x51\x30"            # "Q0" (preceded by 0x5C MCI intro)

def parse_c128(data: bytes) -> list[CanonicalOneliner]:
    out = []
    for rec in split_records(data):
        lines = _lines(rec)
        while lines and not lines[0].strip(bytes([0x20, 0xA0])):
            lines.pop(0)
        if not lines:
            continue
        serial = petscii_to_text(lines[0]).strip()
        if not _DIGITS11.match(serial.encode()):
            serial = ""                            # tolerate missing serial

        handle = origin = ""
        body_idx = None
        for i, ln in enumerate(lines):
            txt = petscii_to_text(ln)
            # attribution line?  match on the control-stripped text
            mm = re.search(r"\bBy\s*:?\s*(.+?)\s*@\s*([^\s@]{1,8})\s*$", txt, re.IGNORECASE)
            if mm and not handle:
                handle, origin = mm.group(1).strip(), mm.group(2).strip()
            # body start marker \Q0
            if _C128_BODY_START in ln and (b"\x5C" in ln or ln.strip().startswith(b"Q0") or ln.strip() == _C128_BODY_START):
                body_idx = i + 1
        # message body = lines after \Q0 up to (but not incl) a trailing sig
        msg = ""
        if body_idx is not None:
            body_lines = [petscii_to_text(l) for l in lines[body_idx:]]
            body_lines = [b for b in body_lines if b.strip()]
            # drop a trailing one-token signature equal to the handle
            if len(body_lines) >= 2 and body_lines[-1].strip().lower() == handle.strip().lower():
                body_lines = body_lines[:-1]
            msg = " ".join(body_lines).strip()
        out.append(CanonicalOneliner(
            handle=handle, origin=origin, message=msg, serial=serial,
        ))
    return out

def build_c128(entry: CanonicalOneliner, *, serial: str = "",
               node3: str = "") -> bytes:
    """Build one NM.WALL record. Generates a clean (un-ornamented) banner card
    plus the native attribution + {5c}Q0 body markers so it displays correctly.
    serial: 11-digit net serial (caller supplies a unique one)."""
    # NODE3 must be space-free (it's the short origin code after "@" in the
    # attribution line); long board names like "<upstream hub>" get squashed
    # to alnum so the attribution round-trips.
    node = re.sub(r"[^A-Za-z0-9]", "", (node3 or entry.origin or "").lstrip("@")).upper()[:8] or "NET"
    ser = serial if _DIGITS11.match(serial.encode() if serial else b"") else (
        entry.serial if _DIGITS11.match((entry.serial or "").encode() or b"") else "90000000000")
    # minimal banner: board/origin line + optional location line
    banner = []
    board_line = entry.origin.lstrip("@") or node
    banner.append(text_to_petscii(board_line))
    if entry.location:
        banner.append(text_to_petscii(entry.location))
    # attribution line: {9a}By: {05}HANDLE{1f} @ {05}NODE3
    attr = (bytes([0x9A]) + text_to_petscii("By: ") + bytes([0x05])
            + text_to_petscii(entry.handle) + bytes([0x1F])
            + text_to_petscii(" @ ") + bytes([0x05]) + text_to_petscii(node))
    body_start = bytes([0x5C]) + b"Q0"             # \Q0
    msg = text_to_petscii(entry.message)
    lines = [ser.encode("ascii")] + banner + [attr, body_start, msg]
    return bytes([CR]).join(lines) + bytes([CR]) + REC_END


# ---------------------------------------------------------------------------
# C-Net 128 LOCAL graffiti wall -- sys.wall (P1; the wall callers actually see,
# via prg.logon.2). This is the chosen bridge target for board III (easier than
# NM.WALL: P1 / c1541-writable / simple format).
#   header : <cap>CR <count>CR          (cap defaults 12, FIFO-capped, newest last)
#   entry  : <text>CR <handle>CR <stamp15>CR     x count
#   stamp15: node(1) + YYMMDD(6) + tail(8, ends "0020"); board shows LEFT$(,11)
# NO origin-board field exists in this format (local-wall heritage) -- so to show
# the originating BBS per post (like the DS2 net wall) WITHOUT changing the native
# 3-line record layout, the origin is folded into the HANDLE field as
# "<handle> @<origin>" (the native display prints the handle verbatim after "--",
# giving "--RUG RAT @RoF II"). parse_syswall splits it back off so the canonical
# handle (and thus the dedupe key) is unchanged -- a post round-trips byte-stably.
# Empty/fresh wall = "12"CR "0"CR  -> board shows "The wall is clean."
# ---------------------------------------------------------------------------
SYSWALL_CAP = 12
# Separator used to fold the origin BBS into the handle field for display, and to
# split it back off on parse. A literal " @" (space-at); native handles rarely
# contain it, and we split on the LAST occurrence so "BOB @ WORK @RoF II" still
# recovers origin="RoF II".
SYSWALL_ORIGIN_SEP = " @"
# Raw byte folding the poster's city after the origin so the native wall can show
# it too: the handle field becomes  HANDLE @ORIGIN<7C>CITY. 0x7C is dropped by the
# display codec, so it must be split off at the byte level before decoding.
SYSWALL_LOC_SEP = 0x7C

def split_syswall_handle(handle_text: str) -> tuple[str, str]:
    """Recover (handle, origin) from a sys.wall handle field. No separator ->
    origin "" (a plain local post not yet origin-stamped)."""
    if SYSWALL_ORIGIN_SEP in handle_text:
        h, o = handle_text.rsplit(SYSWALL_ORIGIN_SEP, 1)
        return h.rstrip(), o.strip()
    return handle_text, ""

def parse_syswall(data: bytes) -> list[CanonicalOneliner]:
    lines = data.split(bytes([CR]))
    if len(lines) < 2:
        return []
    try:
        count = int(petscii_to_text(lines[1]).strip() or "0")
    except ValueError:
        count = 0
    out, idx = [], 2
    for _ in range(count):
        if idx + 2 >= len(lines):          # not enough lines left for a full entry
            break
        text, handle, stamp = lines[idx], lines[idx + 1], lines[idx + 2]
        idx += 3
        s = petscii_to_text(stamp)
        iso = ""
        if len(s) >= 7 and s[1:7].isdigit():
            iso = f"20{s[1:3]}-{s[3:5]}-{s[5:7]}"
        loc = ""
        if bytes([SYSWALL_LOC_SEP]) in handle:   # city folded after origin
            handle, locb = handle.split(bytes([SYSWALL_LOC_SEP]), 1)
            loc = petscii_to_text(locb, mci_sep_to=",")
        h, org = split_syswall_handle(petscii_to_text(handle))
        out.append(CanonicalOneliner(
            handle=h,
            origin=org,                     # recovered from the folded handle field
            location=loc,                   # recovered city (folded after origin)
            message=petscii_to_text(text),
            date=iso, serial=s,
        ))
    return out

def _syswall_stamp(entry: CanonicalOneliner, node: str = "9") -> str:
    """15-char stamp: node + YYMMDD + 8-char tail ending 0020. Opaque to display
    except LEFT$(,11); only pos2-7 (YYMMDD) is meaningful."""
    if entry.serial and len(entry.serial) == 15 and entry.serial.isdigit():
        return entry.serial
    if entry.date and re.match(r"\d{4}-\d{2}-\d{2}", entry.date):
        yymmdd = entry.date[2:4] + entry.date[5:7] + entry.date[8:10]
    else:
        yymmdd = "000000"
    return (node[0] + yymmdd + "00000020")[:15].ljust(15, "0")

def build_syswall(entries: list[CanonicalOneliner], cap: int = SYSWALL_CAP) -> bytes:
    """Rebuild the whole sys.wall file (it's rewritten wholesale, not appended).
    Keeps the newest `cap` entries, newest LAST (matching native post order)."""
    ents = list(entries)[-cap:]
    parts = [str(cap).encode("ascii"), str(len(ents)).encode("ascii")]
    for e in ents:
        parts.append(text_to_petscii(e.message))
        # fold the origin BBS into the handle field so the native display shows
        # "--HANDLE @ORIGIN" (origin "" -> plain handle, e.g. an un-stamped post),
        # then fold the poster's city after it with the raw 0x7C separator.
        h = f"{e.handle}{SYSWALL_ORIGIN_SEP}{e.origin}" if e.origin else e.handle
        hp = text_to_petscii(h)
        if e.location:
            hp = hp + bytes([SYSWALL_LOC_SEP]) + text_to_petscii(e.location)
        parts.append(hp)
        parts.append(_syswall_stamp(e).encode("ascii"))
    return bytes([CR]).join(parts) + bytes([CR])

def empty_syswall(cap: int = SYSWALL_CAP) -> bytes:
    """A fresh/cleared wall: header only, zero entries -> 'The wall is clean.'"""
    return f"{cap}".encode("ascii") + bytes([CR]) + b"0" + bytes([CR])

# ===========================================================================
# Synthetic self-tests -- exercise the codec, parsers, builders, round-trips.
# (No real captured BBS content is shipped; see git history of the private
#  deployment for byte-exact validation against live boards.)
# ===========================================================================
def _run_tests():
    import sys
    ok = [True]
    def check(name, cond, got=None, want=None):
        if cond: print(f"  PASS  {name}")
        else:
            ok[0] = False; print(f"  FAIL  {name}\n        got : {got!r}\n        want: {want!r}")

    print("[1] PETSCII shifted codec round-trips")
    for s in ["Hello World", "mixed Case 123", "a b-c.d!"]:
        check(f"codec {s!r}", petscii_to_text(text_to_petscii(s)) == s,
              petscii_to_text(text_to_petscii(s)), s)

    print("[2] DS2 -NetOneliner- build -> parse")
    e = CanonicalOneliner(handle="TESTER", origin="@HUB", location="Anytown, ST",
                          message="just a test oneliner!", date="2026-11-29")
    d = build_ds2(e)
    back = parse_ds2(d)[0]
    for f in ("handle","origin","location","message","date"):
        check(f"ds2 {f}", getattr(back,f)==getattr(e,f), getattr(back,f), getattr(e,f))
    check("ds2 byte-stable rebuild", build_ds2(back) == d)

    print("[3] two records in one stream")
    e2 = CanonicalOneliner(handle="USER2", origin="@HUB", location="Elsewhere, ST",
                           message="second!", date="2026-11-28")
    check("count==2", len(parse_ds2(build_ds2(e)+build_ds2(e2)))==2)

    print("[4] C-Net 128 NM.WALL build -> parse (origin via node3)")
    c = build_c128(e, serial="52011059224")
    pc = parse_c128(c)[0]
    check("handle", pc.handle=="TESTER", pc.handle)
    check("message", pc.message==e.message, pc.message)
    check("origin node3", pc.origin=="HUB", pc.origin)

    print("[5] sys.wall build -> parse + FIFO cap + empty")
    sw = build_syswall([e, e2])
    b = parse_syswall(sw)
    check("count", len(b)==2)
    check("handle/msg", b[0].handle=="TESTER" and b[0].message==e.message)

    print("[5b] sys.wall origin fold/unfold round-trips in the handle field")
    eo = CanonicalOneliner(handle="RUG RAT", origin="RoF II",
                           message="the board is back up!", date="2026-11-30")
    el = CanonicalOneliner(handle="BIG JOHN", origin="",     # un-stamped local post
                           message="hello from down south", date="2026-11-30")
    po = parse_syswall(build_syswall([eo, el]))
    check("origin recovered", po[0].origin=="RoF II", po[0].origin)
    check("handle clean of origin", po[0].handle=="RUG RAT", po[0].handle)
    check("no-origin stays empty", po[1].origin=="" and po[1].handle=="BIG JOHN")
    # key must ignore the folded origin so a post round-trips stably (no dup, no churn)
    check("key stable across fold", po[0].key()==eo.key(), po[0].key(), eo.key())
    check("fold is byte-stable rebuild", build_syswall(po)==build_syswall([eo, el]))
    many = [CanonicalOneliner(handle=f"U{i}", origin="", message=f"m{i}", date="2026-11-29")
            for i in range(20)]
    check("FIFO cap 12", len(parse_syswall(build_syswall(many)))==SYSWALL_CAP)
    check("empty wall", parse_syswall(empty_syswall())==[])

    print("[6] dedupe key ignores origin/location (loop-safe across formats)")
    check("ds2 key == c128 key", parse_ds2(build_ds2(e))[0].key()==parse_c128(build_c128(e,serial="1"))[0].key())

    print("[7] MCI escape (backslash 0x5C) passes through the codec intact")
    mci = "\\k1spitfire\\k0"
    check("backslash round-trips", petscii_to_text(text_to_petscii(mci)) == mci,
          petscii_to_text(text_to_petscii(mci)), mci)
    check("encodes to 0x5C", b"\x5c" in text_to_petscii(mci))

    print("[8] sys.wall city folds after origin and is recovered")
    ec = CanonicalOneliner(handle="RUG RAT", origin="RoF II",
                           location="Pensacola, FL",
                           message="the board is back up!", date="2026-11-30")
    pc2 = parse_syswall(build_syswall([ec]))[0]
    check("origin recovered", pc2.origin == "RoF II", pc2.origin)
    check("handle clean", pc2.handle == "RUG RAT", pc2.handle)
    check("city recovered", pc2.location == "Pensacola, FL", pc2.location)
    check("city fold byte-stable", build_syswall([pc2]) == build_syswall([ec]))

    print("\n" + ("ALL PASS" if ok[0] else "SOME FAILURES"))
    sys.exit(0 if ok[0] else 1)

if __name__ == "__main__":
    _run_tests()

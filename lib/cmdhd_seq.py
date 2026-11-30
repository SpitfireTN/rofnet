#!/usr/bin/env python3
"""
cmdhd_seq.py -- CMD-HD native-partition SEQ-file reader for the C-Net oneliner
bridge.

A CBM SEQ file is a chain of 256-byte blocks.  In every block:
    bytes[0:2]   = (next_track, next_sector) link
    bytes[2:256] = up to 254 data bytes
If next_track != 0 this is NOT the last block: all 254 bytes are data and we
follow the link to (next_track, next_sector).  If next_track == 0 this IS the
last block and next_sector is the index of the last valid byte, so the data in
the last block is bytes[2:next_sector+1] (i.e. next_sector-1 data bytes).
Concatenating the data of every block reconstructs the file.

The only format-specific part is mapping a (track, sector) link to a raw byte
offset in the host .dhd image.  On a CMD-HD *native* partition the filesystem is
a flat run of 256-byte sectors, 256 sectors per track, INTERLEAVE 1 (there is no
sector permutation -- a (track, sector) address IS a physical position), so the
map is strictly linear:

    raw = data_base + ((track - 1) * sectors_per_track + sector) * 256

where
  * data_base          = raw byte offset of this partition's logical sector
                         (track 1, sector 0),
  * sectors_per_track  = 256 for CMD-HD native partitions.

There is NO per-link "delta" hack: links are followed verbatim.  (The optional
link_delta argument below is retained only for experimentation; both live
targets use 0.)

This module is READ-ONLY: it opens images 'rb' and never writes to them.

----------------------------------------------------------------------------
DS2 GEOMETRY -- how it was PHYSICALLY CALIBRATED (the DS2 host, ds2.dhd)
----------------------------------------------------------------------------
The DS2 partition is a densely fragmented pool of small net-item files that are
rewritten constantly by a LIVE board, so freed-but-not-overwritten STALE block
copies litter the ~67.0M-67.3M region.  Content-matching a single block is
therefore ambiguous (the same text can exist in a live block and in one or more
stale copies).  The map below was derived from partition-structural anchors that
cannot be faked by stale data, then cross-checked by a whole-region linear fit:

1. Partition header.  raw 67117312 ("P5-ROF/MAIL", link bytes (1,34)) is the
   native-partition header; its link points at the first directory sector.
2. Directory chain (authoritative, live).  The first dir sector was found at
   raw 67125760 (absolute sector index 262210); it lists NET.ONELINERS at start
   (1,69) and links to (1,35); the second dir sector is physically the very next
   block (raw 67126016, sector index 262211).  That pins two exact
   (track,sector)->raw pairs:
        (1,34) -> raw 67125760        (1,35) -> raw 67126016
3. Whole-region linear fit (RANSAC-style vote: for every block whose link is
   non-terminal, assume a physically contiguous successor one sector later and
   solve for the per-track base with slope 1).  Measuring each block's sector
   index relative to a reference origin of raw 67117568, the winning bases are:
        track 1 base = -2   (163 blocks agree; base 0 gets ZERO votes)
        track 2 base = 254  (204 blocks agree)
   Track 2's base (254) = track 1's base (-2) + 256, i.e. one clean 256-sector
   track boundary with NO reserved sectors and interleave 1.  Both collapse to
   ONE global linear model.  In raw = A + B*track + C*sector form:
        A = 67051520,  B = 65536,  C = 256     (B == C * 256, residuals = 0)
   Equivalently:  raw = 67117056 + ((track-1)*256 + sector)*256
        data_base = 67117056,  sectors_per_track = 256.
   Spot-checks: (1,34)->67125760, (1,35)->67126016, (1,69)->67134720 (the live
   file head), all exact.
4. End-to-end check.  Following the REAL links from the directory start (1,69)
   with this map yields a clean 10-block chain (matching the directory's block
   count) that terminates at a proper next_track==0 block, every record decodes
   as coherent PETSCII with correct City/ST + 11-digit date fields, and records
   that span a block boundary reassemble correctly -- e.g. "The world may very
   well ge" | "t its desired downtime." -> "...may very well get its desired
   downtime."  parse_ds2() returns 28 byte-coherent -NetOneliner- records.

WHY THE OLD (data_base=67117568, link_delta=-1) MAPPING WAS WRONG
----------------------------------------------------------------------------
The true origin of logical (1,0) is raw 67117056.  The old data_base, 67117568,
was 67117056 + 512 -- i.e. 2 sectors too high.  The old code "fixed" this with
link_delta=-1 (shift every FOLLOWED link down by 1 sector = 256 bytes), which
(a) was applied only to followed links, never to the start block, and (b) was 1
sector short of the needed 2.  Consequences:
  * The start block was read 2 sectors high and landed on raw 67135232, a STALE
    copy of a "-NetOneliner- RUG RAT" block (logical (1,71)), NOT the live file
    head.  That is the sole reason the old reader *appeared* to begin at RUG RAT
    -- a bug artifact, not the file's real first record.
  * Every followed block was then read 1 sector (256 bytes) high, so the chain
    drifted through wrong/stale blocks; 254-byte data runs from mismatched
    blocks were spliced into records, producing field-bleed garble such as the
    "...The world may very well ge, FL" artifact (a location field bleeding into
    a truncated message).  It salvaged only 11 oneliners and never reached the
    file's true 10-block extent.
The corrected map reads (t,s) exactly and follows the real links; RUG RAT's
"The bat's are glad to see network traffic again!" is still present and
byte-exact -- it is simply the NEWEST entry (last record), not the first.
"""

from __future__ import annotations

SECTOR_SIZE = 256
CMDHD_SECTORS_PER_TRACK = 256     # CMD-HD native partitions: 256 sectors/track


def _raw(data_base: int, sectors_per_track: int,
         track: int, sector: int, link_delta: int = 0) -> int:
    """Map a CBM (track, sector) link to a raw byte offset in the .dhd image.

    CMD-HD native partitions are interleave-1 flat sector runs, so the map is
    strictly linear.  link_delta defaults to 0 (verbatim) and should stay 0 for
    every real partition; it is retained only as an experimentation knob.
    """
    return data_base + ((track - 1) * sectors_per_track
                        + sector + link_delta) * SECTOR_SIZE


def read_seq_chain(image_path: str, data_base: int, sectors_per_track: int,
                   start_track: int, start_sector: int,
                   link_delta: int = 0, max_blocks: int = 4096) -> bytes:
    """Walk a SEQ block chain and return the reconstructed file data bytes.

    Follows (track,sector) links from (start_track,start_sector), stripping the
    2-byte link header of every block and honoring the last-block byte count.

    link_delta is an OPTIONAL per-link sector bias applied to every block
    (including the start block, for a consistent map).  It is 0 for both live
    CMD-HD native targets here; a non-zero value is only an experimentation
    knob and should not be needed for a correctly calibrated data_base.

    Read-only w.r.t. image_path.
    """
    out = bytearray()
    t, s = start_track, start_sector
    seen = set()
    with open(image_path, "rb") as f:
        for _ in range(max_blocks):
            if t == 0:
                break
            if (t, s) in seen:
                raise ValueError(f"SEQ chain loop detected at ({t},{s})")
            seen.add((t, s))
            raw = _raw(data_base, sectors_per_track, t, s, link_delta)
            f.seek(raw)
            block = f.read(SECTOR_SIZE)
            if len(block) < 2:
                raise ValueError(f"short read at raw {raw} ({t},{s})")
            nt, ns = block[0], block[1]
            if nt == 0:
                # last block: ns = index of last valid byte -> data = [2:ns+1]
                out += block[2:ns + 1]
                break
            out += block[2:SECTOR_SIZE]
            t, s = nt, ns
        else:
            raise ValueError("SEQ chain exceeded max_blocks (runaway chain)")
    return bytes(out)


# ---------------------------------------------------------------------------
# TARGET 1 -- C-Net 128 NM.WALL  (the C-Net 128 host)  --  VERIFIED, UNCHANGED
#   Image: cnet128.dhd, partition P4, native subdirectory.
#   VERIFIED geometry: data_base = 15212544, 256 sectors/track, link_delta = 0.
#   NM.WALL start = track 5, sector 213 -> raw 15529216.  8 blocks, SEQ ($81).
#   parse_c128() of the result returns exactly 5 records (rec0 JAZZY J / CIB /
#   serial 52011059224; rec2 BUCKO).
# ---------------------------------------------------------------------------
NM_WALL_DATA_BASE = 15212544
NM_WALL_START_TRACK = 5
NM_WALL_START_SECTOR = 213


def read_nm_wall(image_path: str) -> bytes:
    """Reconstruct the C-Net 128 NM.WALL SEQ file from a cnet128.dhd image."""
    return read_seq_chain(image_path, NM_WALL_DATA_BASE,
                          CMDHD_SECTORS_PER_TRACK,
                          NM_WALL_START_TRACK, NM_WALL_START_SECTOR,
                          link_delta=0)


# ---------------------------------------------------------------------------
# TARGET 2 -- C-Net 64 DS2 ENET.ONELINERS  (the DS2 host)
#   Image: ds2.dhd.
#   PHYSICALLY-CALIBRATED geometry (see module docstring for the derivation):
#     data_base          = 67117056   (raw of logical track 1, sector 0)
#     sectors_per_track  = 256         (CMD-HD native, interleave 1)
#     start (track,sector) = (1, 69)   (from the live directory entry)
#     link_delta         = 0           (links followed verbatim; NO -1 hack)
#   raw = 67117056 + ((track-1)*256 + sector)*256  ==  A + B*track + C*sector
#   with A=67051520, B=65536, C=256 (B == C*256, residuals 0).
# ---------------------------------------------------------------------------
ENET_DATA_BASE = 67117056
ENET_START_TRACK = 1
ENET_START_SECTOR = 69
ENET_LINK_DELTA = 0


def read_enet_oneliners(image_path: str) -> bytes:
    """Reconstruct the C-Net 64 DS2 ENET.ONELINERS SEQ file.

    Yields the live 10-block chain; parse_ds2() of the result returns 28
    byte-coherent -NetOneliner- records (see module docstring).
    """
    return read_seq_chain(image_path, ENET_DATA_BASE,
                          CMDHD_SECTORS_PER_TRACK,
                          ENET_START_TRACK, ENET_START_SECTOR,
                          link_delta=ENET_LINK_DELTA)


if __name__ == "__main__":
    import sys
    img = sys.argv[1] if len(sys.argv) > 1 else "/tmp/c128-seqtest.dhd"
    sys.path.insert(0, "/path/to/rofnet")
    from oneliner_bridge import parse_c128

    data = read_nm_wall(img)
    recs = parse_c128(data)
    print(f"NM.WALL: {len(data)} bytes -> {len(recs)} records")
    if recs:
        r = recs[0]
        print(f"  record[0]: handle={r.handle!r} origin={r.origin!r} "
              f"serial={r.serial!r}")
        print(f"             message={r.message[:60]!r}")

# ROFNET

**A file-level bridge that networks a Commodore C-Net 128 BBS and a C-Net 64 "DS2" BBS together** — sharing their one-liner wall *and* their networked message bases, so the 128 board rides the DS2 message network as a downstream point.

The two platforms run **different, mutually-incompatible native net protocols** (the 64's DS2 net uses batched `N.*` packets + a dial-in handshake; the 128 uses its own `NM.*`/PUNTER scheme). ROFNET doesn't try to make them speak each other's protocol. Instead it reads each board's local net files, translates records between the two on-disk formats, and writes them into the *other* board's own ingest path — letting each board's native code do the filing. The DS2 board remains the only real participant on the wider network; the 128 is a **point** hanging off it.

```
C-Net 128 board  <--ROFNET (hourly)-->  C-Net 64 DS2 board  <--DS2 net-->  other boards
  (sys.wall,                              (NET.ONELINERS,                   (hub, etc.)
   message bases)                          message bases, N.FILES)
```

## What works (both proven on live boards)

| Flow | Mechanism |
|------|-----------|
| One-liner wall, DS2 → 128 | mirror the DS2 net wall into the 128's `sys.wall` (hourly) |
| One-liner wall, 128 → DS2 → network | push new 128 posts into the DS2's outbound (`N.FILES`); the DS2's own poll broadcasts them |
| Message bases, 128 → DS2 → network | translate 128 netsub posts → DS2 `-NetSubs-` records → the DS2's `n.temp`; its `net.sort` files them locally and forwards upstream |
| Message bases, network → 128 | translate inbound DS2 `-NetSubs-` → per-base `nr.*` spools → the 128's native `net-assemble`/`net-subs` files them |

Posts originating on the point board are stamped with its own origin name so the rest of the network knows where they came from (the origin field is free text that survives every hop; only the date gets re-stamped).

## Repository layout

```
lib/                 reusable Python (the actual IP)
  oneliner_bridge.py   PETSCII codec + parse/build for DS2 NET.ONELINERS,
                       C-Net 128 NM.WALL, and C-Net 128 sys.wall formats
  netsub_bridge.py     parse/build for DS2 -NetSubs- records <-> 128 nt./Nsubs/nr. spools
  cmdhd_seq.py         raw CMD-HD native-partition SEQ reader (follows the CBM
                       block chain at raw image offsets -- c1541 can't reach
                       files in nested CMD-HD partitions)
  wall_bridge.py       one-liner-wall orchestrator (extract->dedupe->translate->emit)
  netsub_cli.py        message-base orchestrator
  rofnet_config.example.py   copy to rofnet_config.py (identity + codes + geometry)
scripts/
  rofnet-hourly.sh     the hourly sync (reads both boards, translates, delivers)
  rofnet-setup.sh      installs the systemd timer + the DS2-side extractor
systemd/               user timer + service for the hourly sync
cnet-patches/
  net-subs-redim-fix.diff   a bugfix for C-Net 128's own net-subs (see below)
config.example.sh      copy to config.sh (hosts, paths, service names, ports)
```

## Key technical notes

- **Formats are PETSCII "shifted" mode** everywhere: `0x41–0x5A` = lowercase, `0xC1–0xDA` = UPPERCASE, `0xA0` = space. Records are CR(`0x0D`)-delimited; one-liner records end with the sentinel `^`+CR (`0x5E 0x0D`).
- **Message-base routing keys are the first 3 characters of each base name, matched byte-exactly** across boards (case matters — `"BBS"` ≠ `"Bbs"`). Keep the networked base names aligned on both boards and set `DS2_CODES` to match.
- **`cmdhd_seq.py`** exists because `c1541` only mounts a CMD-HD image's root partition; the net data lives in nested native partitions. The reader maps a `(track,sector)` link to a raw byte offset via a per-partition geometry (`raw = base + ((track-1)*spt + sector)*256`) and walks the 2-byte block chain, so multi-block files aren't corrupted by the link headers. Geometry constants are board-specific — calibrate per your image (see the module docstring).
- **Easiest integration trick:** point the DS2 board's net drive at a standard **1581 `.d81`** image (a second VICE drive) instead of its CMD-HD partition. `c1541` reads/writes `.d81` natively, so delivering records becomes a one-line `c1541` write instead of raw block/BAM surgery. The DS2 net code only uses plain CBM SEQ operations on its net drive, so this is transparent to it.
- **Live-image discipline:** a VICE emulator and `c1541` must not both hold a disk image open, so every write happens in a brief board-down window (stop watchdog + board, back up, write, restart) — the scripts do this, abort if a caller is connected, and auto-restore on error.

### The C-Net 128 net-subs bugfix (`cnet-patches/`)

While getting inbound message-base filing to work we hit a latent bug in C-Net 128's own `prg.net-subs`: it re-executes `DIM si$,zz$,cy$` on every overlay load (C-Net overlays don't `CLR`), so once those arrays are already dimmed by an earlier module it throws an **untrapped `?REDIM'D ARRAY`** — crashing the board in a watchdog loop whenever net processing runs. The three-line fix (guard each dim with `TRAP`/`RESUME NEXT`, arm the trap first, and fix a wrong-filename scratch in the trap handler) is provided as a unified diff against the de-tokenized module. **C-Net is © 1991 Perako Soft-Ware / K. Lee Loftiss & Al Greene** — only the diff of the fix is included here, not their module.

## Setup (sketch)

1. `cp config.example.sh config.sh` and `cp lib/rofnet_config.example.py lib/rofnet_config.py`; edit both for your two boards (hosts, image paths, service names, board identity, base codes, CMD-HD geometry).
2. Make the networked base names on both boards share matching 3-char prefixes; set `DS2_CODES` to them.
3. (Recommended) move the DS2 board's net drive to a `.d81` (see trick above).
4. `scripts/rofnet-setup.sh` installs the hourly `systemd --user` timer and deploys `cmdhd_seq.py` to the DS2 host for extraction.

## Operational notes

- The DS2 board processes incoming net on its **own ~2-hour timer** (or the sysop can trigger it on demand from the Waiting-for-Call screen). The hourly bridge always delivers records to the board's ingest file; the board files them on its next cycle — so inbound can lag up to the board's poll interval unless triggered manually.
- The bridge keeps a JSON state file per direction for idempotency / loop-prevention, and a cumulative "seen" set so content that rotates off one board's wall is never re-sent back to the network.
- Inbound calls from the network require the DS2 board to actually answer on its net port — make sure no port-forward redirects that port elsewhere.

## License

MIT (see `LICENSE`). The C-Net 128 bugfix diff concerns third-party software as noted above.

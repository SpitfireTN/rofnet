#!/bin/bash
# ROFNET configuration -- copy to config.sh and edit for your cluster.
# config.sh is git-ignored; nothing here is committed with real values.
#
# ROFNET bridges a C-Net 128 BBS ("board III") as a downstream point off a
# C-Net 64 DS2 BBS ("board II"), syncing the oneliner wall + networked message
# bases between them (and thus onto the DS2 network). See README.md.

# ---- SSH hosts (names from your ~/.ssh/config, or user@host) ----
C128_HOST="board3"          # host running the C-Net 128 board (VICE x128)
DS2_HOST="board2"           # host running the C-Net 64 DS2 board (VICE x64sc)

# ---- C-Net 128 (board III) ----
C128_IMAGE="/path/to/cnet128.dhd"                 # its CMD-HD disk image
C128_SERVICE="cnet128.service"                    # systemd --user unit
C128_WATCHDOG='app-cnet128\x2dwatchdog@autostart.service'
C128_PORT=8502                                    # caller/telnet port

# ---- C-Net 64 DS2 (board II) ----
DS2_IMAGE="/path/to/ds2-cmdhd.dhd"                # its CMD-HD disk image
DS2_NETDRIVE="/path/to/rofnet-net.d81"            # the 1581 net drive (device 9)
DS2_SERVICE="ds2-cnet64.service"
DS2_WATCHDOG="ds2-watchdog.service"
DS2_PORT=6400
DS2_HOME="/path/to/ds2/home"           # home dir on the DS2 host (ssh user)
DS2_C1541="/path/to/vice/bin/c1541"               # VICE c1541 on the DS2 host
DS2_VICE_LIB="/path/to/vice/lib"                  # its LD_LIBRARY_PATH
DS2_ROFNET_DIR="/path/to/ds2/rofnet"              # where cmdhd_seq.py is deployed DS2-side

# ---- ROFNET install dir on the C128 host ----
ROFNET_DIR="/path/to/bbs-tooling/rofnet"
BAKDIR="$HOME/bak-attic"                          # where board-down backups land

# ---- identity stamped on this board's outbound posts ----
ROF3_NAME="My BBS III"                            # full net name (board III)
ROF3_LOCATION="Your City, ST"
UPSTREAM_NODE="Upstream Hub"                       # board II's home-node name on the net

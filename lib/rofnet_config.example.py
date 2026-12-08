"""ROFNET Python configuration -- copy to rofnet_config.py and edit.
rofnet_config.py is git-ignored; the modules fall back to these placeholder
defaults if it's absent, so the self-tests still run on a fresh clone."""

# Identity stamped on board-III-originated posts as they enter the DS2 network.
# The DS2 net carries origin as free text that survives every hop, so this
# displays network-wide exactly as set. Use the full board name (the net's
# convention is full names; the 3-char base codes below are a separate thing).
ROF3_ORIGIN   = "My BBS III"
ROF3_LOCATION = "Your City, ST"

# Per-post origin shown on the 128 sys.wall ("--HANDLE @<tag>", like the DS2 net
# wall). Maps a canonical origin (the verbose net name a board stamps, or a node
# code) to the short label shown after the handle. Local 128 posts (origin "")
# are shown as THIS board, i.e. the tag for ROF3_ORIGIN. Anything not mapped is
# shown as-is minus a leading "@" and capped to 16 chars. Keys must byte-match
# the origins your network actually carries (see a DS2 wall extract).
ORIGIN_WALL_TAGS = {
    "My BBS III": "BBS III",       # this board's own posts (ROF3_ORIGIN -> tag)
    # "Reign of Fire II": "RoF II",
    # "Some Other BBS":   "Other",
}

# Short display tags for the networked MESSAGE-BASE "Orgin:" line. The origin is
# truncated to 15 chars, so two boards whose names share the first 15 chars (e.g.
# "<Board> II" / "<Board> III") both show the SAME truncated origin and become
# indistinguishable. Map long origin names (LOWER-CASED keys) to short, distinct
# tags. Anything not mapped is shown as-is (truncated to 15). Empty = no mapping.
ORIGIN_SHORT = {
    # "my bbs ii":  "BBS II",
    # "my bbs iii": "BBS III",
    # "big playground name": "BigPlay",
}

# The networked message-base 3-char codes, EXACT case, matching the first 3
# characters of each base's name on BOTH boards and across the DS2 network.
# net.sort routes by byte-exact left$(name,3) -- case matters (e.g. "BBS" not
# "Bbs"). Order/content must match your boards' networked base list.
DS2_CODES = ["For", "BBS", "Emu", "Doo", "Pro", "Gam",
             "New", "Mus", "Mov", "Spo", "Sci", "DS2"]

# CMD-HD SEQ geometry for reading the DS2 net files via cmdhd_seq (board-
# specific; derive per README "CMD-HD geometry"). Example values shown.
DS2_NETPART_BASE = 67117056     # raw byte base of the net partition
DS2_SECTORS_PER_TRACK = 256

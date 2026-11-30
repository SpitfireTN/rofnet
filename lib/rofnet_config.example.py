"""ROFNET Python configuration -- copy to rofnet_config.py and edit.
rofnet_config.py is git-ignored; the modules fall back to these placeholder
defaults if it's absent, so the self-tests still run on a fresh clone."""

# Identity stamped on board-III-originated posts as they enter the DS2 network.
# The DS2 net carries origin as free text that survives every hop, so this
# displays network-wide exactly as set. Use the full board name (the net's
# convention is full names; the 3-char base codes below are a separate thing).
ROF3_ORIGIN   = "My BBS III"
ROF3_LOCATION = "Your City, ST"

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

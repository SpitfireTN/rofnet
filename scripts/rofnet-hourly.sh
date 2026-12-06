#!/bin/bash
ROFNET_CFG="${ROFNET_CFG:-$(cd "$(dirname "$0")/.." && pwd)/config.sh}"; . "$ROFNET_CFG"
# ROFNET hourly sync v3 (${C128_HOST}):
#   WALL:    DS2 net.oneliners <-> 128 sys.wall (mirror down / push up via n.files)
#   NETSUBS: 128 outbound (nt.* + Nsubs.READ) -> DS2 n.temp (files + forwards)
#            DS2 n.RoF III -> 128 nr.<base> spools (native filing via net-assemble)
# Boards only touched (brief stop/write/restart) when something changed, never
# with a caller connected. All writes backed up; state files give idempotency.
set -u
RN=${ROFNET_DIR}
LIVE=${C128_IMAGE}
D81=${DS2_NETDRIVE}
WD='app-cnet128\x2dwatchdog@autostart.service'
LOG="$RN/rofnet.log"
SPOOL="$RN/spool"; mkdir -p "$SPOOL" "$SPOOL/delivered"
BAKD="$RN/backups"; mkdir -p "$BAKD"
TMP=$(mktemp -d /tmp/rofnet.XXXXXX)
trap 'rm -rf "$TMP"' EXIT
log(){ echo "$(date '+%F %T') $*" >> "$LOG"; }
restart_board(){ systemctl --user start ${C128_SERVICE} 2>/dev/null; systemctl --user start "$WD" 2>/dev/null; }

HAS_D81=0
ssh -o ConnectTimeout=15 ${DS2_HOST} "test -f $D81" 2>/dev/null && HAS_D81=1

# ---------- 1. DS2 wall extract ----------
if [ "$HAS_D81" = 1 ]; then
  ssh -o ConnectTimeout=15 ${DS2_HOST} "export LD_LIBRARY_PATH=${DS2_VICE_LIB}; \
    ${DS2_C1541} -attach $D81 8 -read 'net.oneliners,s' /tmp/rofnet-no.bin >/dev/null 2>&1; \
    cat /tmp/rofnet-no.bin; rm -f /tmp/rofnet-no.bin" > "$TMP/ds2.bin" 2>/dev/null
else
  ssh -o ConnectTimeout=15 ${DS2_HOST} \
    "python3 -c \"import sys;sys.path.insert(0,'${DS2_ROFNET_DIR}');import cmdhd_seq;sys.stdout.buffer.write(cmdhd_seq.read_enet_oneliners('${DS2_IMAGE}'))\"" \
    > "$TMP/ds2.bin" 2>/dev/null
fi
[ -s "$TMP/ds2.bin" ] || { log "ERROR DS2 extract empty (d81=$HAS_D81)"; exit 1; }

# ---------- 2. 128 extracts (read-only) ----------
c1541 -attach "$LIVE" 8 -read "sys.wall,s" "$TMP/wall_now.bin" >/dev/null 2>&1
[ -s "$TMP/wall_now.bin" ] || { log "ERROR sys.wall read empty"; exit 1; }
# netsub outbound artifacts
NTSPECS=()
while IFS= read -r nm; do
  safe=$(echo "$nm" | tr " /" "__")
  c1541 -attach "$LIVE" 8 -read "$nm,s" "$TMP/$safe.bin" >/dev/null 2>&1
  [ -s "$TMP/$safe.bin" ] && NTSPECS+=("--nt" "$TMP/$safe.bin:${nm#nt.}")
done < <(c1541 -attach "$LIVE" 8 -dir 2>/dev/null | grep -oE '"nt\.[^"]+"' | tr -d '"')
HAS_NSR=0
# net-assemble emits one Nsubs.<target> per downstream node (Nsubs.READ + any
# per-connection targets); gather them all so none are left to re-forward.
: > "$TMP/nsubsread.bin"
NSUBS_FILES=()
while IFS= read -r _nsf; do
  [ -z "$_nsf" ] && continue
  c1541 -attach "$LIVE" 8 -read "$_nsf,s" "$TMP/nsf_one.bin" >/dev/null 2>&1
  if [ -s "$TMP/nsf_one.bin" ]; then cat "$TMP/nsf_one.bin" >> "$TMP/nsubsread.bin"; NSUBS_FILES+=("$_nsf"); fi
done < <(c1541 -attach "$LIVE" 8 -dir 2>/dev/null | grep -oE '"Nsubs\.[^"]+"' | tr -d '"')
[ -s "$TMP/nsubsread.bin" ] && HAS_NSR=1

# ---------- 3. wall bridge ----------
cd "$RN"
if ! python3 wall_bridge.py --ds2-bytes "$TMP/ds2.bin" --c128-bytes "$TMP/wall_now.bin" \
     --out "$TMP/out" --state "$RN/bridge-state.json" --date "$(date +%F)" --commit-state \
     >/dev/null 2>"$TMP/br.err"; then
  log "ERROR wall bridge: $(tr -d '\n' <"$TMP/br.err")"; exit 1; fi
if [ -s "$TMP/out/post-to-ds2.bin" ]; then
  cp "$TMP/out/post-to-ds2.bin" "$SPOOL/push-$(date +%Y%m%d-%H%M%S).bin"
  log "staged wall push-up $(stat -c %s "$TMP/out/post-to-ds2.bin")B"
fi

# ---------- 4. netsub outbound (128 -> DS2) ----------
NSARGS=()
[ ${#NTSPECS[@]} -gt 0 ] && NSARGS+=("${NTSPECS[@]}")
[ "$HAS_NSR" = 1 ] && NSARGS+=(--nsubs-read "$TMP/nsubsread.bin")
NSR_PROCESSED=0
if [ ${#NSARGS[@]} -gt 0 ]; then
  if python3 netsub_cli.py outbound --state "$RN/netsub-state.json" \
       --out "$TMP/netsub-to-ds2.bin" "${NSARGS[@]}" --commit >> "$LOG" 2>&1; then
    NSR_PROCESSED=1
  else
    log "ERROR netsub outbound cli failed (Nsubs.READ kept)"
  fi
  if [ -s "$TMP/netsub-to-ds2.bin" ]; then
    cp "$TMP/netsub-to-ds2.bin" "$SPOOL/nsub-$(date +%Y%m%d-%H%M%S).bin"
    log "staged netsub push-up $(stat -c %s "$TMP/netsub-to-ds2.bin")B"
  fi
fi

# ---------- 5. board II window: deliver wall+netsub, capture n.RoF III ----------
PW=$(ls -1 "$SPOOL"/push-*.bin 2>/dev/null | wc -l)
PN=$(ls -1 "$SPOOL"/nsub-*.bin 2>/dev/null | wc -l)
NEED_R2=0; [ $((PW+PN)) -gt 0 ] && [ "$HAS_D81" = 1 ] && NEED_R2=1
# also open a window if the inbound feed file exists
if [ "$HAS_D81" = 1 ] && [ "$NEED_R2" = 0 ]; then
  ssh -o ConnectTimeout=15 ${DS2_HOST} "export LD_LIBRARY_PATH=${DS2_VICE_LIB}; \
    ${DS2_C1541} -attach $D81 8 -read 'n.RoF III,s' /tmp/rofnet-chk.bin >/dev/null 2>&1; \
    test -s /tmp/rofnet-chk.bin && echo YES; rm -f /tmp/rofnet-chk.bin" 2>/dev/null | grep -q YES && NEED_R2=1
fi
if [ "$NEED_R2" = 1 ]; then
  cat "$SPOOL"/push-*.bin > "$TMP/dw.bin" 2>/dev/null || : > "$TMP/dw.bin"
  cat "$SPOOL"/nsub-*.bin > "$TMP/dn.bin" 2>/dev/null || : > "$TMP/dn.bin"
  scp -q "$TMP/dw.bin" ${DS2_HOST}:/tmp/rofnet-dw.bin 2>/dev/null
  scp -q "$TMP/dn.bin" ${DS2_HOST}:/tmp/rofnet-dn.bin 2>/dev/null
  if ssh -o ConnectTimeout=25 ${DS2_HOST} 'bash -s' > "$TMP/r2out.txt" 2>&1 <<'RRS'
set -u
export XDG_RUNTIME_DIR=/run/user/$(id -u)
ROF=${DS2_HOME}; D81=$ROF/vdisk/rofnet-net.d81
C=$ROF/linux/vice/usr/bin/c1541; export LD_LIBRARY_PATH=$ROF/linux/vice/usr/lib
EST=$(ss -tn 2>/dev/null | awk '$1=="ESTAB" && $4 ~ /:${DS2_PORT}$/' | wc -l)
[ "$EST" -gt 0 ] && { echo "DEFER caller"; exit 4; }
systemctl --user stop ${DS2_WATCHDOG} 2>/dev/null
systemctl --user stop ${DS2_SERVICE} 2>/dev/null
for i in $(seq 1 24); do pgrep -x x64sc >/dev/null || break; sleep 0.5; done
pgrep -x x64sc >/dev/null && { echo "x64sc stuck"; systemctl --user start ${DS2_SERVICE}; systemctl --user start ${DS2_WATCHDOG}; exit 1; }
cp -a "$D81" "$D81.bak-rrs"
python3 - "$D81" <<'PY'
import sys, subprocess, os
D81=sys.argv[1]
C="${DS2_C1541}"
env={"LD_LIBRARY_PATH":"${DS2_VICE_LIB}","PATH":"/usr/bin:/bin"}
def c1541(*a, okfail=False):
    r=subprocess.run([C,"-attach",D81,"8",*a],env=env,capture_output=True)
    if r.returncode and not okfail: raise SystemExit("c1541 fail %r"%(a,))
def readf(name):
    p="/tmp/rrs-r.bin"
    if os.path.exists(p): os.remove(p)
    c1541("-read",name+",s",p,okfail=True)
    return open(p,"rb").read() if os.path.exists(p) else None
def writef(name,data):
    p="/tmp/rrs-w.bin"; open(p,"wb").write(data)
    c1541("-delete",name,okfail=True); c1541("-write",p,name+",s"); os.remove(p)
def split_records(payload):
    recs=[]; start=0; i=0
    while i < len(payload)-1:
        if payload[i]==0x5E and payload[i+1]==0x0D:
            recs.append(payload[start:i+2]); i+=2; start=i
        else: i+=1
    return recs
# wall records -> n.files
dw=open("/tmp/rofnet-dw.bin","rb").read() if os.path.exists("/tmp/rofnet-dw.bin") else b""
if dw:
    nf=readf("n.files") or b""
    add=[r for r in split_records(dw) if r not in nf]
    if add: writef("n.files", nf+b"".join(add))
    print("wall->n.files +%d"%len(add))
# netsub records -> n.temp
dn=open("/tmp/rofnet-dn.bin","rb").read() if os.path.exists("/tmp/rofnet-dn.bin") else b""
if dn:
    ntp=readf("n.temp") or b""
    add=[r for r in split_records(dn) if r not in ntp]
    if add: writef("n.temp", ntp+b"".join(add))
    print("netsub->n.temp +%d"%len(add))
# capture + scratch the DS2->128 feed
feed=readf("n.RoF III")
if feed:
    open("/tmp/rofnet-feed.bin","wb").write(feed)
    c1541("-delete","n.RoF III",okfail=True)
    print("captured n.RoF III %dB"%len(feed))
else:
    open("/tmp/rofnet-feed.bin","wb").write(b"")
PY
RC=$?
if [ $RC -ne 0 ]; then cp -a "$D81.bak-rrs" "$D81"; echo "RRS FAILED restored"; fi
rm -f "$D81.bak-rrs" /tmp/rofnet-dw.bin /tmp/rofnet-dn.bin
systemctl --user start ${DS2_SERVICE} 2>/dev/null
systemctl --user start ${DS2_WATCHDOG} 2>/dev/null
exit $RC
RRS
  then
    cat "$TMP/r2out.txt" >> "$LOG"
    for f in "$SPOOL"/push-*.bin "$SPOOL"/nsub-*.bin; do [ -f "$f" ] && mv "$f" "$SPOOL/delivered/"; done
    scp -q ${DS2_HOST}:/tmp/rofnet-feed.bin "$TMP/feed.bin" 2>/dev/null
    ssh -o ConnectTimeout=15 ${DS2_HOST} "rm -f /tmp/rofnet-feed.bin" 2>/dev/null
    log "board II delivery OK (wall=$PW nsub=$PN feed=$(stat -c %s "$TMP/feed.bin" 2>/dev/null || echo 0)B)"
  else
    RC=$?
    cat "$TMP/r2out.txt" >> "$LOG" 2>/dev/null
    [ "$RC" = 4 ] && log "board II delivery deferred (caller)" || log "board II delivery FAILED rc=$RC (spool kept)"
  fi
fi

# ---------- 6. DS2 -> 128 inbound (nr. batches) ----------
NRDIR="$TMP/nr"; NEED128_NR=0
if [ -s "$TMP/feed.bin" ]; then
  # extract base names fresh from d.smain
  c1541 -attach "$LIVE" 8 -read "d.smain,s" "$TMP/sm.bin" >/dev/null 2>&1
  BASES=$(python3 -c "
import sys
d=open('$TMP/sm.bin','rb').read(); L=d.split(b'\x0d')
def pet(bs): return ''.join(chr(b+0x20) if 0x41<=b<=0x5A else chr(b-0x80) if 0xC1<=b<=0xDA else chr(b) if 0x20<=b<=0x5F else '?' for b in bs)
n=int(pet(L[0]).strip())
print('|'.join(pet(L[1+b*6])[31:].rstrip() for b in range(n)))")
  python3 netsub_cli.py inbound --infile "$TMP/feed.bin" --bases "$BASES" --outdir "$NRDIR" >> "$LOG" 2>&1
  [ -s "$NRDIR/nr-map.txt" ] && NEED128_NR=1
fi

# ---------- 7. 128 window: wall write + nr. spools + Nsubs.READ cleanup ----------
WALL_CHG=0; cmp -s "$TMP/out/sys.wall.new" "$TMP/wall_now.bin" || WALL_CHG=1
NEED128=0
[ "$WALL_CHG" = 1 ] && NEED128=1
[ "$NEED128_NR" = 1 ] && NEED128=1
# only clean Nsubs.READ if the outbound step actually processed it
if [ "$HAS_NSR" = 1 ] && [ "$NSR_PROCESSED" = 1 ]; then NEED128=1; else HAS_NSR=0; fi
if [ "$NEED128" = 1 ]; then
  EST=$(ss -tn 2>/dev/null | awk '$1=="ESTAB" && $4 ~ /:${C128_PORT}$/' | wc -l)
  if [ "$EST" -gt 0 ]; then log "128 work pending but $EST caller(s) -> defer"; exit 0; fi
  pkill -f watchdog.sh 2>/dev/null
  systemctl --user stop "$WD" 2>/dev/null
  systemctl --user stop ${C128_SERVICE} 2>/dev/null
  for i in $(seq 1 20); do pgrep -x x128 >/dev/null || break; sleep 0.5; done
  pgrep -x x128 >/dev/null && { pkill -x x128; sleep 1; }
  if pgrep -x x128 >/dev/null; then log "ERROR x128 won't stop"; restart_board; exit 1; fi
  BAKFILE="$BAKD/$(basename "$C128_IMAGE").$(date +%Y%m%d-%H%M%S)"
  cp -a "$LIVE" "$BAKFILE" || { log "ERROR 128 backup failed"; restart_board; exit 1; }
  ls -1t "$BAKD"/$(basename "$C128_IMAGE").* 2>/dev/null | tail -n +25 | xargs -r rm -f
  OK=1
  if [ "$WALL_CHG" = 1 ]; then
    c1541 -attach "$LIVE" 8 -delete "sys.wall" -write "$TMP/out/sys.wall.new" "sys.wall,s" >/dev/null 2>&1
    c1541 -attach "$LIVE" 8 -read "sys.wall,s" "$TMP/vw.bin" >/dev/null 2>&1
    cmp -s "$TMP/out/sys.wall.new" "$TMP/vw.bin" || OK=0
  fi
  if [ "$NEED128_NR" = 1 ] && [ "$OK" = 1 ]; then
    while IFS=$'\t' read -r hostf cbm; do
      c1541 -attach "$LIVE" 8 -read "$cbm,s" "$TMP/nrold.bin" >/dev/null 2>&1
      if [ -s "$TMP/nrold.bin" ]; then
        python3 -c "
old=open('$TMP/nrold.bin','rb').read()
new=open('$hostf','rb').read()
end=b'\x5e\x5e\x5e\x0d'
if old.endswith(end): old=old[:-len(end)]
open('$TMP/nrmerged.bin','wb').write(old+new)"
        SRC="$TMP/nrmerged.bin"
      else
        SRC="$hostf"
      fi
      c1541 -attach "$LIVE" 8 -delete "$cbm" >/dev/null 2>&1
      c1541 -attach "$LIVE" 8 -write "$SRC" "$cbm,s" >/dev/null 2>&1
      rm -f "$TMP/nrold.bin" "$TMP/nrmerged.bin"
      log "wrote $cbm ($(stat -c %s "$SRC")B)"
    done < "$NRDIR/nr-map.txt"
  fi
  if [ "$HAS_NSR" = 1 ] && [ "$OK" = 1 ]; then
    for _nsf in "${NSUBS_FILES[@]}"; do c1541 -attach "$LIVE" 8 -delete "$_nsf" >/dev/null 2>&1; done
    c1541 -attach "$LIVE" 8 -delete "Nsend" >/dev/null 2>&1
    c1541 -attach "$LIVE" 8 -delete "Nsend." >/dev/null 2>&1
    log "consumed Nsubs.* (${#NSUBS_FILES[@]} file(s))"
  fi
  if [ "$OK" = 0 ]; then
    log "ERROR 128 write verify -> restoring $BAKFILE"; cp -a "$BAKFILE" "$LIVE"; restart_board; exit 1; fi
  restart_board
  sleep 3
  log "128 updated (wall=$WALL_CHG nr=$NEED128_NR nsr=$HAS_NSR); is-active=$(systemctl --user is-active ${C128_SERVICE}) :${C128_PORT}=$(ss -ltn 2>/dev/null|grep -c ${C128_PORT})"
else
  log "no 128 change (no-op)"
fi

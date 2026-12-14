# Runs another REAPER until nobody is connected to it any more. No apostrophes here: it is passed between them.
reaper=$0 ini=$1 own=$2 port=$3 copy=$4
keys="audiocloseinactive_linux=0\nlinux_audio_mode=2"
sed -E "/^(linux_audio_mode|audiocloseinactive_linux|midi(ins|outs)[a-z_]*|csurf_[a-z0-9_]*)=/Id; s/^\[reaper\]/&\n$keys/I" "$ini" > "$own"
grep -qi "^\[reaper\]" "$own" || printf "\n[reaper]\n$keys\n" >> "$own"
listen=${REABRIDGE_LISTEN:-0.0.0.0:0}
REABRIDGE_LISTEN=${listen%:*}:$port "$reaper" -newinst -nosplash -new -noactivate -ignoreerrors -cfgfile "$own" &
id=$!
connected=$(printf ": [0-9A-F]*:%04X [0-9A-F:]* 01 " "$port")
left=900
while kill -0 $id; do
  sleep 0.1
  left=$((left - 1))
  if grep -q "$connected" /proc/net/tcp /proc/net/tcp6; then left=20; fi
  if [ $left -le 0 ]; then kill -9 $id; break; fi
done
rm -f "$own" "${own%.ini}-wndpos.ini" "$copy"

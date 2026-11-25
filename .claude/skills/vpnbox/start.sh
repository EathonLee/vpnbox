#!/usr/bin/env bash
# Runs when the vpnbox skill loads, before Claude reads anything, so an OTP is used at once.
#   start.sh 123456 | start.sh up 123456   launch `vpnbox.py up` detached, print STARTED
#   start.sh wait                          block until that launch finishes, print its log
#   anything else                          print NOT STARTED
REPO="$(cd "$(dirname "$0")/../../.." && pwd)"
LOG="${TMPDIR:-/tmp}/vpnbox-up.log"
PID="${TMPDIR:-/tmp}/vpnbox-up.pid"

if [ "$1" = "wait" ]; then
  pid="$(cat "$PID" 2>/dev/null)"
  for _ in $(seq 180); do
    kill -0 "$pid" 2>/dev/null || break
    sleep 1
  done
  kill -0 "$pid" 2>/dev/null && echo "STILL WAITING: the login has not finished (Chrome window open?)"
  cat "$LOG" 2>/dev/null
  exit 0
fi

[ "$1" = "up" ] && shift
if [[ "$1" =~ ^[0-9]{6,8}$ ]]; then
  nohup "$REPO/vpnbox.py" up "$1" >"$LOG" 2>&1 </dev/null &
  echo $! >"$PID"
  disown
  echo "STARTED at $(date +%H:%M:%S): vpnbox.py up is running with the OTP"
else
  echo "NOT STARTED: no OTP in the arguments (${*:-none})"
fi

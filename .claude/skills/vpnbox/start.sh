#!/usr/bin/env bash
# Runs when the vpnbox skill loads, before Claude reads anything, so an OTP is used at once.
#   start.sh 123456 | start.sh up 123456   launch `vpnbox.py up` detached, print STARTED,
#                                          then its result if it finishes within 45 s
#                                          never launches beside one that is still running
#   start.sh wait                          block up to 100 s for that launch, print its log
#   anything else                          print NOT STARTED
# The skill passes everything the user typed as one quoted word: split it here, where
# the shell no longer runs it. Globbing is off so a stray * stays a plain character.
set -f
# shellcheck disable=SC2048,SC2086
set -- $*
set +f

REPO="$(cd "$(dirname "$0")/../../.." && pwd)"
LOG="${TMPDIR:-/tmp}/vpnbox-up.log"
PID="${TMPDIR:-/tmp}/vpnbox-up.pid"

# True while the launch recorded in the pid file is still running.
# The command is checked too, so a recycled pid is not mistaken for it.
running() {
  local pid
  pid="$(cat "$PID" 2>/dev/null)"
  [ -n "$pid" ] && ps -o command= -p "$pid" 2>/dev/null | grep -q "vpnbox.py up"
}

# Print the log once the launch ends, or STILL WAITING after $1 seconds.
# A rejected OTP leaves Chrome waiting for ever, so the wait is always bounded.
report() {
  local deadline=$((SECONDS + $1))
  while running && [ "$SECONDS" -lt "$deadline" ]; do
    sleep 0.2
  done
  cat "$LOG" 2>/dev/null
  if running; then
    echo "STILL WAITING: vpnbox.py up has not finished"
  fi
}

if [ "$1" = "wait" ]; then
  if [ ! -f "$PID" ]; then
    echo "NOT STARTED: no launch to wait for"
    exit 0
  fi
  report 100  # under the 120 s default limit of the tool that calls this
  exit 0
fi

[ "$1" = "up" ] && shift
if [[ "$1" =~ ^[0-9]{6,8}$ ]]; then
  if running; then
    # A second login beside a waiting one risks a spent OTP and two VPN processes.
    cat "$LOG" 2>/dev/null
    echo "ALREADY RUNNING: an earlier launch is still going, so this OTP was not used"
    exit 0
  fi
  nohup "$REPO/vpnbox.py" up "$1" >"$LOG" 2>&1 </dev/null &
  echo $! >"$PID"
  disown
  echo "STARTED at $(date +%H:%M:%S): vpnbox.py up is running with the OTP"
  report 45
else
  echo "NOT STARTED: no OTP in the arguments (${*:-none})"
fi

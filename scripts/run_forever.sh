#!/usr/bin/env bash
# Keep the autopilot running permanently: restart it if it exits, keep the Mac awake.
#   nohup scripts/run_forever.sh >> data/autopilot.out 2>&1 &
# Stop: kill the PID in data/run_forever.pid (and then the autopilot it started).
cd "$(dirname "$0")/.." || exit 1
echo $$ > data/run_forever.pid
while true; do
  echo "$(date '+%F %T') starting autopilot"
  caffeinate -i .venv/bin/python -u agents/autopilot.py --every 10
  echo "$(date '+%F %T') autopilot exited ($?), restarting in 5 s"
  sleep 5
done

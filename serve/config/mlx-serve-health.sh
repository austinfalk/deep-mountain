#!/bin/sh
# The mlx-serve LaunchAgent's health check, run every minute by its own
# LaunchAgent: sh mlx-serve-health.sh LABEL PORT LOCK. Installed by
# serve/install.sh beside the plan it renders (service.py).
#
# A crash ends mlx-serve, and launchd's KeepAlive starts it again. A lost GPU
# context does not: mlx-serve latches it, refuses every request with
# gpu_context_lost, and answers /health with 503 {"status":"gpu context lost"}
# until it restarts. This script restarts it then. It leaves the server alone
# while it loads (503 {"status":"loading"}), while it is down or stopped, and
# while a GPU job such as a bench window holds LOCK, the machine's GPU lock.
label=$1 port=$2 lock=$3
[ ! -d "$lock" ] || exit 0
job=gui/$(id -u)/$label
launchctl print "$job" >/dev/null 2>&1 || exit 0
body=$(curl -s -m 10 "http://127.0.0.1:$port/health") || exit 0
case $body in
*'"gpu context lost"'*)
	echo "$(date '+%Y-%m-%d %H:%M:%S') $label reports a lost GPU context: restarting it"
	launchctl kickstart -k "$job"
	;;
esac
exit 0

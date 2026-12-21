#!/bin/zsh -f
set -eu
umask 077
root="$HOME/Library/Application Support/AIHub"
if [[ ! -x "$root/runtime/bin/python3.12" ]]; then
  echo "未找到 AIHub 本机运行环境。"
  exit 1
fi
launch="$HOME/Library/LaunchAgents"
service=com.aihub.service
legacy="com.${HOME:t}.aihub"
if [[ ! -e "$launch/$service.plist" && -f "$launch/$legacy.plist" ]]; then
  service="$legacy"
fi
for job in "$service.local" "$service.local6" "$service"; do
  if ! /bin/launchctl print "gui/$UID/$job" >/dev/null 2>&1; then
    /bin/launchctl bootstrap "gui/$UID" "$launch/$job.plist"
  fi
done
exec "$root/runtime/bin/python3.12" -I -m aihub.local_mac open

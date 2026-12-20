#!/usr/bin/env bash
# Runs the demo in GitHub Codespaces with a public link. Options are passed on, e.g. --reset
cd "$(dirname "$0")" || exit 1
if [ -z "$CODESPACE_NAME" ]; then
  echo "This script is for GitHub Codespaces. Use 'python run_demo.py' on your own computer."
  exit 1
fi
github_link="https://$CODESPACE_NAME-8100.${GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN:-app.github.dev}"

# A Cloudflare quick tunnel gives a link without GitHub's warning page. It needs no account.
# It keeps running when the demo restarts, so the link stays the same until the codespace stops.
version=2026.12.2
checksum=758796d8fdea3c095a6899865e50a7a80b99d12d63a6e0e881ac14dcb1da51c2
folder="$HOME/.secure-blockchain"
program="$folder/cloudflared-$version"
log="$folder/tunnel.log"
mkdir -p "$folder"

tunnel_link() { grep -o 'https://[a-z0-9]*-[a-z0-9-]*\.trycloudflare\.com' "$log" 2> /dev/null | tail -1; }

if ! pgrep -f "$program tunnel" > /dev/null; then
  rm -f "$log"
  if [ ! -x "$program" ]; then
    curl --silent --fail --location --max-time 90 --output "$program.new" \
      "https://github.com/cloudflare/cloudflared/releases/download/$version/cloudflared-linux-amd64" \
      && echo "$checksum  $program.new" | sha256sum --check --status \
      && chmod +x "$program.new" && mv "$program.new" "$program"
  fi
  if [ -x "$program" ]; then
    nohup setsid "$program" tunnel --no-autoupdate --url http://127.0.0.1:8100 > "$log" 2>&1 < /dev/null &
    for _ in $(seq 30); do
      [ -n "$(tunnel_link)" ] && break
      sleep 1
    done
  fi
fi

link="$(tunnel_link)"
[ -n "$link" ] || echo "The short link is not available, so this run uses GitHub's link."
export SECURE_BLOCKCHAIN_PUBLIC_URL="${link:-$github_link}"
export SECURE_BLOCKCHAIN_TRUST_PROXY=1

# GitHub's own link is the backup. Only the website's port becomes public. The banks stay private.
(
  for _ in $(seq 60); do
    curl --silent --fail http://127.0.0.1:8100/health > /dev/null && break
    sleep 1
  done
  if gh codespace ports visibility 8100:public --codespace "$CODESPACE_NAME" > /dev/null 2>&1; then
    echo "Backup link: $github_link"
  else
    echo "For the backup link, open the Ports tab, right-click port 8100, Port Visibility, Public."
  fi
) &

python run_demo.py --no-browser "$@"

#!/usr/bin/env bash
# Runs the demo in GitHub Codespaces with a public link. Options are passed on, e.g. --reset
cd "$(dirname "$0")" || exit 1
if [ -z "$CODESPACE_NAME" ]; then
  echo "This script is for GitHub Codespaces. Use 'python run_demo.py' on your own computer."
  exit 1
fi
export SECURE_BLOCKCHAIN_PUBLIC_URL="https://$CODESPACE_NAME-8100.${GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN:-app.github.dev}"
export SECURE_BLOCKCHAIN_TRUST_PROXY=1

# Only the dashboard's port becomes public. The banks stay private.
(
  for _ in $(seq 60); do
    curl --silent --fail http://127.0.0.1:8100/health > /dev/null && break
    sleep 1
  done
  if gh codespace ports visibility 8100:public --codespace "$CODESPACE_NAME" > /dev/null 2>&1; then
    echo "The link is public."
  else
    echo "One more step: open the Ports tab, right-click port 8100, Port Visibility, Public."
  fi
) &

python run_demo.py --no-browser "$@"

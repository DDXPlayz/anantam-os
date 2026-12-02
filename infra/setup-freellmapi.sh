#!/usr/bin/env bash
# Installs the FreeLLMAPI pool on the Anantam server (Ubuntu 24.04, ARM), after setup-server.sh.
#   sudo bash infra/setup-freellmapi.sh
# Not yet run on a real server: run it together with Claude the first time, step by step.
set -euo pipefail

ENV_FILE=/etc/anantam/freellmapi.env
DIR=/opt/freellmapi

apt-get update
apt-get install -y docker.io docker-compose-v2 openssl

mkdir -p "$DIR" /etc/anantam
install -m 644 "$(dirname "$0")/freellmapi/docker-compose.yml" "$DIR/docker-compose.yml"

# The key that encrypts provider keys inside the pool. Made here once; losing it means re-adding the keys.
if [ ! -f "$ENV_FILE" ]; then
  (umask 077 && echo "ENCRYPTION_KEY=$(openssl rand -hex 32)" > "$ENV_FILE")
fi
chown root:root "$ENV_FILE"
chmod 600 "$ENV_FILE"

docker compose -f "$DIR/docker-compose.yml" up -d

echo "Pool running on 127.0.0.1:3001 (not reachable from the internet)."
echo "Next, from your PC:  ssh -L 3001:127.0.0.1:3001 <server>   then open http://127.0.0.1:3001"
echo "Create the dashboard account (setup code, if asked:  docker compose -f $DIR/docker-compose.yml logs)."
echo "Add provider keys on its Keys page, then put FREELLMAPI_URL, FREELLMAPI_KEY and FREELLMAPI_PROVIDERS"
echo "into /etc/anantam/aos.env and run: sudo systemctl restart aos"

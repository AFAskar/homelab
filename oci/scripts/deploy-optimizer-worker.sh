#!/usr/bin/env bash
# Run from the admin workstation after the optimizer manifests are synced.
set -euo pipefail
set +x
remote=(ssh -o BatchMode=yes -o ConnectTimeout=8)
k=(kubectl -n cyberpunk-tcg)
image=$("${k[@]}" get ds optimizer-worker -o jsonpath='{.spec.template.spec.containers[0].image}')
[[ $image =~ ^ghcr.io/afaskar/cyberpunk-tcg-lab:sha-[0-9a-f]+$ ]]
target=$("${k[@]}" get svc optimizer -o jsonpath='{.spec.clusterIP}')
[[ $target =~ ^[0-9.]+$ ]]
pos_ip=$("${remote[@]}" pos tailscale ip -4)
[[ $pos_ip =~ ^[0-9.]+$ ]]
forward=$("${remote[@]}" pos sudo -n tailscale serve status --json | jq -er --arg dest "$target:443" '
  .TCP["9444"] | if . == null then "free"
  elif . == {TCPForward: $dest} then "ready"
  else error("Port 9444 already has an incompatible handler") end')
if [[ $forward == free ]]; then
  "${remote[@]}" pos sudo -n tailscale serve --bg --tcp=9444 "tcp://$target:443" >/dev/null
fi

# Only the bearer token and public issuer chain travel over SSH.
"${remote[@]}" thor "sudo -n docker pull $image >/dev/null && nc -zw5 $pos_ip 9444 2>/dev/null"
token=$("${k[@]}" get secret optimizer-auth -o jsonpath='{.data.token}')
ca=$("${k[@]}" get secret optimizer-tls -o jsonpath='{.data.ca\.crt}')
[[ -n $token && -n $ca ]]
printf '%s\n%s\n' "$token" "$ca" | "${remote[@]}" thor 'sudo -n bash -ec '"'"'
  umask 077
  dir=/etc/tcg-optimizer
  install -d -m 0700 "$dir"
  read -r token
  read -r ca
  printf %s "$token" | base64 -d > "$dir/token.new"
  printf %s "$ca" | base64 -d > "$dir/ca.crt.new"
  chown 1000:1000 "$dir/token.new" "$dir/ca.crt.new"
  mv "$dir/token.new" "$dir/token"
  mv "$dir/ca.crt.new" "$dir/ca.crt"
'"'"
"${remote[@]}" thor "sudo -n bash -s -- $image $pos_ip" <<'REMOTE'
set -eu
name=tcg-optimizer-worker
if docker container inspect "$name" >/dev/null 2>&1; then
  case $(docker inspect --format "{{.Config.Image}}" "$name") in
    ghcr.io/afaskar/cyberpunk-tcg-lab:sha-*) docker rm -f "$name" >/dev/null ;;
    *) echo "Unexpected container using $name" >&2; exit 1 ;;
  esac
fi
docker run -d --name "$name" --restart unless-stopped \
  --cpus 3 --cpu-shares 128 --memory 1g --pids-limit 128 \
  --user 1000:1000 --read-only --cap-drop ALL --security-opt no-new-privileges \
  --log-opt max-size=5m --log-opt max-file=2 \
  --add-host "optimizer.cyberpunk-tcg.svc:$2" \
  -v /etc/tcg-optimizer/token:/run/token:ro -v /etc/tcg-optimizer/ca.crt:/run/ca.crt:ro \
  -e NODE_EXTRA_CA_CERTS=/run/ca.crt -e DISTRIBUTED_AUTH_TOKEN_FILE=/run/token \
  -e COORDINATOR_URL=https://optimizer.cyberpunk-tcg.svc:9444 \
  -e WORKER_THREADS=3 -e WORKER_ID=remote-arm64 -e WORKER_NICE=10 \
  "$1" node sim/worker-agent.mjs >/dev/null
REMOTE

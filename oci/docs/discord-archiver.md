# Scheduled Discord-to-Git Archiver

The `discord_archiver` Ansible role configures a daily systemd timer on the OCI ARM64 host to archive a Discord server (all visible channels and threads) into a private Git repository using `DiscordChatExporter.Cli` in Docker.

## Architecture

- **Exporter:** `tyrrrz/discordchatexporter:2.48` (multi-arch `linux/arm64` + `linux/amd64`) running `exportguild --include-threads All --media --reuse-media --utc -f Json`.
- **Markdown renderer:** `/usr/local/bin/discord-json-to-md.py` syncs changed JSON exports (ignoring `exportedAt` churn), filters media attachments at or above `discord_archiver_max_media_mb` (default `50` MiB, keeping files strictly `< 50` MiB) into `media/SKIPPED_LARGE_FILES.json`, renders Obsidian-friendly Markdown under `markdown/`, and builds a top-level `README.md` index.
- **Git authentication:** Repo-scoped SSH deploy key with write access (`/etc/discord-archiver/deploy_key`) and pinned GitHub SSH host keys (`/etc/discord-archiver/known_hosts`).
- **Schedule:** `discord-archiver.timer` runs daily at `03:00 UTC` (with up to `15m` randomized delay and `Persistent=true`).
- **Secrets & recovery:** Encrypted in Git with SOPS at `oci/ansible/discord_archiver/archive.secret.sops.yaml` under `stringData`.

## Deploy or Recover

Decrypt the SOPS secret bundle at deploy time and pass it to the playbook:

```bash
cd oci/ansible
umask 077
tmp_secrets="$(mktemp)"
trap 'rm -f "$tmp_secrets"' EXIT
sops -d discord_archiver/archive.secret.sops.yaml > "$tmp_secrets"
ansible-playbook -i thor, -u ubuntu discord-archiver.yaml \
  -e discord_archiver_hosts=thor \
  -e "@${tmp_secrets}"
```

## Operations

```bash
# Check timer schedule and last run
ssh thor 'systemctl list-timers discord-archiver.timer --no-pager'

# Trigger a manual export immediately
ssh thor 'sudo systemctl start discord-archiver.service'

# Inspect logs
ssh thor 'sudo journalctl -u discord-archiver.service -n 100 --no-pager'
```

## Rotating Credentials

1. Update the encrypted values in `oci/ansible/discord_archiver/archive.secret.sops.yaml` with `sops`.
2. Re-run the `discord-archiver.yaml` playbook to update `/etc/discord-archiver/env` and `/etc/discord-archiver/deploy_key` on the host.
3. Run a manual export (`sudo systemctl start discord-archiver.service`) and verify clean push in the journal.

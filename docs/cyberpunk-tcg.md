# Scheduled deck optimization

Keep the tracker, coordinator and workers on the same release. Update the image
tag in kustomization.yaml between runs and wait for the tracker and worker
rollouts to finish before starting a manual Job.
The coordinator starts with the daily Job. Between runs the Service has no
endpoints and workers log connection retries.

```sh
kubectl -n cyberpunk-tcg get cronjob,jobs,certificate,daemonset
kubectl -n cyberpunk-tcg rollout status daemonset/optimizer-worker
kubectl -n cyberpunk-tcg logs job/<job-name> -c optimizer --tail=20
```

For a manual retry, confirm there is no active optimizer Job and allow a full
12 hours before the next scheduled run. Manual Jobs bypass the schedule's
concurrency guard. Use a unique name for each retry.

```sh
kubectl -n cyberpunk-tcg create job --from=cronjob/cyberpunk-tcg-optimizer <job-name>
```

The Job resumes compatible checkpoints on the tracker volume. If workers cannot
connect during a run, check certificate readiness, the optimizer Service endpoints
and worker logs. After rotating the SOPS token or issuing CA, restart the worker
DaemonSet between runs so the workers reload credentials.

## Standalone worker

Apply the encrypted tailnet policy as described in [OCI operations](../oci/docs/operations.md).
From the admin workstation with the homelab kubeconfig and SSH access to
`pos` and `thor`, run `oci/scripts/deploy-optimizer-worker.sh` between Jobs.
Repeat after a release, token or CA rotation, or a host rebuild. The script
replaces the standalone container using the deployed DaemonSet image.
It copies the worker token and public CA chain over SSH. Keep tracing off.

Tailscale Serve on `pos` forwards TCP 9444 to the optimizer ClusterIP on 443.
TLS terminates at the coordinator. The worker retries while no Job is running.
During a run check `ssh thor 'sudo docker logs --tail 10 tcg-optimizer-worker'`
and the coordinator's authenticated status for completed games from `remote-arm64`.

Before deleting or recreating the Service, remove the forward to prevent
reuse of its ClusterIP. Check `ssh pos 'sudo tailscale serve status'` first.
For a full removal, also revoke the scoped policy grant and its acceptance test.

```sh
ssh thor 'sudo docker rm -f tcg-optimizer-worker'
ssh thor 'sudo rm -f /etc/tcg-optimizer/token /etc/tcg-optimizer/ca.crt'
ssh pos 'sudo tailscale serve --tcp=9444 off'
```

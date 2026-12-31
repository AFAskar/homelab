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

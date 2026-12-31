# Troubleshooting

Start with the state KubeiQ shows, then the logs. Most problems are one of the cases below.

## A Cluster Shows Unreachable or No Access

KubeiQ keeps two facts apart: whether it can connect to a cluster, and how healthy the workloads
in it are. **Settings › Clusters** shows the connection per cluster, with the reason under it.

| State | Meaning |
|-------|---------|
| **Unreachable** | KubeiQ's server cannot open a connection to the cluster's API server. A network problem |
| **No access** | The API server answered, but refused KubeiQ's credentials or denied it read access. A credentials or RBAC problem |

While a cluster is in either state, Watch skips it and keeps its incidents and alerts as they
were: unknown is not treated as healthy.

### Unreachable

The reason names the address and what happened:

| Reason | What to check |
|--------|---------------|
| `... does not answer. It may only be reachable from another network, such as a VPN, a private endpoint or a Docker network (minikube)` | The API server is not reachable from where KubeiQ runs. Private GKE, EKS or AKS endpoints need KubeiQ inside that network, an authorized address, or the [Agent](connect-clusters.md#private-clusters-through-the-agent). For minikube or kind on the same machine, run the connect command there: it links the Docker networks |
| `... refused the connection. Nothing listens there` | Wrong address or port, or the cluster is stopped. A local cluster recreated on a new port needs to be connected again |
| `... does not resolve from KubeiQ` | The API server's host name is not known to the DNS the KubeiQ server uses |
| `The KubeiQ agent for this cluster is not connected ...` | The agent's pod is not running, or the cluster cannot reach KubeiQ. See its log: `kubectl logs -n kubeiq-agent deploy/kubeiq-agent` |
| `Certificate check failed for ...` | The CA in the saved kubeconfig does not match the address. Usual after passing `--server` with an address the certificate does not cover. TLS is always verified; there is no switch to skip it |

Check from the KubeiQ server itself, not from your laptop: the two may be on different networks.

### No Access

| Reason | What to check |
|--------|---------------|
| `Authentication failed. Check the credentials for this cluster` | The token is no longer valid: the `kubeiq` namespace, ServiceAccount or its token Secret was deleted, or the cluster was recreated. Also the result for a kubeconfig saved by 0.3.0 that logged in through a plugin, see [Backup and Upgrade](backup-and-upgrade.md) |
| `Access denied. The user or service account lacks permission` | The read-only role or its binding is missing. Apply `deploy/rbac/kubeiq-readonly.yaml` again |

To repair either one, open **Settings › Clusters**, edit the cluster, choose **Connection**,
then **Test Connection** to see the current state and **Replace Credentials** to get a connect
command for this cluster. The new connection takes the old one's place in its projects.

For clusters added through **Cloud Identity** (GKE, EKS, AKS), choose **Fix**, then **Check
Access**: it shows the exact commands for what is missing.

### The Server Kubeconfig Shows an Error

The API container must be able to read `~/.kube/config` of the installing user. When it cannot,
**Settings › Clusters › Where clusters come from** says so. Run the installer again as the user
who owns the file, so KubeiQ runs with that user's id, or add the cluster with the connect
command instead.

## No CPU or Memory Numbers

Usage comes from metrics-server. KubeiQ shows no numbers rather than zeros when it has none.

1. Check that metrics-server runs: `kubectl top nodes` must answer.
2. Check that KubeiQ may read metrics. The read-only role has a `metrics.k8s.io` rule; a cluster
   connected with an older version needs the role applied again:

   ```bash
   kubectl apply -f https://raw.githubusercontent.com/Ahmedwagdymohy/KubeiQ/main/deploy/rbac/kubeiq-readonly.yaml
   ```

3. Check the switches: **Settings › General › Show resource usage** for the workspace, and
   **Show usage from metrics-server** under **Settings › Clusters › Edit › Usage** for the
   cluster.

A bare kind or minikube cluster has no metrics-server unless you install it. A
HorizontalPodAutoscaler there is reported by Cluster Doctor as getting no metrics, with the
install command.

## Model Errors

| Symptom | Cause and fix |
|---------|---------------|
| **Test Connection** fails | The message is the provider's, shortened. Check the key, the model name and, for Azure, Ollama or a proxy, the **Endpoint** |
| `Today's model budget is used up. An admin can raise it in Settings, AI Model` | The daily token or cost budget is reached, or what is left is too little for this question. It resets at 00:00 UTC. Raise it, or set it to 0 for no limit |
| `Answered by <model>. The model chosen for this did not answer` | The default model stood in. Use **Test** on the chosen connection to see why |
| `Enter the key again...` after changing an endpoint | A saved key is used only for the provider and endpoint it was saved with |
| Usage says **Price not known** | The model is behind a proxy, a custom endpoint or an Azure deployment. KubeiQ does not guess prices |
| An investigation finishes without AI results | No model is active (**In use** at the top of **Settings › AI Model**), the scan had more unclear incidents than **AI investigations per scan**, or the budget is used up. The rule-based result is still there |
| One issue shows a rule-based result while others have AI results | The model's reply for that issue could not be used. The scan keeps the rule-based result for it |
| `A saved secret cannot be decrypted. The encryption key changed` | `KUBEIQ_SECRET_KEY` (or the generated key file) is not the one the key was saved with. Set it back, or save the key again |

See [AI Model](ai-model.md).

## Alerts Are Not Arriving

Work through these in order:

1. **A channel exists and is not paused.** **Settings › Notifications › Channels**. With no
   enabled channel the alert engine does nothing.
2. **Send Test works.** If it fails, the row shows **Last message failed** with the reason.
   `... is an internal address` means the receiver is in a private network: set
   `KUBEIQ_ALLOW_PRIVATE_WEBHOOKS=true`.
3. **The rule is ticked** under **When to Alert**, and for this cluster under
   **Settings › Clusters › Edit › Alerts**.
4. **Watch is on**, for failing-workload alerts: **Scan clusters on a schedule**.
5. **The workload is failing, not degraded,** and has been for longer than the minutes set on
   the rule.
6. **It is not quiet hours.** They are in UTC.
7. **The cluster is in a project and not hidden.** Others are not watched.
8. **The cooldown has passed.** A lasting alert repeats only after **Remind every** minutes.

See [Watch and Alerts](watch-and-alerts.md).

## Forgot the Master Key

The key is on the server, readable by whoever installed KubeiQ.

| Install | How to read it |
|---------|----------------|
| The installer | `grep KUBEIQ_MASTER_KEY ~/kubeiq/backend/.env` |
| Helm | `kubectl -n kubeiq-system exec kubeiq-0 -c backend -- cat /data/.kubeiq-master-key` |
| Docker Compose by hand, key not set in `backend/.env` | `cd <install-dir> && docker compose exec backend cat /data/.kubeiq-master-key` |

To replace it, set a new `KUBEIQ_MASTER_KEY` in `backend/.env` and recreate the API container:

```bash
cd ~/kubeiq && docker compose up -d --force-recreate backend
```

Another admin can also reset any other user's password under **Settings › Users**. The built-in
`admin` has no password other than the master key.

## Too Many Sign-In Attempts

After 5 failed sign-ins for one user name within 5 minutes, KubeiQ answers
`Too many attempts. Try again in a few minutes.` Wait and try again. The count is per user name
and is cleared by restarting the API.

## Two-Factor Codes Do Not Work

- **One person:** their phone's clock is off. Let the phone set its time automatically. Meanwhile a
  backup code works, or an admin selects **Reset Two-Factor** under **Settings › Users**.
- **Everyone:** check the server's clock with `date -u`. It must be within 30 seconds of the real
  time. The other cause is a changed `KUBEIQ_SECRET_KEY`: the log then says `A two-factor secret
  cannot be decrypted`. Set the old key back, or reset two-factor for each person.

`admin` with the master key never needs a code, so you can always get in to fix it.

## Where the Logs Are

```bash
cd ~/kubeiq
docker compose logs -f            # everything
docker compose logs -f backend    # the API: investigations, Watch, alerts, sign-in, migrations
docker compose logs -f proxy      # the proxy: HTTPS certificates, routing
docker compose logs -f postgres   # the database
docker compose ps                 # what is running and healthy
```

- For more detail, set `KUBEIQ_LOG_LEVEL=DEBUG` in `~/kubeiq/backend/.env` and recreate the API
  container. `KUBEIQ_LOG_JSON=true` writes JSON lines.
- `curl http://localhost:3000/healthz` answers when the proxy and the API are up.
- **Settings › About** shows the version, the database, the start time and the state of the
  server kubeconfig. **Copy Diagnostics** copies that summary (versions and counts, no secrets)
  for a bug report.
- **Settings › Activity** shows who did what, including refused changes and failed sign-ins.

## Still Stuck

Open an issue at <https://github.com/Ahmedwagdymohy/KubeiQ/issues> with the output of
**Copy Diagnostics** and the relevant lines of `docker compose logs backend`. Check the lines
for secrets first. For a security problem, do not open an issue: see
[`SECURITY.md`](../../SECURITY.md).

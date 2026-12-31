# Headlamp Plugin

If your team works in [Headlamp](https://headlamp.dev), the KubeiQ plugin shows KubeiQ's
diagnosis there, beside the failing workload. It only reads: it calls KubeiQ with a personal API
token, makes no request to a cluster and never runs a command. It is in the free core, in
[`integrations/headlamp-plugin`](../../integrations/headlamp-plugin/README.md).

## What It Shows

| Where in Headlamp | What |
|-------------------|------|
| The details page of a Pod, Deployment, StatefulSet, DaemonSet, Job or CronJob | A **KubeiQ** section: **Problem**, **Root cause**, **Fix** (a command to copy), **Started**, and **Open in KubeiQ**, which opens Cluster Doctor on that workload. A healthy workload shows `No problem found.` |
| The details page of any other namespaced object (a Service, an Ingress, a Certificate) | The same section, only while KubeiQ has an incident open for it |
| **KubeiQ** in a cluster's sidebar | Every open incident of that cluster |

A pod shows the problem of the workload it belongs to. A problem Watch has not recorded yet is
shown without the fix command, with a link to it.

## Set It Up

1. **Install the plugin.** Unpack the release archive into a folder named `kubeiq` in Headlamp's
   plugin folder, then reload Headlamp. The plugin's
   [README](../../integrations/headlamp-plugin/README.md#install) has the folder for each way of
   running Headlamp.
2. **Let Headlamp's page call KubeiQ.** On the KubeiQ server, add Headlamp's address to
   `KUBEIQ_CORS_ORIGINS` in `~/kubeiq/backend/.env`, keeping what is there, and recreate the API
   container:

   ```bash
   KUBEIQ_CORS_ORIGINS=https://kubeiq.example.com,https://headlamp.example.com
   ```

   ```bash
   cd ~/kubeiq && docker compose up -d --force-recreate backend
   ```

3. **Create a token.** In KubeiQ, as a user who is only a viewer, open **Settings › API Tokens**
   and create one that expires after **30 days**. See [API Tokens and MCP](mcp.md#create-a-token).
4. **Enter the settings.** In Headlamp open **Settings › Plugins › kubeiq**, enter the
   **KubeiQ address** and the **API token**, select **Test**, then **Save**.

## Match the Clusters

A Headlamp cluster is matched to the KubeiQ cluster with the same id, name or original context
name. When the names differ, or two KubeiQ clusters match, choose the cluster under
**Cluster `<name>`** in the plugin's settings. The plugin never guesses.

Headlamp running inside a cluster calls it `main`: choose its KubeiQ cluster by hand.

## Staying Safe

- **The token is kept in the browser.** Headlamp stores plugin settings in the browser's local
  storage, not encrypted, where other Headlamp plugins and anyone using that browser profile can
  read them. Use a token of a viewer with the shortest expiry, never an admin's, and revoke it
  when you stop using the plugin.
- **A token only reads.** It cannot change a cluster, open a terminal or open settings, whatever
  its user may do in the app. It does read what its user may read, logs included.
- **Only a personal token is sent.** The plugin refuses anything that does not start with
  `kiqpat_`, such as the master key.
- **Use HTTPS** for KubeiQ's address.
- **Headlamp's desktop app** sends the origin `null`. KubeiQ answers it only with `null` in
  `KUBEIQ_CORS_ORIGINS`, which admits every page without an address of its own. Such a page still
  needs a token. Prefer a Headlamp served from an address.

## What Can Go Wrong

| The section says | Cause and fix |
|------------------|---------------|
| `Could not reach KubeiQ at ...` | The address is wrong, it redirects, KubeiQ is down, or Headlamp's address is missing from `KUBEIQ_CORS_ORIGINS` |
| `This API token does not work. It may have expired or been revoked` | Create a new token and save it in the plugin's settings |
| `KubeiQ has no cluster named ...` | Choose the cluster in the plugin's settings. A cluster missing from the list is in no project of the token's user |
| `No problem found.` on a failing workload | The rules do not recognise this failure. Investigate the workload in Cluster Doctor |

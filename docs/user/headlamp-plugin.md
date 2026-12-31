# Headlamp Plugin

> **Preview.** The plugin is tested with its own test suite, not yet published or run in every
> Headlamp setup. Tell us what you find.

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
- **Headlamp's desktop app** has no address, so it cannot be named in `KUBEIQ_CORS_ORIGINS`
  (KubeiQ refuses `null` and `*` there and does not start). See
  [Headlamp's Desktop App](#headlamps-desktop-app).

## Headlamp's Desktop App

The desktop app loads its pages from files, so there is no address to allow. Prefer a Headlamp
served from an address. To use the desktop app, set this in `~/kubeiq/backend/.env` on the KubeiQ
server and recreate the API container:

```bash
KUBEIQ_HEADLAMP_DESKTOP=true
```

KubeiQ then answers pages without an address for the four reads the plugin makes, and only when
the request carries an API token and no sign-in cookie. Nothing else is answered: not the rest of
the API, not the terminal, not the MCP endpoint. Any local file or sandboxed frame is such a page,
so one that has got hold of a token can make those four reads with it. It is off by default.

## What Can Go Wrong

| The section says | Cause and fix |
|------------------|---------------|
| `Could not reach KubeiQ at ...` | The address is wrong, it redirects, KubeiQ is down, or Headlamp's address is missing from `KUBEIQ_CORS_ORIGINS` (the desktop app needs `KUBEIQ_HEADLAMP_DESKTOP=true`) |
| `This API token does not work. It may have expired or been revoked` | Create a new token and save it in the plugin's settings |
| `KubeiQ has no cluster named ...` | Choose the cluster in the plugin's settings. A cluster missing from the list is in no project of the token's user |
| `No problem found.` on a failing workload | The rules do not recognise this failure. Investigate the workload in Cluster Doctor |

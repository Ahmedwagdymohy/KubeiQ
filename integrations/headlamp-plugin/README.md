# KubeiQ for Headlamp

> **Preview.** Tested with its own test suite, not yet published or run in every Headlamp setup.

A [Headlamp](https://headlamp.dev) plugin that shows [KubeiQ](../../README.md)'s diagnosis beside
a failing workload: the problem, the root cause, the fix command, when it started, and a link to
the full diagnosis in KubeiQ.

It only reads, and only from KubeiQ. It makes no request to a cluster, adds no Kubernetes
permissions, and never runs a command: a fix is text you can copy.

Licensed under the Apache License 2.0, like the rest of KubeiQ's core. See [`LICENSE`](../../LICENSE).

## What It Shows

| Where in Headlamp | What |
|-------------------|------|
| The details page of a Pod, Deployment, StatefulSet, DaemonSet, Job or CronJob | A **KubeiQ** section under the header. For a failing workload: **Problem**, **Root cause**, **Fix**, **Started** and **Open in KubeiQ**. For a healthy one: `No problem found.` |
| The details page of any other namespaced object, such as a Service, an Ingress or a Certificate | The same section, only while KubeiQ has an incident open for that object. Otherwise nothing |
| **KubeiQ** in a cluster's sidebar | Every incident KubeiQ has open in that cluster, each with a link to KubeiQ |
| **Settings › Plugins › kubeiq** | KubeiQ's address, the API token, and which KubeiQ cluster each Headlamp cluster is |

A pod shows the problem of the workload it belongs to, and says which one.

The section reads the incidents KubeiQ's Watch keeps. When Watch has nothing for the workload, it
asks KubeiQ to look at the namespace right now with the same rules, so a problem that began a
minute ago is shown too. That answer has no fix command yet: the link opens Cluster Doctor, which
has it.

## What You Need

- KubeiQ 0.6.0 or later, reachable from the browser that runs Headlamp.
- A personal API token from KubeiQ (**Settings › API Tokens**).
- Headlamp 0.46.0 or later.
- Headlamp's address in KubeiQ's `KUBEIQ_CORS_ORIGINS`. See [Let Headlamp Call KubeiQ](#let-headlamp-call-kubeiq).

## Install

Until the plugin is in Headlamp's catalog, install it from a release archive. `<plugins>` is
Headlamp's plugin folder: `/headlamp/plugins` in the container image, and on a desktop
`~/.config/Headlamp/plugins` (macOS and Linux) or `%APPDATA%/Headlamp/Config/plugins` (Windows).

```bash
mkdir -p <plugins>/kubeiq
tar -xzf kubeiq-0.1.0.tar.gz --strip-components=1 -C <plugins>/kubeiq
```

The folder must hold `main.js` and `package.json`. Reload Headlamp.

For Headlamp in a cluster, put the two files in the plugin folder of its pod: an init container
that downloads and unpacks the archive into a shared volume, or your own image built on
Headlamp's. Headlamp's Helm chart has `pluginsManager` and `initContainers` for this.

## Settings

Open **Settings › Plugins › kubeiq** in Headlamp.

| Setting | What to enter |
|---------|---------------|
| **KubeiQ address** | Where you open KubeiQ, for example `https://kubeiq.example.com`. Use `https`: over plain `http` the token can be read on the network |
| **API token** | A personal API token. It starts with `kiqpat_`. Anything else, such as the master key, is refused and never sent |
| **Test** | Asks KubeiQ who the token belongs to, and loads KubeiQ's clusters for the lists below |
| **Cluster `<name>`** | The KubeiQ cluster this Headlamp cluster is. **By name** is the default |

Select **Save**.

### Which Cluster Is Which

By name, a Headlamp cluster matches the KubeiQ cluster whose id, name or original context name is
the same. Upper and lower case are ignored only when nothing matches exactly. When two KubeiQ
clusters match, or none does, the plugin shows nothing for that cluster and asks you to choose:
it does not guess, because a diagnosis from the wrong cluster is worse than none.

Headlamp running inside a cluster calls that cluster `main`. Choose its KubeiQ cluster by hand.

### The Token Is Kept in the Browser

Headlamp stores plugin settings in the browser's local storage, not encrypted. Anyone who can use
that browser profile, and any other Headlamp plugin, can read the token. So:

- Create the token as a user who is only a **viewer** of the projects you need. A token already
  only reads (it cannot change a cluster, open a terminal or touch settings), but it reads
  everything its user may read, logs included.
- Pick the shortest expiry, **30 days**, and name it after where it is, for example
  `Headlamp on my laptop`.
- Do not use an admin's token. **Test** warns when you do.
- Revoke it in KubeiQ under **Settings › API Tokens** when you stop using the plugin. Removing the
  plugin does not remove the token from the browser: clear it in the settings first.

## Let Headlamp Call KubeiQ

The plugin runs in the browser and calls KubeiQ from Headlamp's page. KubeiQ answers a page on
another address only when that address is in `KUBEIQ_CORS_ORIGINS`. Add Headlamp's address to
`~/kubeiq/backend/.env` on the KubeiQ server, keeping what is there:

```bash
KUBEIQ_CORS_ORIGINS=https://kubeiq.example.com,https://headlamp.example.com
```

```bash
cd ~/kubeiq && docker compose up -d --force-recreate backend
```

The value is the scheme, host and port of the page, with no path. Without it the section says
`Could not reach KubeiQ`.

**Headlamp's desktop app** loads its pages from files, so it has no address to put in the list
(the browser sends the origin `null`, and KubeiQ refuses `null` and `*` in
`KUBEIQ_CORS_ORIGINS`). A Headlamp served from an address does not need anything more. For the
desktop app, set `KUBEIQ_HEADLAMP_DESKTOP=true` beside it and recreate the API container. KubeiQ
then answers pages without an address for the four reads this plugin makes, only when the request
carries an API token and no sign-in cookie, and for nothing else. Every local file and sandboxed
frame is such a page, so one that holds a token can make those reads. It is off by default.

## What Can Go Wrong

| The section says | Cause and fix |
|------------------|---------------|
| `Add KubeiQ's address and an API token` | Nothing is saved yet, or the saved token is not a personal API token |
| `Could not reach KubeiQ at ...` | The address is wrong, KubeiQ is down, the address redirects, or Headlamp's address is not in `KUBEIQ_CORS_ORIGINS` (the desktop app needs `KUBEIQ_HEADLAMP_DESKTOP=true`) |
| `KubeiQ took too long to answer` | KubeiQ is reading a large namespace. Open the page again |
| `This API token does not work. It may have expired or been revoked` | Create a new token and save it |
| `KubeiQ has no cluster named ...` | Choose the cluster in the settings. If it is not in the list, the token's user has no project with it |
| `More than one cluster in KubeiQ is named like ...` | Choose the cluster in the settings |
| `No problem found.` on a workload that is failing | KubeiQ's rules do not recognise this failure. Open the workload in Cluster Doctor, which can ask a model |

## Develop

```bash
npm install
npm start          # builds on change, into Headlamp's development plugin folder
npm run tsc && npm run lint && npm test && npm run build
```

From the repository root, `make check-headlamp-plugin` runs the same checks. It is not part of
`make check` and does nothing until `npm install` has run here.

| File | What is in it |
|------|---------------|
| `src/api.ts` | The only code that calls KubeiQ: GET requests with the token, no cookies, no redirects |
| `src/mapping.ts` | Cluster matching, the workload a pod belongs to, links into KubeiQ |
| `src/store.ts` | The saved settings and the hooks that load a diagnosis |
| `src/WorkloadSection.tsx`, `src/IncidentsPage.tsx`, `src/SettingsView.tsx` | The three views |

Rules for changes: read-only, GET only; text from KubeiQ is rendered as text, never as HTML; a
fix command is shown, never run; nothing is sent anywhere but the saved KubeiQ address.

## Publish

Headlamp's Plugin Catalog lists plugins from [Artifact Hub](https://artifacthub.io). Nothing is
published yet. To publish version `X.Y.Z`:

1. Set the version in `package.json` and `artifacthub-pkg.yml`, and `createdAt` to today.
2. Build the archive. The command prints its SHA-256 checksum.

   ```bash
   npm ci && npm run tsc && npm run lint && npm test
   npm run build
   npx headlamp-plugin package . /tmp/kubeiq-plugin
   ```

3. Create a GitHub release tagged `headlamp-plugin-X.Y.Z` and upload
   `kubeiq-X.Y.Z.tar.gz`. Headlamp downloads plugins only from GitHub, GitLab and Bitbucket.
4. Put the release's download address and `SHA256:<checksum>` in `artifacthub-pkg.yml`
   (`headlamp/plugin/archive-url`, `headlamp/plugin/archive-checksum`) and merge that to `main`.
5. Once, in Artifact Hub: **Control Panel › Add repository**, kind **Headlamp plugins**, address
   `https://github.com/Ahmedwagdymohy/KubeiQ/integrations/headlamp-plugin`. Then add an
   `artifacthub-repo.yml` next to `artifacthub-pkg.yml` with the repository ID Artifact Hub shows
   and the owner's name and email, so the listing is verified as ours.
6. Artifact Hub lists the plugin after its next scan of the repository. The catalog shows only plugins
   marked official or allow-listed unless the user turns off **Only official plugins**. To be
   shown by default, ask the Headlamp maintainers to allow-list it
   ([plugin-catalog README](https://github.com/headlamp-k8s/plugins/tree/main/plugin-catalog#readme)).

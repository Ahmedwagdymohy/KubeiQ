# Command Line and kubectl Plugin

`kubeiq` asks KubeiQ from a terminal: what is broken, why, and the fix. The same program is a
kubectl plugin, so `kubectl kubeiq diagnose` works too.

It talks to a KubeiQ server. You get the same answer as in the app, with a link to it.

## Install

> The Homebrew tap, the krew entry and the archives appear with the first release that includes the command
> line. Until then, build it with Go: `cd cli && go build -o kubeiq .`

**Homebrew** (macOS and Linux):

```bash
brew install ahmedwagdymohy/tap/kubeiq
```

**krew** (the kubectl plugin):

```bash
kubectl krew install kubeiq
```

**A release archive**, for Linux, macOS and Windows: download it from the
[releases page](https://github.com/Ahmedwagdymohy/KubeiQ/releases), check it against
`checksums.txt`, and put `kubeiq` and `kubectl-kubeiq` on your `PATH`.

## Sign In

Create an API token in KubeiQ under **Settings › API Tokens**. Then:

```bash
kubeiq login --url https://kubeiq.example.com
```

Paste the token when asked. It is checked first and then saved in a file only you can read.

In a pipeline, use the environment instead:

```bash
export KUBEIQ_URL=https://kubeiq.example.com
export KUBEIQ_TOKEN=...   # from your secret store
```

## Diagnose

```bash
kubeiq diagnose                      # everything you may read in the cluster
kubeiq diagnose -n shop              # one namespace
kubeiq diagnose deploy/api -n shop   # one workload
kubectl kubeiq diagnose deploy/api   # the same, as a kubectl plugin
```

```
1 problem found (production, namespace shop)

1. Deployment/shop/api  [critical]
   Root cause: Environment variable DATABASE_URL is missing
   Evidence
     - Log of container app, Pod/shop/api-7f9c-x (app): KeyError: 'DATABASE_URL'
   Fix
     $ kubectl set env deployment/api DATABASE_URL=<database-url> -n shop
   Check
     $ kubectl rollout status deployment/api -n shop --timeout=120s
   Confidence 92% (rules, no AI model)

Open in KubeiQ: https://kubeiq.example.com/doctor?id=...
```

The CLI changes nothing in the cluster. It prints the fix; you run it.

### Which Cluster

- `--cluster <name or id>` picks one. `kubeiq clusters` lists them.
- With one cluster in KubeiQ, that one is used.
- Otherwise the cluster named like your current kubectl context is used. `--context` picks
  another context. Set `KUBEIQ_CLUSTER` to always use the same one.

### In Scripts

| Exit code | Meaning |
|---|---|
| 0 | Nothing is wrong |
| 1 | Problems were found |
| 2 | The scan could not run, part of the cluster could not be read, or the object you named does not exist |

A scan that found nothing but could not read everything is not a clean result: it prints what
it could not read and exits with 2. In JSON, `healthy` is then `false` and `gaps` says why.

`kubeiq diagnose deploy/paymnet` says the Deployment was not found, instead of "no problems".

`-o json` prints the report as JSON and keeps progress lines off. `-q` hides progress in text
output. `--timeout 10m` waits longer.

```bash
kubeiq diagnose -n shop -o json | jq '.diagnoses[].root_cause'
```

## Try KubeiQ on Your Machine

No server yet? `kubeiq local` runs the full KubeiQ on your machine with Docker. It is a
**preview**: it was tested with a stand-in for Docker and has not been started for real.

```bash
kubeiq local            # starts it at http://localhost:3900
kubeiq local password   # the admin password, to sign in to the app
kubeiq diagnose         # uses the local KubeiQ when you are not signed in elsewhere
kubeiq local stop
```

It listens on your machine only and reads your kubeconfig folder read-only. Its data lives in a
Docker volume. `kubeiq local remove --yes` deletes it and its data.

| Option | What it does |
|---|---|
| `--port 3900` | Another port |
| `--version 0.7.0` | Another KubeiQ release |
| `--kubeconfig-dir ~/.kube` | Another folder with your kubeconfig |

A kind or minikube cluster on the same machine is reached through `host.docker.internal`. On
Linux, a cluster on its own Docker network may need linking: see
[Connecting Clusters](connect-clusters.md).

## Settings

| Variable | Use |
|---|---|
| `KUBEIQ_URL`, `KUBEIQ_TOKEN` | The server and token, instead of `login` |
| `KUBEIQ_CLUSTER` | The cluster to use when `--cluster` is not given |
| `KUBEIQ_CA_BUNDLE` | A PEM file, for a server behind a private certificate authority |
| `KUBEIQ_CONFIG_DIR` | Where the login is kept (default: your user config folder) |

## Safety

- The token is saved readable by you only. `kubeiq logout` removes it; revoke it in KubeiQ too.
- The CLI warns when the server address is plain HTTP on another machine.
- It never follows a redirect, so the token cannot be sent to another host.
- A saved login is used only with the server it was saved for. With `KUBEIQ_URL` set to another
  address, set `KUBEIQ_TOKEN` too.
- Text that came out of a cluster is printed without control characters or marks that reorder
  text on screen.
- It never reads credentials from your kubeconfig.

## Not Tried on the Real Thing

`diagnose`, `clusters`, `login` and the kubectl plugin were run against a real KubeiQ and a test
cluster. `kubeiq local` was tested with a stand-in for Docker and has not been started for real.
The Windows builds compile and were not run. The Homebrew tap and the krew entry do not exist
until the project owner publishes them; until then, use a release archive.

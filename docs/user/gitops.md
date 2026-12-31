# GitOps and Git

KubeiQ reads what Argo CD and Flux deliver to your clusters, names the commit behind a change, and
can open a pull request with a fix. It never syncs, merges or pushes to your branches.

## See What Argo CD and Flux Deliver

Open **Cluster Manager › GitOps**. Every Argo CD Application and every Flux Kustomization and
HelmRelease is listed with:

| Column | What it says |
|--------|--------------|
| **Sync** | Whether the cluster holds what Git says: Synced, Out of sync, Syncing, Sync failed, Suspended |
| **Health** | What the tool says about what it delivered: Healthy, Progressing, Degraded, Missing |
| **Revision** | The commit or chart version the cluster holds now |
| **Source** | The repository and the folder in it |
| **Last Sync** | When the tool last applied a revision |

Apps that failed or are degraded come first. Select one to see why, the objects it delivers, the
objects that **differ from Git** (Argo CD reports these), and its last deliveries. KubeiQ shows the
tool's own command to look at a difference and to sync; it runs neither.

An object's page in Cluster Manager and its panel on the Cluster Map show **Delivered by** when a
GitOps app manages it.

**Nothing is listed?**

| You see | Why |
|---------|-----|
| "No GitOps Tool Found" | The cluster has neither Argo CD nor Flux |
| "Cannot Be Read Yet" | The cluster was connected before KubeiQ read GitOps tools. Apply the read-only access again: run the connect command from **Settings › Clusters**, or `kubectl apply -f` the role from [Connect Clusters](connect-clusters.md). It adds read access to Applications, Kustomizations, HelmReleases and Flux sources, nothing else |
| An app is missing | It delivers nothing to the namespaces your projects cover |

KubeiQ reads the apps' own objects in the cluster. It does not sign in to Argo CD and never reads
Helm values or repository credentials.

## The Commit Behind an Incident

When a workload that Git delivers breaks after a rollout, Cluster Doctor says so in **What Changed**:

> Broke 2 minutes after the image went from 1.4.2 to 1.5.0, synced by Argo CD from commit abc1234

The diagnosis also shows **Delivered from Git** with the app, its state and the repository. Two things
follow from it:

- A fix made with `kubectl` lasts only until the next sync. Make the change in the repository.
- A change someone made by hand to an object that Git describes is marked **Made outside Git**.

This needs no AI model and no Git connection. With a connection, you also get the commit's title and
author and the pull request it came in with.

## Connect GitHub or GitLab

Admins only. Open **Settings › Git** and select **Add a Connection**.

1. **Name** it, and choose **GitHub** or **GitLab**.
2. For GitHub Enterprise Server or your own GitLab, enter its host name under **Your Own Server**.
   Leave it empty for github.com or gitlab.com.
3. Paste an **Access Token** (see below). It is stored encrypted and never shown again.
4. Optionally limit the connection under **Only For** to some organisations, groups or repositories.
5. Leave **May open pull requests** off unless you want [fixes as pull requests](#open-a-fix-as-a-pull-request).
6. Save, then select **Test**. It asks the host who the token is.

**Which token**

| Host | To read commits and pull requests | To also open pull requests |
|------|-----------------------------------|----------------------------|
| GitHub | A fine-grained personal access token for only the deploy repositories, with **Contents: Read** and **Pull requests: Read** | The same with **Read and write** for both |
| GitLab | A project or group access token with **read_api** | Scope **api** and the **Developer** role |

Use a token of a bot account or a project token, not your own. KubeiQ sends it only to the host it was
saved for, never follows a redirect with it, and never to a cloud metadata address.

**What KubeiQ reads.** Only repositories that a GitOps app in a connected cluster delivers from, and
there: one commit, the pull requests of that commit, and the recent commits of the app's folder.
Titles are cut to one line and masked like logs before any AI model sees them.

When several connections fit a repository, the narrowest one is used.

## What Can Go Wrong

| Problem | Likely cause |
|---------|--------------|
| "refused the token" | Wrong or expired token, or it was made for another host |
| "does not allow this token to do that" | The token lacks a permission from the table above |
| "has no such repository or file, or the token may not see it" | The token does not cover that repository |
| No commit title on a change | No connection covers the repository, or the app's source uses an address KubeiQ cannot match to a host and path |
| "did not resolve to a public address" | DNS answered for github.com or gitlab.com with a private address. KubeiQ refuses to send a token there |

# GitOps and Git

KubeiQ reads what Argo CD and Flux deliver to your clusters, names the commit behind a change, and
can open a pull request with a fix, and says after each rollout whether the workload stayed healthy. It never syncs, merges or pushes to your branches.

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
GitOps app manages it. When two apps claim the same object, KubeiQ goes by the one in the GitOps
tool's own namespace and says so.

An app outside the cluster's [trusted GitOps namespaces](#trusted-gitops-namespaces), or one that
only a label on the object names, is shown to people who may read the app's own namespace, and
KubeiQ reads no commits and opens no pull requests for it.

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

## Did the Rollout Break Anything?

After every rollout of a Deployment, StatefulSet or DaemonSet, KubeiQ checks whether the workload
stays healthy and gives a verdict. There is nothing to set up: it needs **Watch** to be on
(**Settings › Notifications**, on by default) and works without an AI model.

Open **Cluster Manager › Rollouts**. A workload's own page shows its **Last rollout**.

| Verdict | Meaning |
|---------|---------|
| **Watching** | Not decided yet |
| **Healthy** | Every pod runs the new version and nothing failed for ten minutes |
| **Regressed** | The workload has a problem now that it did not have before the rollout. The reason is shown, with a link to investigate |
| **Could not tell** | KubeiQ says why: the rollout did not finish in 30 minutes, it is paused, a newer rollout replaced it, the cluster could not be read, the workload was failing before and still is, or KubeiQ was not watching when it rolled out |

**Rollouts KubeiQ did not watch.** A rollout that KubeiQ first sees more than two scans after it
happened (ten minutes by default) is shown as **Could not tell**: "KubeiQ was not watching when this
rolled out". This is what you see for the last two hours of rollouts on a cluster you just added,
after Watch was off, or after KubeiQ was down. Nobody is notified and nothing is posted for them.
"Healthy" always means ten minutes that KubeiQ watched itself.

When very many workloads roll out at once (more than 50 between two scans), KubeiQ opens 50 checks
per scan and the rest wait for the next ones. Those are still judged. If KubeiQ restarts while some
wait, the ones older than two scans show "KubeiQ was not watching".

A verdict is sent once. If KubeiQ stops between saving a verdict and sending it, the alert or the
comment is not sent; the verdict is still shown in the list.

Each rollout shows what changed and, for a workload that Git delivers, the commit and pull request.

**Getting told.** In **Settings › Notifications** choose **A rollout made a workload worse** (on for
new installs) and, if you want it, **A rollout finished and the workload stayed healthy**. When the
Git connection has **May open pull requests** on, KubeiQ also posts the verdict as one comment on the
pull request the rollout came from. What the comment repeats from the cluster is quoted and cannot
mention people, link issues or run a bot command.

**How fast.** Verdicts come from Watch's scans, every five minutes by default: a regression shows
after one or two scans, "healthy" after two or three. The verdict is about pods, probes and restarts.
It does not look at latency or error rates.

## Connect GitHub or GitLab

> **Preview.** Git connections, pull requests with a fix and rollout verdicts are tested against a
> stand-in Git host, not yet against GitHub or GitLab themselves. Tell us what you find.

Admins only. Open **Settings › Git** and select **Add a Connection**.

1. **Name** it, and choose **GitHub** or **GitLab**.
2. For GitHub Enterprise Server or your own GitLab, enter its host name under **Your Own Server**.
   Leave it empty for github.com or gitlab.com.
3. Paste an **Access Token** (see below). It is stored encrypted and never shown again.
4. Under **Only For**, list the organisations, groups or repositories the connection is for. On
   GitHub that is an organisation (`acme`) or one repository (`acme/deploy`).
   The other choice under **Repositories**, all the token can see, only reads: it never opens pull
   requests or comments. Prefer the list. With "all", anyone who can create an app in a trusted
   namespace can point it at any repository the token can see and read its commit titles.
5. Under **Clusters That May Use It**, choose the clusters. With none chosen the connection is saved
   and not used. Optionally limit it to workloads in some namespaces under **Only For Namespaces**.
6. Leave **May open pull requests** off unless you want [fixes as pull requests](#open-a-fix-as-a-pull-request).
7. Save, then select **Test**. It asks the host who the token is.

**After an upgrade.** Connections saved before clusters could be chosen show "Not used yet. Choose
the clusters that may use this connection". Edit each one and choose its clusters. A connection that
listed nothing under **Only For** became "all the token can see" and no longer opens pull requests:
list its repositories to allow them again.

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

When several connections fit a repository, the narrowest one is used. If that one only reads, no
pull request is opened with a broader one.

### Trusted GitOps Namespaces

An Argo CD or Flux app names its own repository, and whoever can create one can name any. So KubeiQ
uses a Git connection only for apps in the GitOps tool's own namespaces: `argocd` and `flux-system`.
A Flux app also needs its source (the GitRepository) to be in one of them.

If your tools run elsewhere, or teams keep their own apps in their namespaces, an admin changes the
list per cluster in **Settings › Git › Trusted GitOps Namespaces**. Add a namespace only when
everyone who can create apps or sources in it may see the repositories your connections cover.

**Argo CD projects are not read.** Argo CD limits which repositories an Application may use with
its AppProject (`sourceRepos`). KubeiQ does not read that: for an app in a trusted namespace it goes
by the repository the Application names, within what the Git connection lists. So list only the
deploy repositories under **Only For**, not a whole organisation, when people who can create
Applications should not all see each other's repositories.

## Open a Fix as a Pull Request

For a workload that Argo CD or Flux delivers, the right place for a fix is the repository. When
Cluster Doctor has a fix it can write itself (an image tag, a probe port, a memory or CPU value, a
selector), it offers **Open Pull Request** under the diagnosis.

**Before the first one**, an admin turns on **May open pull requests** on the Git connection, and
its token needs write access (see the table above). The connection has to list the repository or its
organisation, and the cluster.

1. Open the issue in **Cluster Doctor** and select **Open Pull Request** (GitLab: **Open Merge
   Request**).
2. If the fix needs a value only you know, such as the image tag, enter it.
3. Review the change: the repository, the branch, the file, the exact lines, and the title and
   text of the pull request as they will be posted.
4. Select **Open Pull Request**. KubeiQ creates one branch named `kubeiq/fix-<workload>-<id>`, one
   commit and one pull request to the branch the app follows.

The pull request describes the problem, the evidence, what the change affects and who asked for it.
The diagnosis is shown as a quote and log lines as code, so nothing a pod printed can mention
people, close an issue, run a merge bot's command or show a link or an image there.
The title, which is also the commit's message, keeps only letters, digits and plain punctuation:
`nginx@sha256:...` reads "nginx at sha256:..." and `OPS-42` reads "OPS 42" there. The exact values
are in the lines of the change.
Your team reviews and merges it like any other. **KubeiQ never merges, never pushes to an existing
branch and never deletes anything.** The fix reaches the cluster when the pull request is merged and
the GitOps tool syncs.

The issue then shows the pull request and whether it is waiting, merged or closed. KubeiQ asks
the host with a connection that covers the workload's cluster, namespace and repository now: if an
admin removed them from every connection, the pull request keeps showing as waiting. While one is
waiting, a new scan of the same workload shows it and does not offer a second, and KubeiQ refuses
to open a second for that workload until the first is merged or closed. One person can open 10 in
an hour. With two KubeiQ processes behind one address, two people who ask for the same workload
in the same second can each get a pull request: close one.

**Who can do it:** people with the changes role on the workload's namespace (see
[Cluster Changes](cluster-changes.md)). Cluster changes do not have to be on: nothing in the cluster
changes. Every attempt is in the [Activity Log](activity-log.md).

**When KubeiQ declines**

| Message | Why |
|---------|-----|
| "No file under ... defines ..." | The folder holds templates (a Helm chart with unusual values, Jsonnet), or the object is defined elsewhere |
| "... is defined more than once" | Two files define the object. KubeiQ cannot tell which one this cluster uses |
| "... does not hold what the cluster runs" | The file and the cluster differ: someone changed the cluster by hand, or an overlay sets the field |
| "... follows v1.4.0, which is not a branch" | The app is pinned to a tag or a commit, so there is no branch to propose to |
| "Git would hold this value as plain text" | The fix needs a value for an environment variable. Add it by hand, from a Secret |
| "What would be opened changed since you reviewed it" | Someone pushed in between, or the text of the pull request would differ. Review again |
| "... already proposes a fix for ... and is still open" | KubeiQ opened one for this workload that nobody merged or closed yet |
| "That was 10 pull requests in an hour" | The limit per person. Wait before opening another |
| "KubeiQ did not read every file under ..." | The folder holds more than 40 YAML files, or one over 512 KB or that could not be read. The object could be defined a second time in a file KubeiQ did not see |
| "... sets this value through a YAML anchor" | The value is shared with other places of the file through an anchor (`&name`, `*name`, `<<`). Changing it would change them too |
| "... repeats its content through YAML aliases" | The file's aliases expand to more than KubeiQ reads. It is not opened |
| "... took too long" | Reading the repository and writing the change has a time limit of 30 seconds. Try again |
| "... follows a revision that is not a branch name KubeiQ can use" | The app's revision holds `..`, spaces or other characters KubeiQ does not send to the host |

## What Can Go Wrong

| Problem | Likely cause |
|---------|--------------|
| "refused the token" | Wrong or expired token, or it was made for another host |
| "does not allow this token to do that" | The token lacks a permission from the table above |
| "has no such repository or file, or the token may not see it" | The token does not cover that repository |
| No commit title on a change | No connection lists the repository and this cluster, the app is not in a [trusted GitOps namespace](#trusted-gitops-namespaces), or the app's source uses an address KubeiQ cannot match to a host and path |
| "Not used yet" on a connection | It lists no cluster. Edit it and choose the clusters |
| "No Git connection covers ..." though one exists | The connection does not list this cluster, this namespace, or this repository. A GitHub connection only covers addresses of the form `owner/name` |
| A pull request stays "waiting" after it was merged | No connection lists its cluster, namespace and repository any more, so KubeiQ does not ask the host |
| "On GitHub, list an organisation ..." | **Only For** holds a path longer than `owner/name` |
| "That was many requests in a row" | Recent commits were asked for more than 30 times in a minute. Wait a minute |
| "did not resolve to a public address" | DNS answered for github.com or gitlab.com with a private address. KubeiQ refuses to send a token there |

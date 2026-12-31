# Watch and Alerts

Watch scans your clusters on a schedule with the same engine as Cluster Doctor and keeps what it
finds as incidents. Alerts send those incidents, and a few cluster-level conditions, to the
channels you choose. Both are set up under **Settings › Notifications** (admins only) and both
are in the free core.

## Watch

Watch is on after install. It needs no AI model.

| Setting | What it does | Default |
|---------|--------------|---------|
| **Scan clusters on a schedule** | Turns Watch on or off | On |
| **Scan every** | Minutes between scans of each cluster: 1, 2, 5, 10, 15 or 30 minutes, or 1 hour | 5 minutes |
| **Let the AI model look at new incidents the rules cannot explain** | The model opt-in, see below | Off |

A change is saved at once and applies within about 30 seconds. The card shows **Last scan** with
the time of the latest one.

Watch scans every cluster that is in a project and not hidden. A cluster KubeiQ cannot reach or
read is skipped: its incidents stay as they are, because unknown is not the same as healthy.

To stop the loop on a server whatever Settings say, set `KUBEIQ_WATCH=false` in
`~/kubeiq/backend/.env` and recreate the API container.

### Incidents and Their Life

An incident is one failing workload with its root cause and, when the rules have one, the fix
command.

| State | When |
|-------|------|
| Open | A scan finds a problem on a workload that has no open incident. The time is kept as "since" |
| Still open | Later scans find it again. The root cause is updated when the problem changes |
| Resolved | A scan that could read pods and workloads no longer finds it |
| Came back | The same problem on the same workload opens again within 7 days of being resolved. The incident says **Second time in 7 days**, **Third time in 7 days** and so on |

Resolved incidents are kept for 30 days. Incidents of a cluster that was removed, hidden or taken
out of every project are dropped.

**Overview** shows open incidents under **Needs Attention** with since when, and the ones
resolved in the last 24 hours under **Resolved Recently**.

### What Changed

When something changed in the day before an incident started, the incident says so: in Cluster
Doctor as **What Changed** on the diagnosis, on **Overview** under **Needs Attention** and
**Resolved Recently**.

| Change | What you see |
|--------|--------------|
| Rollout | The fields that differ between the two versions: image, environment, resources, probes, volumes |
| Restart | That the workload was restarted, when nothing else changed with it |
| ConfigMap | The keys that changed. KubeiQ does not store or show their values |
| Scale | The replicas before and after. Moves made by an autoscaler are left out |
| Node | A node that joined, left or was cordoned |

Each one shows how long before the incident it happened, the KubeiQ user who made it (or the tool,
such as kubectl or Helm) and, when there is a way back, the commands under **Undo This Change**.

- **Broke 4 minutes after ...** appears only when the timing is known, the failing pods run or read
  what changed, that kind of change can cause this problem and the workload was healthy before. It is
  a fact about time, not proof of the cause. Without all of that, the change is only listed.
- When nothing is found, nothing is shown.
- **Values that may be secret are never stored or shown**: they read "changed, value hidden".
- You see only the changes in namespaces you may read. Node changes need access to the whole cluster.

The first scan already works, from what the cluster remembers (earlier versions of a workload, the
time of the last edit). Watch adds a journal of its own from then on, which also knows which
ConfigMap keys changed, earlier replica counts and nodes that are gone. The journal is kept for 14
days; set `KUBEIQ_CHANGE_JOURNAL_DAYS` in `~/kubeiq/backend/.env` to change that. `0` turns the
journal off and deletes it.

For StatefulSets and DaemonSets, clusters connected before this version need the read-only role
applied again: see [The Read-Only Role](connect-clusters.md#the-read-only-role).

### Team Memory

When an incident is resolved, KubeiQ keeps how it ended. The next time the same problem appears on the
same workload, the diagnosis in Cluster Doctor and the incident on **Overview** open with one sentence,
for example:

> Seen 3 times before. Last fixed on 12 Nov by raising the memory limit to 512Mi

Open it for each earlier time: what was changed, when, by whom when it was done in KubeiQ, and the
note somebody left. The same sentence is in alerts, in [incident reports](incident-reports.md) and in
the [MCP tools](mcp.md).

| It says | When |
|---------|------|
| **Fixed by ...** | One change can be singled out: it can cure this problem, the healthy pods run or read it, and the problem was gone soon after |
| **Resolved after ...** | Things changed before it was over, and none can be singled out |
| **Ended when ...** | The workload was removed or scaled to 0. Nothing was fixed |
| **Resolved with no change that explains it** | No change was seen. The fix may have been outside the cluster |

- **It is a hint, not proof.** Check that the cause is the same. The confidence does not change.
- A problem that comes back within the hour was not fixed: the claim is taken back.
- **Elsewhere, ...** is a weaker hint: the same problem on a workload of the same name in another
  namespace or cluster.
- **You see only what you may read.** Earlier times in other namespaces are not counted or mentioned,
  and a fix made outside your namespaces is left out.

**Add a note.** Editors of the namespace, people whose
[custom role](users-and-projects.md#custom-roles) allows notes, and admins can select **Add Note** on
an earlier time, or under **Resolved Recently** right after it is over, and write down what helped in
up to 500 characters.
Everyone who may read the namespace sees it, and it is sent to the AI model as a hint. What looks like
a secret is masked, but leave passwords and keys out.

**How long it is kept** is under **Settings › Team Memory**: one year by default. A shorter period
deletes older ones at once, and **Off** deletes everything. Removing a cluster deletes what was
remembered about it. Team Memory needs Watch.

### Rule Candidates

**Settings › Team Memory** also lists what the AI model concluded in at least 3 separate incidents of
the same problem. Such a problem may deserve a rule, which would find it at once and without a model.
Open **What Supports It** to judge it, **Copy as Markdown** to propose it, for example as a GitHub
issue, or **Dismiss** it. Nothing becomes a rule by itself. Read the text before you share it: it holds
names from your cluster.

### The Model Opt-In

Scans run all day, so the model is off for Watch even when one is configured. When you turn it
on, the model looks once at each new incident the rules cannot explain, never again on later
scans of the same incident, and only within the daily budget set under
**Settings › AI Model**. When the budget is used up, Watch continues with rules only. Set a
budget before turning this on. See [AI Model](ai-model.md).

The switch needs a configured model; without one the card says so.

## Channels

Alerts go nowhere until you add a channel.

1. Under **Channels**, select **Add Channel**.
2. Pick the type, give it a **Name** and fill in its fields:

   | Type | Fields |
   |------|--------|
   | Slack | **Incoming webhook URL** |
   | Microsoft Teams | **Workflow webhook URL** |
   | Discord | **Webhook URL** |
   | Telegram | **Bot token**, **Chat ID** |
   | Webhook | **URL**, optional **Signing secret** |
   | Email | **SMTP server**, **Port** (587 uses STARTTLS, 465 TLS), **Username**, **Password**, **From**, **To** (several addresses separated by commas) |

3. Select **Add Channel**, then **Send Test** on its row.

Each channel has **Send Test**, **Pause** or **Resume**, **Edit** and **Remove**. URLs, tokens
and passwords are stored encrypted and never shown again; the form shows **Configured**. When a
message cannot be delivered, the row shows **Last message failed** with the reason.

### Webhooks

A webhook receives a JSON body with `key`, `rule`, `cluster_id`, `cluster`, `title`, `text`,
`link` and `resolved`, and with [AI sentences](#ai-sentences) `ai_summary`, `ai_model` and
`ai_fell_back`. With a signing secret, each request carries
`X-KubeiQ-Signature: sha256=<HMAC-SHA256 of the body>`.

Channel addresses must be public:

- Loopback, link-local (cloud metadata) and other reserved addresses are always refused.
- Private network addresses (`10.x`, `192.168.x` and so on) are refused unless you set
  `KUBEIQ_ALLOW_PRIVATE_WEBHOOKS=true` in `~/kubeiq/backend/.env` and recreate the API
  container.
- Redirects are not followed. Use the final address.

## When to Alert

Tick the rules you want under **When to Alert**, then **Save**.

| Rule | Detail | On by default |
|------|--------|---------------|
| A cluster becomes unreachable, and when it is back | | Yes |
| KubeiQ loses read access to a cluster | | Yes |
| A workload keeps failing: the root cause, the fix, and when it is back | Comes from Watch. Set **for longer than** N **minutes** (default 5), so a rollout that settles says nothing. Only failing workloads alert, not degraded ones | Yes |
| A node is NotReady | | Yes |
| Cluster Doctor finds a critical issue | Sent when an investigation someone started finishes with a critical finding | Yes |
| A warning event with one of the chosen reasons | Type the reasons, for example `OOMKilling, FailedMount, Evicted` | No |
| The plan's user, project or cluster limit is reached | Sent once | No |
| An alert from another tool was diagnosed (Alert Intake) | The root cause and the fix for an alert from Alertmanager, PagerDuty or Opsgenie, once per workload and cooldown. Not sent when a failing-workload alert already was. See [Alert Intake](alert-intake.md) | No |
| A security scan finds something new and critical | One message per scan with the counts and the first few. If you saved these rules before this one existed, tick it yourself. See [Cluster Security](cluster-security.md#see-what-is-new) | Yes |
| Falco reports something critical at runtime (Alert Intake) | One message per alert and cooldown, at most 10 an hour. See [Falco](alert-intake.md#falco) | No |
| Once a week, the five security fixes that close the most, per cluster | One message for each cluster. Choose the day and hour in [Cluster Security](cluster-security.md#get-it-once-a-week) | No |

The engine looks at every cluster once a minute (`KUBEIQ_ALERT_SECONDS`, `0` turns alerts off).
It does nothing while no channel is enabled.

### Cooldown and Quiet Hours

- **Remind every** N **minutes while it lasts** is the cooldown (default 60, minimum 5). An
  alert is sent when it starts, again after each cooldown while it is still on, and once more
  when it is resolved.
- **Quiet from** ... **to** ... sets quiet hours, in UTC. Nothing is sent during them. An alert
  that started in quiet hours and is still on goes out when they end. A resolution that happens
  during quiet hours is not sent afterwards.
- Warning-event alerts, critical investigation findings and the plan limit have no "resolved"
  message.

Alert state is saved, so a restart neither repeats alerts nor loses a pending "resolved". While
a cluster is unreachable, its workload alerts are kept open instead of being marked resolved.

## Alerts per Cluster

By default every cluster sends every enabled rule to every channel. To change that for one
cluster, open **Settings › Clusters**, edit the cluster and choose **Alerts**: tick the channels
under **Send to** and the rules under **For**, then **Save Alerts**.

## What an Alert Contains

A failing workload:

```text
Deployment payment in shop is failing on prod: CrashLoopBackOff
Environment variable DATABASE_URL is missing
Fix: kubectl set env deployment/payment DATABASE_URL=<database-url> -c app -n shop
Failing since 09:14 UTC. Third time in 7 days
```

The first line is the title; then the root cause, the first fix command when there is one, since
when, and how often it came back. When it recovers:

```text
Resolved: Deployment payment in shop is failing on prod: CrashLoopBackOff
It is back to normal.
```

### AI Sentences

**Add one AI sentence that says what an alert means** under **When to Alert** is off by default.
When it is on, a new alert ends with one line such as:

```text
AI: New orders cannot be paid until the payment pods start again
```

- It is written by the model chosen for **Simple work** in [AI Model](ai-model.md), within the daily
  budget. When the default model stood in, its name is in the line.
- An alert never waits long for it. After 8 seconds, or when the model fails, the budget is used up
  or the answer is not usable, the alert goes out as usual, without the line. At most five alerts in
  one round get one.
- What is sent to the model is the alert's own text, masked like everything else. A sentence with a
  link, a command or a mention is left out, because log text could have put it there.
- A reminder repeats the same sentence. "Resolved" messages have none.

A model can be wrong. The root cause and the fix above the line come from what KubeiQ saw.

Alerts carry a link back to KubeiQ (the issue in Cluster Doctor, the node in Cluster Manager,
the cluster in Settings) only when KubeiQ knows its own address. Set `KUBEIQ_APP_URL` in
`~/kubeiq/backend/.env` to the address people open, for example `https://kubeiq.example.com`.
In Slack the link is an **Open in KubeiQ** button.

## What Can Go Wrong

| Symptom | Cause and fix |
|---------|---------------|
| No alerts at all | No channel, or every channel paused. Add one and use **Send Test** |
| **Send Test** fails with `... is an internal address` | The receiver is inside your network. Set `KUBEIQ_ALLOW_PRIVATE_WEBHOOKS=true` |
| `The address redirects elsewhere. Use the final address` | Replace the URL with the one it redirects to |
| A failing workload did not alert | It has failed for less than the **for longer than** minutes, it is degraded rather than failing, the rule is off for that cluster, or it is quiet hours |
| No "workload keeps failing" alerts on any cluster | Watch is off. Turn on **Scan clusters on a schedule** |
| Alerts have no link | `KUBEIQ_APP_URL` is not set |

More in [Troubleshooting](troubleshooting.md).

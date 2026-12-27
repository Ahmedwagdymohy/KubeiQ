# Incident Reports

A finished investigation in **Cluster Doctor** can leave the app as a short Slack message, a
Markdown post-mortem, a PDF or a public link. Reports are in the free core and need no AI model.

## Share an Investigation or One Issue

- **Share**, beside **Re-run**, covers the whole investigation.
- **Share this issue**, at the end of an open issue, covers that issue alone.

| Choice | What you get |
|--------|--------------|
| **Copy for Slack** | What broke, since when, the root cause, the fix command and a link. A whole investigation lists its first five issues |
| **Copy as Markdown** | The post-mortem described below, for a wiki, an issue or a pull request |
| **Download Markdown** | The same text as a `.md` file |
| **Print or Save as PDF** | The same report on paper. Choose **Save as PDF** in the browser's print window. Printing the page with the browser's own command gives the whole investigation |
| **Create Public Link** | A web page with a cleaned copy, for people without an account. See [below](#public-links). Only when an admin allows it |

Slack may show the asterisks and backticks of a pasted message as typed. Use Slack's **Apply
formatting** on it, or turn on **Format messages with markup** in Slack's preferences.

## Public Links

A public link opens one report without signing in. Links are off until an admin turns on **Public
links** in **Settings › Shared Links**.

1. Open **Share** and choose **Create Public Link**.
2. Choose when it expires: 1, 7 or 30 days.
3. **Create Link**, and copy it. It is shown once.
4. **Open the Link** and read the page before you send it.

Everybody who can read an investigation can share it. People who open the link see a copy made at that
moment. It does not change when the cluster does or when your team adds a note.

| Left out | Stays in |
|----------|----------|
| Commands and checks | The fix in words |
| Team Memory: notes, names, how it ended before | Root causes, explanations, evidence, the timeline |
| IP addresses, email addresses, user names in permission errors | Log lines and event messages |
| The address of the cluster and of KubeiQ, the cloud account in a cluster's name | Names of the cluster, namespaces, workloads and images |
| Issues in namespaces you cannot see | |

A link stops working when:

- it expires, or you or an admin choose **Revoke** in **Settings › Shared Links** or in the same dialog
- the person who made it can no longer read the investigation, is removed, or has their password reset
- the cluster is removed from KubeiQ
- an admin turns public links off. This ends all of them for good, also when links are allowed again

Whoever opens such a link reads **This Link Does Not Work**, without a reason. **Activity** records who
made and revoked links. People need to reach your KubeiQ to open one: a KubeiQ on `localhost` or inside
a private network opens only from there.

## What a Report Contains

- The cluster, the scope, the time of the scan, what was checked and what KubeiQ could not read
- A summary, and a timeline: when each problem was first seen, when Cluster Doctor scanned, when it
  was resolved
- For each issue: the root cause, how it ended the last time when [Team
  Memory](watch-and-alerts.md#team-memory) knows, with the note on it, the evidence behind it, the fix, how to check that it worked, the
  impact and the affected resources

All times are in UTC. First seen and resolved come from [Watch](watch-and-alerts.md). When Watch is
off, was not running at the time, or the incident is more than 30 days old, the report says it has no
record. A report is written when you open the menu, so an issue resolved after the scan shows that.

The link back to KubeiQ appears only when KubeiQ knows its own address: set `KUBEIQ_APP_URL` in
`~/kubeiq/backend/.env`, for example `https://kubeiq.example.com`. People need an account to open it.

## What Is Safe to Share

- A report holds what you can already see in the investigation, nothing more.
- Secrets are masked as they are in the app. Names, log lines and event messages stay in: read a
  report before you send it outside your team.
- Text from the cluster cannot become a mention, a link or formatting. For Slack, characters such as
  `<`, `>` and `*` in names and messages are swapped for ones that look the same, and web addresses
  are written as code. Commands are left as they are, so they can be copied and run.

## What Can Go Wrong

| Symptom | Cause and fix |
|---------|---------------|
| **Copying needs HTTPS or localhost** | Browsers block copying on plain HTTP. Use **Download Markdown**, or [set up HTTPS](install.md) |
| No **Create Public Link** in the menu | Public links are off. An admin can allow them in **Settings › Shared Links** |
| **Too many requests** on a public link | More than 60 openings in a minute from one address. Try again in a minute |
| No **Share** button | The investigation is still running, or it failed and has no result |
| The PDF has the page address and date in its margins | Turn off **Headers and footers** in the print window |

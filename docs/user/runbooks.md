# Runbooks

A runbook is your team's own steps for a kind of problem: what to check first, how you fix it here,
who to tell. KubeiQ shows a runbook beside every diagnosis it fits, under **Your team's runbook**.

Runbooks work with no AI model. When a model is configured, Cluster Doctor also gives it the runbook
as guidance.

## Add a Runbook

Admins add runbooks in **Settings → Runbooks**.

1. Choose **Add a Runbook** and give it a title.
2. Under **Show it for**, choose what it belongs to:
   - **A kind of problem**: the name reports use, in one word, such as `CrashLoopBackOff`,
     `OOMKilled` or `FailedScheduling`. The field suggests common names; any name works, also the
     ones your [detector packs](../detector-packs.md) add. Letter case does not matter.
   - **An alert label**: a label of the alert that starts the investigation, as `name=value`, such
     as `alertname=HighLatency` or `team=payments`. This needs
     [Alert Intake](alert-intake.md).
3. Write the steps in Markdown. **Preview** shows them as readers will see them.
4. **Save**.

The runbook shows from then on, also on reports made before it was written. Removing it removes it
from every report.

Everyone who is signed in can read every runbook, so do not put passwords or tokens in one.

## What Markdown Works

Headings, paragraphs, numbered and bulleted lists, **bold**, `code`, fenced code blocks and links.
A fenced block of `kubectl` or `helm` commands gets a copy button.

A link opens only an `https://` or `http://` address or a page of KubeiQ. HTML in a runbook is shown
as text and never used.

## Where It Shows

- In Cluster Doctor, when you open an issue: **Your team's runbook**, above **How to Fix**
- A runbook for an alert label shows on every issue of the investigation that alert started

Up to three runbooks show beside one issue. A problem can have several; the ones for the kind of
problem come first, then the ones for alert labels.

Runbooks are not part of a public link to a report.

## What the AI Model Does With It

When a model investigates an issue, it gets up to two fitting runbooks, with secrets masked like the
rest of what it is sent, and at most 4,000 characters of each. It is told to use them as a guide to
what to check, to say when a runbook shaped its answer, and to trust what it sees in the cluster
over what the runbook says.

A runbook cannot make KubeiQ do anything. The model has read-only tools, whatever a runbook asks
for. A step such as "restart the deployment" is for the person reading it.

## Limits

- 200 runbooks
- 20,000 characters in one runbook

## Troubleshooting

| What you see | What to do |
|--------------|------------|
| A runbook does not show on a report | Check the name under **Show it for**. It must be the kind of problem as the report's title names it after the workload, for example `payment: CrashLoopBackOff`. A cause that only a model found has the name of the rule that started it |
| A runbook for an alert label does not show | The investigation must have been started by an alert with exactly that label and value. Open **Settings → Alert Intake**, then the source's alerts, to see the labels KubeiQ received |
| "There are 200 runbooks already" | Remove one first |

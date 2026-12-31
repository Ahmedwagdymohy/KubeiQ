# Moving from Opsgenie

Atlassian stops Opsgenie on 5 April 2027. If Opsgenie sends your alerts to KubeiQ today, this page shows
how to keep them arriving from the tool you move to. Nothing in KubeiQ has to be set up again: your
clusters, mappings and past alerts stay.

## What Changes and What Does Not

| | |
|---|---|
| Your Opsgenie source in KubeiQ | Keeps working until Opsgenie stops sending. Leave it in place while you move |
| The new tool | Gets a source of its own, with its own secret. Both can run side by side |
| Two tools reporting one problem | One investigation. KubeiQ [groups them](alert-intake.md#a-storm-is-one-investigation), so running both for a while costs nothing extra |
| Mappings and rules | Are per source. Copy the ones you need to the new source |

## Pick Your Path

| You are moving to | Source to add in KubeiQ | What carries over |
|---|---|---|
| Jira Service Management | **Jira Service Management** | Everything. It sends what Opsgenie sent, so the same details, tags and rules work |
| incident.io | **incident.io** | Titles and text. Put the namespace and workload in custom fields, or as `namespace=shop deployment=payment` in the summary |
| Rootly | **Rootly** | Titles and text. Put the namespace and workload in the incident's labels |
| PagerDuty | **PagerDuty** | Titles and the service. Add a rule per service |
| Better Stack | **Better Stack** | The monitor's name. Add a rule per monitor |
| Straight from the source | **Alertmanager** or **Grafana Alerting** | The alert's own labels, which is the most exact. KubeiQ then needs no on-call tool in between |

If your alerts start in Prometheus or Grafana, the last row is the shortest path: the labels name the
namespace and the workload already, and nothing is lost on the way through an incident tool.

## Steps

1. In KubeiQ open **Settings › Alert Intake**, select **Add Source** and pick the new tool. Choose the
   same clusters and namespaces as on the Opsgenie source.
2. Follow **Setup** on the new source. Each tool's steps are in [Alert Intake](alert-intake.md#add-a-source).
3. Open **Edit** on the Opsgenie source, note its label names and rules, and add the ones that apply to
   the new source.
4. Send a test alert from the new tool. It shows on the source under **Alerts**, with its labels. If it
   says a label is missing, adjust the mapping there.
5. Keep both sources until the new one has shown a real alert with a diagnosis. Then select **Remove** on
   the Opsgenie source.

## Jira Service Management, Step by Step

This is the move Atlassian makes for you, so it is the most common one.

1. In KubeiQ add a source of the kind **Jira Service Management**.
2. In Jira Service Management open your team's **Operations › Integrations**, add a **Webhook**
   integration, and paste the URL from **Setup**.
3. Add a custom header `Authorization` with the value from **Setup**.
4. Turn on sending the alert's description and details. Send the actions for an alert that is created and
   closed.
5. If Atlassian migrated your Opsgenie webhook integration for you, it still points at the old source's
   URL and secret, and keeps working. You may leave it as it is.

## Not Tried on the Real Thing

The formats were written from each vendor's published documentation and checked with recorded sample
deliveries, not against live accounts of incident.io, Rootly, Jira Service Management, Better Stack or
Grafana Cloud. If a delivery is refused, the source in KubeiQ shows why, and the
[verified environments](verified-environments.md) page says which tools have been tried for real.

# ADR 0091: The App Looks and Works Like a Cloud Console

Status: Accepted. Replaces the "Sheet" look of the app. Date: 2027-01-01

## Context

The app had grown to six products and several insight pages behind a flat list of product names, in a framed
white sheet with thin type. Trying it on a test cluster, the founder found the text too light at normal zoom
and the look not professional enough. Of several designs drawn for comparison, the one in the manner of the
Azure portal was chosen.

## Decision

- A teal bar with search, a grey menu, a breadcrumb, and flat pages: title, command bar, Essentials, tables.
- The menu is grouped by task (Diagnose, Resources, Optimize, All Clusters), not by product. Product names and
  addresses stay: Cluster Security is "Security" in the menu and still `/security`.
- Workloads, Services and Storage are pages of their own, on top of Cluster Manager's lists.
- Open Sans, one weight step heavier than usual, without font smoothing.
- Healthy is green. The accent is for things to click, so the two no longer share a colour.
- Our own logo, icons and components. Nothing is taken from Microsoft's products.

## Consequences

- People who know a cloud console find their way without learning ours.
- The app and the website no longer share type and colours, only the logo and the voice.
- Saved pins, layouts, column choices and links keep working.

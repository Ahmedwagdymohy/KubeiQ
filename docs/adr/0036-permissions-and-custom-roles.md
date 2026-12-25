# 0036 — Permissions as verbs, and custom roles

- **Status:** Accepted
- **Date:** 2026-12-25
- **Extends:** ADR 0008 (projects), 0009 (cluster changes), 0018 (API tokens), 0020 (licenses), 0031 (company sign-in)

## Context
A project member was a viewer or an editor. Teams want people in between: someone who may restart but
not open a terminal, or read workloads but not logs. The checks said only `read` or `edit`, so there
was nothing to choose from.

## Decision

### Permissions
1. **Access is decided by named permissions**, checked where `read` and `edit` were checked before
   (`auth/access.py`, `auth/deps.py`). There are 14, one for each thing the app lets people do:

   | Permission | Opens | Comes with |
   |---|---|---|
   | `read` | clusters, objects, events, the map, workload health, security results | |
   | `logs` | container logs, and health reasons that quote them | `read` |
   | `investigate` | Cluster Doctor, incidents, alerts, reports, public links, Team Memory, the assistant, log analysis, security scans and AI fixes | `logs` |
   | `notes` | writing in Team Memory | `investigate` |
   | `fix` | Apply Fix and its undo | `investigate` |
   | `edit` | creating and editing from YAML | `scale`, `restart`, `jobs` |
   | `scale`, `restart`, `jobs`, `delete` | that action | `read` |
   | `cordon`, `drain` | that action, on nodes, so only with the whole cluster | `read`; `drain` also `cordon` |
   | `files` | listing and downloading container files | `read` |
   | `exec` | the terminal | `files` |

2. **A permission comes with what it gives anyway.** Investigations quote logs, YAML sets replicas, a
   terminal prints any file. A role that hid this would promise a limit that is not there.
3. **Viewer** is `read`, `logs`, `investigate`. **Editor** is all of them. **Admin** is all of them
   everywhere. They are fixed in code and do exactly what they did before.
4. **No permission is about KubeiQ itself.** Users, projects, roles, settings and the license are for
   admins, so no role can raise itself.
5. **No permission skips ADR 0009.** The admin switch, the typed name of a production cluster and the
   audit record hold for every role.
6. **API tokens and MCP** keep to `read`, `logs` and `investigate`, and to what their owner has.

### Roles
7. **A custom role is a name and a list of permissions** (table `roles`, migration 0032). Its id goes
   where "viewer" or "editor" goes. Ids are never used again.
8. **Core says what a role gives; `ee/` makes, changes and deletes roles** (license feature
   `custom-roles`, Pro and Enterprise). So one place decides access, in every plan.
9. **Roles add up, each inside its own scope.** By hand, through groups, in several projects over the
   same cluster: a permission counts only in the namespaces of the project it came from.
10. **Company groups can give custom roles.** `group_memberships` can hold several roles per project,
    because two roles are not always one more than the other.
11. **Unknown is nothing.** A role that does not exist, a permission this version does not know, and
    one stored without what it comes with all give nothing. Downgrading the database removes custom
    memberships: older versions would take them for viewers.
12. **A change counts from the next request**, also in open sessions. A terminal or stream that is
    already open runs on, as with every other change of access.
13. **A role in use cannot be deleted.** The answer names the projects and the group settings.
14. **Activity** records who made, changed (which permissions came and went) and deleted a role, and
    who got which role in a project.

### When the license ends, or `ee/` is gone
15. **People keep the role they have**, no more and no less. Falling back to Viewer would give some
    people logs they were denied, and nothing at all would lock out people who are on call.
16. **Nobody gets a custom role anew**: no new roles, no changed roles, no more members or group rules
    with one. Moving people to Viewer or Editor always works, and so does deleting an unused role
    while `ee/` is there.

## Consequences
- A new route picks a permission. `tests/test_permissions.py` fails for a permission without a route
  that works with it alone and is refused with everything else.
- `edit` is broad. YAML can start a container of any kind, so it is close to `exec`; Settings says so.
- Editing a Node as YAML also needs `drain`, which it can stand in for.
- Two gaps were found and closed on the way. An editor limited to a namespace could drain a node, or
  apply a cluster-wide object such as a ClusterRoleBinding, by naming their namespace in the request.
- People without `logs` get health and map reasons worked out without logs, so some are less exact.

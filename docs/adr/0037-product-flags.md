# 0037 — Turning products on and off

- **Status:** Accepted
- **Date:** 2026-12-25
- **Extends:** ADR 0006 (one platform, products are modules)

## Context
ADR 0006 promised every product an enable flag, and there was none. A team that only wants to browse
its clusters still got Cluster Doctor, its routes and the security schedule. Cluster Doctor was also
not a module like the others: its routes lived among the platform's.

## Decision

### The setting
1. **`KUBEIQ_PRODUCTS` names the products that are on**: a comma-separated list of `doctor`, `map`,
   `manager` and `security`. Unset or empty is all of them, so nothing changes for anyone today. An
   unknown name stops the start and lists the valid ones: a typo must not quietly turn a product off.
2. **It is an environment variable only.** Which products run is a decision of whoever installs
   KubeiQ. A switch in Settings would need routes and loops that come and go at runtime.
3. **It is not a plan limit and not access control.** All products are in the free core. Who may do
   what is still decided by permissions (ADR 0036), and those checks did not change.

### In the server
4. **One registry** (`products/registry.py`) says what each product brings: routes, MCP tools, work at
   the start and in the background. `create_app` takes the ones that are on. A product that is off is
   not blocked, it is not there: its addresses answer 404 like any unknown address, its WebSocket
   closes, its MCP tools are neither listed nor callable, its loops never start.
5. **Cluster Doctor's routes are a product** (`products/doctor/`), at the same addresses. The engine
   behind them (`investigations/`, `detectors/`, `agent/`, `fixes/`, `collectors/`, `watch/`) stays
   platform code, because Watch, health and the assistant use it too.
6. **Platform code asks `core/products.py`** whether a product is on. It never imports a product, and
   products never import each other. `tests/test_products.py` reads the imports and fails otherwise.
7. **Overview, Timeline and Pod Distribution are pages of the platform**, not products. They stay.

### What the platform does without a product
8. The rule: **no link to a page that is not there, and no AI tokens for an answer nobody can open.**

   | Off | What happens |
   |---|---|
   | Doctor | Watch, incidents and workload health go on and Overview shows them, without Investigate and Recent Investigations. Alert Intake still matches and lists alerts, says why it starts nothing, and looks into the next repeat once Doctor is on. Investigations a restart interrupted are marked failed, not resumed |
   | Doctor | Public report links made earlier still open, are listed and can be revoked: whoever got one was promised that. New ones cannot be made |
   | Doctor | The assistant, log analysis and Team Memory stay. They are used from other pages |
   | Security | Falco's alerts are recorded under Alert Intake and still go to the channels that ask for them. The model is not asked about them, since only Cluster Security shows its answer |
   | Security | Cluster Manager does not offer Check Security |
   | Manager | Names of objects are plain text. The search finds pages and settings, not objects. The Timeline reads events every ten seconds, not live |
   | Map | Its links are gone |

9. **Notification rules about a product that is off are not offered**, and a message links to Overview
   when its page is gone. Saved rules are kept.
10. **Data stays.** Turning a product off deletes nothing, and it is all there when it comes back. What
    a product keeps about a cluster is deleted with the cluster also while the product is off.

### In the app
11. **The server says which products are on**, in `GET /auth/me`. The published image is the same for
    everyone, so it cannot be a build setting. `useProducts` answers for every link, and
    `ProductLink` turns a link to a missing page into text or nothing.
12. **The page of a product that is off says so**, and who can change it. It is not an error: people
    keep bookmarks. Pins of such a product are hidden and come back with it.

## Consequences
- A new product adds one entry to the registry, one id in `core/products.py` and one in
  `lib/products.ts`, and gets all of the above.
- A link to a product from anywhere else has to be a `ProductLink`. Nothing enforces that yet, except
  looking at the app with products off.
- Changing the products needs a restart.
- The frontend still shares some components across product folders (icons, answer text). Only the
  backend's boundaries are tested.

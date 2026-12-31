# 0077 — Agent audit and identity: every tool call is an activity record that says who made it

- **Status:** Accepted
- **Date:** 2026-12-31
- **Builds on:** ADR 0018 (API tokens and MCP), ADR 0033 (activity outside KubeiQ)

## Context
KubeiQ's agent reads a cluster through tools, and outside agents do the same through KubeiQ's
MCP server. The activity log records that an investigation ran and the first read of each kind
per hour for a token. A security team that has to answer "which agent read these logs, for
whom, and when" needs every call, with an identity, in the system where it keeps the rest of
its telemetry.

## Decision
1. **One hook in core, no behaviour.** `core/toolcalls.py` offers every tool call to a recorder
   an extension registers. Without one, nothing is measured or stored. The hook sits in the two
   places tools run: the agent's scoped tool runner and the MCP server.
2. **Identity travels in a context**, because tools do not know who asked. A call carries: the
   **actor** (the person, or `kubeiq` when the platform investigates by itself), the **agent**
   (`doctor`, `chat`, `mcp`), the **session** (the investigation), the **API token's name** for
   calls from outside, and the cluster, namespace and object.
3. **Enterprise records them, in the activity log.** With the `agent-audit` feature each call
   becomes an event `tool.<agent>.<tool>` with the outcome and whether access refused it. It is
   an activity event like any other, so the export, the retention and the live stream of
   ADR 0033 carry it with no second pipeline.
4. **OpenTelemetry is a format of the same data.** The export (`format=otlp`) and the stream
   (a switch in Settings) write OTLP/JSON log records. Tool calls carry the GenAI semantic
   conventions (`gen_ai.operation.name=execute_tool`, `gen_ai.tool.name`, `gen_ai.agent.name`),
   plus `session.id`, `user.name`, `k8s.cluster.name` and `k8s.namespace.name`.
5. **Arguments and results are not recorded.** A tool's result is a pod's log or an object:
   the audit says that it was read, by whom, not what it said.
6. **A recorder that fails never breaks a call.**

## Consequences
- Paid: it is an organisation feature. The free core keeps the activity log it has.
- A call through an API token appears twice with the feature on: once as the core's `mcp.<tool>`
  summary and once as `tool.mcp.<tool>`. Filtering on `tool.` gives exactly the calls.
- The identity of an investigation KubeiQ started is `kubeiq`; who asked for it is the
  activity event of the investigation itself. Carrying the requester into each call needs the
  investigation to store who started it.
- The stream sends to a webhook with KubeiQ's signature header. A collector's OTLP/HTTP receiver
  accepts the body; one that requires its own authentication header needs a proxy in between.
- **Not tried against a real OpenTelemetry Collector.**

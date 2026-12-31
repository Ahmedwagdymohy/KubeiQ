# 0076 — AI workload posture: find the agents, MCP servers and model servers, and show what each could reach

- **Status:** Accepted
- **Date:** 2026-12-31
- **Builds on:** ADR 0016 (Cluster Security), ADR 0074 (Policy Management)

## Context
Clusters now run agents, MCP servers and model servers, often deployed by application teams
without the platform team knowing. They differ from other workloads in one way that matters for
security: an agent acts on text it reads. A web page, a ticket or a log line can carry
instructions. What such a workload can reach is therefore what an attacker can reach through it.

## Decision
1. **A tab of Cluster Security, read live, by fixed rules.** No model is asked whether something
   is an AI workload: that would be circular and not repeatable.
2. **What counts.** A Deployment, StatefulSet or DaemonSet is an *MCP server*, an *agent*, a
   *model server* or a *GPU workload* by, in this order: the label `kubeiq.io/ai-role` (the
   owner's own word); "mcp" as a separate word in its name or image; a known model server or
   agent framework in its image; an environment variable **name** of a model API key; a GPU
   resource. Objects declared to kagent or KServe are listed beside them.
3. **Environment variables are read by name only.** Values are never read or stored.
4. **Checks are about reach.** For each workload: what its service account may do in the
   Kubernetes API (everything, Secrets, exec); whether a network policy limits where it connects;
   whether it is privileged, shares the node's namespaces or mounts the node's folders; whether
   it may run as root; whether Secrets are in its environment; whether an MCP or model server is
   reachable from outside the cluster. Each has a severity, a sentence on why it matters for an
   agent, and a fix. Open egress comes with a NetworkPolicy to review.
5. **It reuses the platform's readers**: network coverage (`kubeiq.network`) for egress and the
   exposure reader of the scan. Roles are read once per request.
6. **A policy pack for prevention.** Three CEL policies in Policy Management, scoped to pods
   with a label: no Kubernetes token unless asked for, no Secrets in the environment, read-only
   root filesystem. Drafted like every other policy (ADR 0074): never applied by KubeiQ.
7. **Access** follows the reader's namespaces.

## Consequences
- Detection by image and name misses a home-grown agent with a plain name. The label is the
  answer, and the empty state says so.
- It will also name things that only look like AI workloads. The row says why KubeiQ called it
  that, so a wrong guess is visible.
- Pods without a controller, Jobs and CronJobs are not listed yet.
- The role evaluation ignores aggregated ClusterRoles and `resourceNames`: it can overstate
  what an account may read, never understate it.
- **Not tried on a real cluster** with kagent, KServe or a GPU operator.

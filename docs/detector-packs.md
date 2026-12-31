# Detector Packs

A detector pack is a YAML file of rules for Cluster Doctor. Each rule says how to recognise one
problem and what to tell the reader. Packs let a team, or the community, teach KubeiQ about their
own software without a new release.

A pack holds no code. A rule cannot run anything, read anything or change anything: it compares what
KubeiQ already collected about a pod with fixed values, and answers with fixed text
([ADR 0058](adr/0058-curated-crd-views-runbooks-detector-packs.md)).

## Use a Pack

1. Put the pack files (`.yaml` or `.yml`) in a folder on the machine that runs KubeiQ.
2. Set `KUBEIQ_DETECTOR_PACKS_DIR` to that folder. With Docker Compose, mount the folder into the
   `backend` service and set the variable to the path inside the container.
3. Restart KubeiQ. The start log says which packs it loaded:
   `Detector packs: jvm-and-databases 1 (4 rules)`.

A pack with a mistake is left out as a whole, and the log names the file and the field:
`Detector pack left out. team.yaml: rules.0.severity: Input should be 'critical', 'warning' or 'info'`.
KubeiQ starts either way. Packs are read at start only.

Only put packs in that folder that you have read. A pack cannot harm the cluster, but a wrong rule
gives a wrong diagnosis.

There is an example in
[`examples/detector-packs/jvm-and-databases.yaml`](../examples/detector-packs/jvm-and-databases.yaml).

## The Format

```yaml
name: team-payments          # lower case letters, digits and dashes; unique in the folder
version: 1
description: Failures of the payment services.
rules:
  - id: ledger-lock-timeout  # unique in the pack
    type: LedgerLockTimeout  # the kind of problem, in one word; reports and runbooks use it
    severity: critical       # critical, warning (default) or info
    certainty: medium        # low, medium (default) or high
    match:
      container_reason: [CrashLoopBackOff, Error]
      log_contains: "could not obtain lock on relation ledger"
    cause: The ledger migration waits for a lock another replica holds
    fix: Scale the deployment to one replica, let the migration finish, then scale back.
```

| Field | Meaning |
|-------|---------|
| `name` | The pack's name, 2 to 48 characters: `a-z`, `0-9`, `-` |
| `version` | Any number or short text. Shown in the start log |
| `rules` | 1 to 100 rules |
| `id` | The rule's name inside the pack, same characters as `name` |
| `type` | The kind of problem: a letter, then letters and digits, 3 to 48 characters, starting with a capital. A [runbook](user/runbooks.md) for this name shows beside the diagnosis |
| `severity` | `critical`, `warning` or `info` |
| `certainty` | How sure the rule is about the cause. With `high`, Cluster Doctor does not ask the AI model about it |
| `summary` | Optional short line. The cause is used when it is missing |
| `cause` | What is wrong, at most 300 characters |
| `fix` | What to do, at most 600 characters |

The text of `cause` and `fix` is shown as written. There are no placeholders. The fix is shown as
words that begin with `From the detector pack <name>:`. It never becomes a command to copy, and
backticks in it are shown as plain quotes: the commands in a diagnosis are the ones KubeiQ builds
itself.

## Conditions

A rule looks at each container of each pod that is not healthy. Every condition you give must hold
for the same container. A condition with several values holds when any of them does. Give one value
or a list of up to 20.

| Condition | Holds when |
|-----------|------------|
| `container_reason` | The reason the container waits or ended, now or the last time, is exactly this: `CrashLoopBackOff`, `OOMKilled`, `Error`, `CreateContainerConfigError` |
| `exit_code` | The exit code, now or the last time, is this number (0 to 255) |
| `log_contains` | A log line KubeiQ collected from the container holds this text. Letter case is ignored. The previous run of the container is read first |
| `event_reason` | An event about the pod has exactly this reason: `FailedMount`, `BackOff` |
| `event_contains` | The message of an event about the pod holds this text. Letter case is ignored |
| `image_contains` | The container's image holds this text |
| `pod_labels` | The pod has every one of these labels with these values |

A rule needs at least one of the first five. `image_contains` and `pod_labels` only narrow a rule
down. When `event_reason` and `event_contains` are both given, one event must fit both.

There are no patterns, no wildcards and no expressions. Any field that is not in these tables is
refused.

## How Rules Join a Diagnosis

A rule that matches adds one finding for the pod. It is grouped with the built-in findings of the
same workload.

**KubeiQ's own finding stays the root cause.** Where a built-in rule found anything on the
workload, the pack's finding is listed beside it as related, whatever its `type`, `severity` and
`certainty`. It does not change the title or the fix commands, and the AI model, when one is
connected, is told about it like any other finding. A pack's finding is the root cause only on a
workload where the built-in rules found nothing.

Control characters and invisible characters that reorder or hide text are removed from every text
of a pack when it is read. A line break becomes a space.

The diagnosis points at the evidence: the log line that matched, or the events.

## Limits

- 50 pack files in the folder, 256 KiB each
- 100 rules in a pack
- 200 findings from packs in one scan
- Rules see pods and their containers, logs and events. They do not see nodes, Services, Jobs or
  storage

## Share a Pack

A pack is one file with no secrets and no names from your cluster in it, so it can be shared as it
is. Keep rules narrow: a log line that only your software writes makes a better rule than a word
like "timeout".

# 0025 — Team Memory: what ended an incident, told the next time to whoever may know

- **Status:** Accepted
- **Date:** 2026-12-25

## Context
The same problems come back, and the person who solved one is not always there the second time. Watch
(incidents) knows when a problem starts and ends, What Changed (ADR 0019) knows what changed in the
cluster, and the activity log knows who did it through KubeiQ. Put together they can say "Seen 3 times
before. Last fixed on 12 Nov by raising the memory limit to 512Mi".

Three things can make that worse than saying nothing: matching a different problem, claiming a fix that
was none, and telling people about places they may not read. Watch scans whole clusters, its readers
often see one namespace.

The roadmap also asks which AI conclusions come back often enough to become rules.

## Decision
1. **A signature from the rules, not from the model.** `memory/signature.py` hashes the problem type,
   the workload, the container and the reason the rules give. The reason loses all that differs between
   two times of one problem (pod names, hashes, tags, versions, addresses, ids, times, counts, line
   numbers) and keeps what tells problems apart (ports, exit codes, HTTP statuses, names of variables,
   ConfigMaps and hosts). For types such as OOMKilled the type is enough and the reason is empty. A
   model words the same cause differently every time, so its answer is never part of it.
2. **Stable across versions.** Tests pin the signatures of real findings. A detector's wording may
   change only together with a mapping that keeps the old value.
3. **Kept when an incident resolves.** Right after the scan that no longer finds it, KubeiQ looks for
   changes made while it was open to what it depends on: from the cluster and the journal, and from the
   activity log, which also covers what the journal does not follow (Secrets, Services). At most five
   are kept, with who made them. An incident that went through several problems counts from the start
   of the last one.
4. **"Fixed by" needs all the evidence**: the change can cure this kind of problem, the pods that are
   healthy now run or read it, the time order is known, the problem was gone soon after, no other such
   change was made at about the same time, and nothing shows it was over before. A restart alone is
   never a fix. Otherwise it says what changed before it was resolved, that the workload was removed or
   scaled to zero, or that no change explains it. A problem that is back within the hour takes the
   claim back. A fix applied in KubeiQ and undone during the incident counts for nothing.
5. **Filtered when read, in one place.** `memory/service.py` turns a stored row into something shown in
   one function that takes the reader's access. The API, MCP, reports, alerts and the model all go
   through it. A time in a namespace the reader may not read is not counted. A change they may not read
   is left out, and the wording is then the same as when nothing was recorded.
6. **Readers that are not people** (an alert channel, a model whose answer others read) get the access
   of the incident's own namespace and nothing more, whoever asked.
7. **Elsewhere is a weaker hint**: the same problem on a workload of the same name in another namespace
   or cluster, only when it was fixed or has a note, never counted, always introduced as from elsewhere.
   Reports, alerts and the model do not get it.
8. **It is a hint.** The confidence score does not use it. The model gets it as redacted data with the
   instruction not to follow notes and not to raise its confidence for it.
9. **Notes are untrusted text.** Who may edit in the namespace may write one, up to 500 characters. It is
   redacted and stripped of invisible characters when saved and again when read, shown as plain text,
   escaped in Slack and Markdown reports, and left out of alerts. The activity log says that a note was
   written, not what it says. API tokens cannot write notes.
10. **Rule candidates are for people.** `ai_conclusions` keeps what the model concluded, once per outage.
    Conclusions that agree on the same signature in at least three separate outages are listed for
    admins with their evidence. An admin copies one as Markdown or dismisses it. Nothing becomes a rule
    by itself.
11. **Bounded.** One year by default, set in Settings; 0 keeps nothing and deletes what there is. 50 times
    per problem and 5,000 per cluster, where times with a note or a known fix go last; 20 conclusions
    per problem and 2,000 per cluster. Removing a cluster deletes its memory, a workspace reset deletes
    all of it, and a cluster that vanished without being removed is forgotten after 30 days.

## Consequences
- Works only with Watch on: nothing else sees that an incident is over.
- The start is modest: the first time a problem is seen there is nothing to tell.
- Signatures depend on what the rules could read. A crash whose log was gone at the scan has a less
  specific signature than the same crash with its log, and the two do not meet. Within one incident the
  most certain one is kept.
- A fix outside the cluster (a database that came back, a certificate renewed elsewhere) reads as "no
  change that explains it" until somebody adds a note.
- The model reports its own confidence, and KubeiQ can only tell it not to raise it for a memory.
- `POST /diagnose`, the one-off scan that stores nothing, carries no memory.

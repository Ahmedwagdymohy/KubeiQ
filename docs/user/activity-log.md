# Activity Log

**Settings › Activity** lists sign-ins, settings and access changes, and every attempt to change a
cluster, newest first. Only admins see it. Viewing, filtering and searching are in every plan, and
KubeiQ keeps every event until an admin clears the log in the Danger Zone.

It also lists everything an AI model read: one entry, "The AI model read", for each of its tool
calls, with the cluster, the namespace and the investigation or question it was for. The user is
the person who asked, or "AI model" for a scan, Watch or an alert. Filter on the action `ai.tool`
to see only these. See [Text From the Cluster Is Never an
Instruction](ai-model.md#text-from-the-cluster-is-never-an-instruction).

With an Enterprise license you can also export the log, limit how long it is kept, and send each
event to your own collector.

> This version accepts no license keys yet (see [License Key](users-and-projects.md#license-key)),
> so these three are not available until the first release that does.

## Export

1. Set the filters on the page: action, user, cluster, text.
2. Select **Export**, choose the first and last day (both included, or leave them empty for
   everything), and **CSV** or **JSON Lines**.
3. Select **Download**. The export itself is recorded in Activity.

| Field | Meaning |
|-------|---------|
| `id` | The event's number. Later events have higher numbers |
| `time` | UTC |
| `user`, `action`, `target` | Who did what to what, for example `k8s.scale` on `deployments/web` |
| `ok` | `false`: the attempt failed or was refused |
| `cluster_id`, `namespace`, `detail` | Where, and more about it |

- In CSV, a value that a spreadsheet would run as a formula starts with `'`.
- Anything that looks like a secret is masked. A failed sign-in with a name that no user has shows
  `(unknown user)`, because it may be a password typed into the wrong field.

## Keep For

Choose how long activity is kept. A shorter time deletes older events now, and from then on as they
get older. It cannot be undone, so export first if you need them.

- The last sign-in of each user always stays, because **Users** shows it.
- While the live stream is on, an event is deleted only after it was delivered.
- When the license ends, nothing is deleted any more. The setting stays and applies again with a
  new license.

## Live Stream

KubeiQ sends every new event to an HTTPS address of yours, usually within seconds.

1. Select **Add Receiver**, enter the address and a signing secret of at least 16 characters
   (`openssl rand -hex 32` makes a good one), and select **Add Receiver**.
2. Select **Send Test**. It sends an example with `"type": "kubeiq.audit.test"`.

Each event is one POST:

```json
{"type":"kubeiq.audit","id":4211,"time":"2027-03-01T12:00:00Z","user":"dana","action":"k8s.scale","ok":true,"target":"deployments/web","cluster_id":"prod","namespace":"shop","detail":"to 3 replicas"}
```

Answer with any 2xx status. The header `X-KubeiQ-Signature` is `sha256=` and the HMAC-SHA256 of the
body as sent, with your secret as the key. Compare it before you trust the event:

```python
expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
valid = hmac.compare_digest(expected, request.headers["X-KubeiQ-Signature"])
```

- **Nothing is lost.** When the receiver does not answer, KubeiQ tries again after 5 seconds, then
  less often, at most 5 minutes apart, until the event arrives. Later events wait, so the order stays.
- **An event can arrive twice**, for example when KubeiQ restarts. Use `id` to recognise it.
- **Turn Off** keeps the place: when you turn it on again, the events in between are sent. **Remove**
  deletes the address, the secret and the place.
- It starts with the moment you turn it on. Export what came before.
- Raise an alarm in your collector when KubeiQ goes quiet for longer than usual.

**Also write each event to KubeiQ's own log** prints the same JSON as one line on the API container's
standard output, for collectors that read container logs. It works with or without a receiver.

### What Can Go Wrong

| Message | Cause and fix |
|---------|---------------|
| `The receiver answered 401` (or another number) | The receiver refused the event. Check its log and the secret |
| `The receiver's certificate is not trusted` | Use a certificate from a known authority |
| `Could not connect to the receiver` | Wrong port, or a firewall between KubeiQ and it |
| `The receiver took longer than 10 seconds` | It must answer before it does its own work |
| `The address redirects elsewhere. Use the final address` | KubeiQ follows no redirects |
| `... is an internal address` | For a receiver in your own network set `KUBEIQ_ALLOW_PRIVATE_WEBHOOKS=true`. Addresses of this machine and of cloud metadata are always refused |

## Agent Tool Calls and OpenTelemetry

*Enterprise license.*

With the agent audit feature, every tool call an agent makes is an activity event named
`tool.<agent>.<tool>`:

| Field | Holds |
|-------|-------|
| User | The person, or `kubeiq` when KubeiQ investigates by itself |
| Action | `tool.doctor.…` for investigations, `tool.chat.…` for questions about an incident, `tool.mcp.…` for outside agents |
| Target, cluster, namespace | What was read |
| Detail | `agent`, `session` (the investigation), `token` (the API token's name), `ms`, and `refused=access` when the caller's access did not cover it |

What a tool returned is not recorded: the log says a pod's logs were read and by whom, not
what they said. Filter the log on `tool.` to see only these.

To send activity to an OpenTelemetry collector:

- **Export**: choose **OpenTelemetry logs**. Each line of the file is one OTLP JSON request.
- **Live stream**: turn on **Send events as OpenTelemetry logs**. Each event is posted as an
  OTLP JSON log request to the address you saved.

Tool calls carry `gen_ai.operation.name`, `gen_ai.tool.name`, `gen_ai.agent.name` and
`session.id`, so they sit beside the traces of your other agents.

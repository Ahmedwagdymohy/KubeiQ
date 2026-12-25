# AI Model

KubeiQ works without an AI model. Deterministic detectors find known failures and give the root
cause and a complete fix command; see
[What Cluster Doctor Finds Without a Model](reference-detectors.md). A model adds deeper
investigation of the failures the rules cannot explain, follow-up questions on an issue, log
analysis and the cluster assistant.

## Without a Model

Nothing to set up. Investigations, Watch, alerts, Cluster Map and Cluster Manager all run.
**Settings › AI Model** shows **AI is off. Investigations run without a model**. A failure the
rules cannot explain is still reported, with what was seen, never dropped.

## Choose a Provider

1. Open **Settings › AI Model** (admins only).
2. Leave **Use AI to investigate problems KubeiQ cannot explain on its own** on.
3. Pick a **Provider** and fill in the fields it asks for:

   | Provider | Fields | Model example |
   |----------|--------|---------------|
   | OpenAI | Model, API key | `gpt-4.1` |
   | Anthropic | Model, API key | the provider's model id |
   | OpenRouter | Model, API key | `<vendor>/<model>` |
   | Azure OpenAI | Model (your deployment name), Endpoint, API version, API key | `<deployment-name>` |
   | AWS Bedrock | Model. Uses the AWS credentials and region of the KubeiQ server environment | the Bedrock model id |
   | Google Gemini | Model, API key | `gemini-2.5-pro` |
   | Ollama (local) | Model, Endpoint | `llama3.1` |
   | LiteLLM proxy or OpenAI-compatible | Model, Endpoint, API key | `<model-alias>` |

4. Select **Test Connection**. It sends one short request and answers
   `Connected to <model> in <n> ms`, or the provider's error.
5. Select **Save**.

The key is encrypted at rest and never shown again: the form shows only its last four characters
and a **Replace** button.

KubeiQ talks to every provider through LiteLLM. With Ollama or another local endpoint, nothing
leaves your network.

### From the Environment

The same can be set in `~/kubeiq/backend/.env`. Values saved in Settings override these.

| Variable | Purpose |
|----------|---------|
| `KUBEIQ_LLM_MODEL` | Model in LiteLLM naming, for example `openai/gpt-4.1` or `ollama/llama3.1`. Empty: rules only |
| `KUBEIQ_LLM_API_KEY` | Key for the provider. Standard names such as `OPENAI_API_KEY` also work |
| `KUBEIQ_LLM_API_BASE` | Endpoint for Azure, Ollama or a proxy |
| `KUBEIQ_LLM_API_VERSION` | Azure OpenAI only |
| `KUBEIQ_AGENT_MAX_INCIDENTS` | AI investigations per scan (default 3) |
| `KUBEIQ_AGENT_MAX_STEPS` | Steps per investigation (default 6) |
| `KUBEIQ_LLM_DAILY_TOKENS` | Daily token budget (default 0, no cap) |

The **In use** line at the top of the page says which model is active and whether it comes
**from these settings** or is **set on the server**.

## What Is Sent to the Model

Only what one investigation needs, never the whole cluster:

- The findings of the detectors for the incident, and a summary of its evidence: pod and
  container status, restart counts and exit codes, images, resource requests and limits, probes,
  environment variables (a literal value is masked when its name or content looks secret),
  warning events, workload replica counts
- Log excerpts of unhealthy containers only: error-looking lines plus the tail, at most 120 lines
  per container run and 500 characters per line
- What changed shortly before the incident, as [What Changed](watch-and-alerts.md#what-changed)
  shows it: fields and masked values, ConfigMap keys without their values
- How earlier times of the same problem ended, with their notes, as [Team
  Memory](watch-and-alerts.md#team-memory) keeps them, and only from the incident's own namespace
- What the model asks for through its read-only tools: pod logs, a pod, events, a workload, a
  Service, a node, the pods of a namespace, and the keys and values of a ConfigMap (each value
  capped and masked)

Not sent:

- **Secret values.** KubeiQ never reads them. Secrets are fetched as metadata only.
- Your kubeconfigs, tokens or the master key.

The model's tools are read-only. For a user whose projects cover only some namespaces, the tools
refuse every other namespace, in investigations, the incident chat and the assistant.

## What Is Masked

Evidence is masked when it is collected, and every message is masked once more at the single
place where KubeiQ calls a model. Masked values read `[REDACTED]`.

| What | Examples |
|------|----------|
| Values of names that look sensitive | `password`, `passwd`, `pwd`, `secret`, `token`, `api_key`, `access_key`, `private_key`, `client_secret`, `credential`, `auth`, `cookie`, `dsn`, `connection_string`, names ending in `key` or `pass` (`DB_PASS`, `ENCRYPTION_KEY`, `AccountKey`) |
| Tokens recognisable by their form | AWS access key ids, GitHub, GitLab, Slack, Stripe, Google, SendGrid, npm and Hugging Face tokens, `sk-` style API keys |
| Credentials in URLs | `postgres://user:[REDACTED]@host` |
| Authorization headers | `Bearer` and `Basic` values |
| JSON Web Tokens and PEM private keys | whole value |
| Long random strings with no name | mixed-case strings of 32 characters or more with high entropy |

Left readable on purpose, because a diagnosis needs them: the names of Secrets and ConfigMaps
(`secretName`, `secretKeyRef`, `imagePullSecrets`), and hex strings such as image digests,
container ids and object UIDs.

Masking is pattern based. It errs towards masking too much, but no pattern set is complete. If
your logs print secrets in an unusual form, prefer a local model.

## Limits and the Daily Token Budget

All three are in **Settings › AI Model**:

| Setting | What it does | Default |
|---------|--------------|---------|
| **AI investigations per scan** | How many unclear incidents of one scan go to the model. The rest are diagnosed without a model. 0 to 20 | 3 |
| **Steps per investigation** | How many lookups the model may do per issue. 1 to 20 | 6 |
| **Daily token budget** | Tokens KubeiQ may use per day, counted in UTC, across investigations, chat, log analysis, the assistant and Watch. 0 means no limit | 0 |

The hint under **Daily token budget** shows the tokens used today. When the budget is reached,
KubeiQ diagnoses without a model until the next UTC day, and features that need a model answer
`Today's model budget is used up. An admin can raise it in Settings, AI Model`.

Watch does not use the model unless you turn that on separately, see
[Watch and Alerts](watch-and-alerts.md). Set a budget before you do.

## Turn AI Off

Switch **Use AI to investigate problems KubeiQ cannot explain on its own** off and select
**Save**. This also overrides a model set in the environment. The saved key stays until you
remove it: choose **Replace**, leave the field empty and save.

## What Can Go Wrong

| Symptom | Cause and fix |
|---------|---------------|
| **Test Connection** shows the provider's error | Wrong key, model name or endpoint. The message comes from the provider, shortened and masked |
| `Choose a provider and a model first` | The **Model** field is empty |
| Ollama cannot be reached | Inside Docker, `localhost` is the API container itself. Set **Endpoint** to an address that container can reach |
| Results say the root cause is unknown although a model is set | The scan had more unclear incidents than **AI investigations per scan**, or the daily budget is used up |
| `A saved secret cannot be decrypted` | `KUBEIQ_SECRET_KEY` changed. Set it back, or save the key again |

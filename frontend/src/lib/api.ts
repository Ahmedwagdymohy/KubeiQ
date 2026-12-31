// Empty in the Docker image (same origin, behind the proxy); the local API in development.
export const API_BASE_URL = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000";

export type Health = {
  status: string;
  service: string;
  version: string;
};

export type Cluster = {
  id: string;
  name: string;
  method: "kubeconfig" | "upload" | "gke" | "eks" | "aks" | "token" | "in-cluster" | "agent";
  server: string | null;
  namespace: string | null;
  is_default: boolean;
  /** the CLI a context logs in with (gke-gcloud-auth-plugin, aws, az), which KubeiQ cannot run */
  login?: string | null;
  hidden?: boolean;
  /** the name in its source (kubeconfig context); `name` may be a display name */
  context?: string;
  labels?: ClusterLabel[];
  settings?: ClusterMeta;
  added_at?: string | null;
  status: {
    reachable: boolean;
    version: string | null;
    error: string | null;
    /** false: reachable, but KubeiQ's identity may not read it */
    can_read?: boolean | null;
  } | null;
};

export type LabelColor = "red" | "amber" | "blue" | "green" | "violet" | "cyan" | "pink" | "slate";
export type ClusterLabel = { name: string; color: LabelColor };
export type Thresholds = { warning: number; critical: number };
export type ClusterMeta = {
  display_name: string | null;
  labels: ClusterLabel[];
  namespace: string | null;
  metrics: boolean;
  cpu: Thresholds;
  memory: Thresholds;
};
export type ClusterProbe = NonNullable<Cluster["status"]>;
export type TokenClusterInput = {
  name: string;
  server: string;
  token: string | null;
  ca: string | null;
  namespace?: string | null;
  project_id?: string | null;
};

export type Severity = "critical" | "warning" | "info";

export type AgentStep = { tool: string; arguments: Record<string, unknown>; ok: boolean };

/** One piece of proof under a root cause: a log line, an event, a status or a field. */
export type EvidenceItem = {
  kind: "log" | "event" | "status" | "spec";
  ref: string; // the object to open, e.g. "Pod/shop/web-abc"
  title: string;
  text: string;
  container: string | null;
  line: number | null;
  previous: boolean;
  count: number | null;
};

/** One changed field. No values when they may be secret (`hidden`) or say nothing. */
export type ChangeDetail = {
  part: string;
  what: string; // "Image of app"
  action: "changed" | "added" | "removed";
  before: string | null;
  after: string | null;
  hidden: boolean;
};

/** Something that changed in the cluster before an incident started. */
export type Change = {
  kind: "rollout" | "restart" | "config" | "scale" | "node";
  ref: string; // the changed object, e.g. "ConfigMap/shop/web-config"
  namespace: string | null;
  at: string;
  since: string | null; // set when it is only known to be between `since` and `at`
  title: string;
  details: ChangeDetail[];
  by: string | null; // the KubeiQ user who made it
  via: string | null; // the tool that wrote it
  gap_seconds: number | null; // how long before the incident started
  headline: string | null; // "Broke 4 minutes after ...", only when the facts support it
  relation: string | null;
  rollback: string[];
  rollback_note: string | null;
  source?: ChangeSource | null; // the GitOps app that delivered it, and its commit
  outside_git?: boolean; // made by hand to an object that Git describes
};

/** Where a change came from: the GitOps app, and the commit and pull request behind it. */
export type ChangeSource = {
  tool: string;
  app: string;
  app_kind: string;
  app_namespace: string;
  repo: string | null;
  path: string | null;
  revision: string | null;
  commit: string | null;
  exact: boolean;
  commit_title: string | null;
  commit_author: string | null;
  commit_url: string | null;
  pull_number: number | null;
  pull_title: string | null;
  pull_url: string | null;
};

/** A change made while an earlier incident was open. */
export type MemoryStep = {
  ref: string;
  namespace: string | null;
  at: string;
  since: string | null;
  title: string;
  how: string; // "raising the memory limit of app to 512Mi"
  details: ChangeDetail[];
  by: string | null;
  via: string | null;
  fixed_it: boolean;
};

/** One earlier time a problem was seen, and how it ended. */
export type Episode = {
  id: string;
  cluster_id: string;
  namespace: string | null;
  workload: string;
  started_at: string;
  resolved_at: string;
  outcome: "fixed" | "changed" | "removed" | "unknown";
  came_back: boolean;
  summary: string; // "Fixed by raising the memory limit of app to 512Mi"
  steps: MemoryStep[];
  note: string | null; // typed by a person: plain text, never markup
  note_by: string | null;
  note_at: string | null;
  can_edit: boolean;
};

/** What earlier times of a problem say, as far as the reader may see them. */
export type Recall = {
  times: number;
  text: string | null; // "Seen 3 times before. Last fixed on 12 Nov by ..."
  episodes: Episode[];
  elsewhere: { text: string; episode: Episode }[];
};

/** An AI conclusion that keeps coming back for the same problem. */
export type RuleCandidate = {
  cluster_id: string;
  cluster: string;
  workload: string;
  signature: string;
  type: string;
  reason: string;
  conclusion: string;
  times: number;
  asked: number;
  first_at: string;
  last_at: string;
  confidence: number;
  fix: string[];
  evidence: string[];
  others: string[];
  resolved: string | null;
  text: string; // Markdown to paste into an issue
};

export type Diagnosis = {
  incident_id: string;
  title: string;
  workload: string;
  severity: Severity;
  root_cause: string;
  explanation: string;
  fix_steps: string[];
  commands: string[];
  verify?: string[]; // missing on reports saved before it existed
  prevention: string | null;
  confidence: number;
  confidence_reasons: string[];
  evidence: string[];
  proof?: EvidenceItem[]; // missing on reports saved before it existed
  changes?: Change[] | null; // null or missing: not looked at
  managed_by?: import("@/lib/gitops").GitOpsOwner | null; // the Argo CD or Flux app that delivers it
  affected: string[];
  related: string[];
  source: "rules" | "ai";
  agent_steps: AgentStep[];
  note: string | null;
  /** The first command as a change KubeiQ can make itself; missing when it cannot. */
  change?: { type: string; target: { kind: string; namespace: string; name: string } } | null;
} & AnsweredBy;

/** One applied (or attempted) fix of an incident, and whether it worked. */
export type Fix = {
  id: string;
  namespace: string;
  target: string;
  summary: string;
  username: string;
  status: "review" | "applying" | "applied" | "failed" | "unknown" | "undoing" | "undone";
  applied_at: string | null;
  detail: string | null;
  verdict: "checking" | "fixed" | "failing" | "other" | "unknown" | null;
  verdict_detail: string | null;
  checked_at: string | null;
  undone_at: string | null;
  undone_by: string | null;
  can_undo: boolean;
};

export type FixOffer = {
  available: boolean;
  /** A value only a person knows, asked for before the review. */
  ask: {
    label: string;
    hint: string;
    secret: boolean;
    /** A suggestion to begin with. The person still has to send it. */
    value?: string | null;
  } | null;
  /** On a production cluster: the name to type before a change. */
  confirm_name: string | null;
  fixes: Fix[];
};

/** The exact change, tried by the API server. Applying sends only its id. */
export type FixReview = {
  id: string;
  summary: string;
  before: string;
  after: string;
  owners: { tool: string; text: string }[];
  warnings: string[];
  confirm_name: string | null;
};

export type Report = {
  cluster_id: string;
  namespace: string | null;
  healthy: boolean;
  diagnoses: Diagnosis[];
  gaps: { collector: string; error: string }[];
  checked: Record<string, number>;
  llm_model: string | null;
  duration_seconds: number;
};

export type InvestigationStatus = "queued" | "running" | "completed" | "failed";

export type ProgressEvent = {
  seq: number;
  step: string;
  status: "started" | "completed" | "failed";
  detail: string | null;
  created_at: string;
};

export type InvestigationSummary = {
  id: string;
  cluster_id: string;
  namespace: string | null;
  status: InvestigationStatus;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  llm_model: string | null;
  healthy: boolean | null;
  incident_count: number;
  summary: string | null;
  severity: Severity | null;
  error: string | null;
  /** started by an alert from another tool, not by a person */
  from_alert?: boolean;
};

export type Investigation = InvestigationSummary & {
  report: Report | null;
  events: ProgressEvent[];
  memory: Record<string, Recall>; // by incident id
  runbooks?: Record<string, RunbookShown[]>; // the team's runbooks that fit, by incident id
};
/** A runbook beside a diagnosis, and the problem or alert label it is shown for. */
export type RunbookShown = { id: string; title: string; body: string; matched: string; updated_by: string; updated_at: string };

/** One diagnosis in a report; the times come from Watch and are null when it has no record. */
export type IssueReport = {
  incident_id: string;
  title: string;
  workload: string;
  kind: string;
  namespace: string | null;
  severity: Severity;
  confidence: number;
  since: string | null;
  recurrence: string | null;
  resolved: string | null;
  state: string | null;
  history: string | null; // "Seen 3 times before. ..."
  note: string | null;
  note_by: string | null;
  root_cause: string;
  explanation: string;
  evidence: EvidenceItem[];
  fix_steps: string[];
  commands: string[];
  /** The commands change something; otherwise they are where to look next. */
  fixes: boolean;
  verify: string[];
  prevention: string | null;
  impact: string[];
  affected: string[];
};

/** An investigation, or one of its issues, to share. The texts are written on the server. */
export type IncidentReport = {
  title: string;
  single: boolean;
  made: string;
  facts: { label: string; value: string }[];
  summary: string;
  timeline: { when: string; label: string; text: string }[];
  timeline_note: string | null;
  issues: IssueReport[];
  link: string | null;
  filename: string;
  slack: string;
  markdown: string;
};

/** A public link to a report. `token` comes once, when the link is made. */
export type Share = {
  id: string;
  title: string;
  investigation_id: string;
  incident_id: string | null;
  created_by: string;
  created_at: string;
  expires_at: string;
  last_opened_at: string | null;
  /** false: whoever made it may no longer read the investigation, so it does not open */
  works: boolean;
  token?: string;
};
export type Shares = { enabled: boolean; items: Share[] };

export type ChatMessage = {
  id: number;
  role: "user" | "assistant";
  author: string | null;
  content: string;
  created_at: string;
} & AnsweredBy;

export type ChatThread = { ai_enabled: boolean; messages: ChatMessage[] };

export type MapStatus = "healthy" | "warning" | "error";

export type MapNode = {
  id: string;
  kind: string;
  name: string;
  namespace: string | null;
  status: MapStatus;
  reason: string | null;
  investigate: string | null;
  facts: Record<string, string>;
  labels: Record<string, string>;
};

export type MapEdge = {
  id: string;
  source: string;
  target: string;
  shared: "source" | "target" | null;
};

export type ClusterMap = {
  cluster_id: string;
  namespace: string | null;
  collected_at: string;
  nodes: MapNode[];
  edges: MapEdge[];
  /** Per object on the map. The headline figure is `workloads`. */
  counts: Record<MapStatus, number>;
  workloads: WorkloadHealth | null;
  gaps: { collector: string; error: string }[];
};

/** A workload with a problem: "failing" is critical, "degraded" a warning. */
export type UnhealthyWorkload = {
  ref: string;
  kind: string;
  namespace: string;
  name: string;
  status: "failing" | "degraded";
  problem: string;
  reason: string;
  /** The object that is actually broken when it is not the workload itself (e.g. its Service). */
  broken: string | null;
  since: string | null;
};

/** Workload health of a cluster: the same counts on every screen (see docs/design.md, Health). */
export type WorkloadHealth = {
  cluster_id: string;
  namespace: string | null;
  total: number;
  failing: number;
  degraded: number;
  healthy: number;
  unhealthy: UnhealthyWorkload[];
  checked_at: string;
  gaps: { collector: string; error: string }[];
};

export type Provider = {
  id: string;
  label: string;
  prefix: string;
  needs_key: boolean;
  needs_base: boolean;
  base_placeholder: string | null;
  needs_api_version: boolean;
  model_placeholder: string;
  help: string | null;
};

/** Which model gave an AI answer, and whether it stood in for the one chosen for the work. */
export type AnsweredBy = { model?: string | null; fell_back?: boolean };

/** One way to reach an AI model. "environment" is the one set on the server, not edited here. */
export type AIConnection = {
  id: string;
  name: string;
  provider: string | null;
  model: string;
  litellm_model: string;
  api_base: string | null;
  api_version: string | null;
  api_key_set: boolean;
  api_key_hint: string | null;
  price_known: boolean;
  problem: string | null;
};

/** Which connection does what, and the limits. A null id means the default. */
export type AIChoices = {
  enabled: boolean;
  default_id: string | null;
  investigation_id: string | null;
  simple_id: string | null;
  fallback: boolean;
  max_incidents: number;
  max_steps: number;
  daily_tokens: number; // per day (UTC); 0 = no cap
  daily_cost: number; // US dollars per day; 0 = no cap
};

export type AISettings = AIChoices & {
  connections: AIConnection[];
  tokens_today: number;
  cost_today: number;
  unpriced_today: number;
  active_model: string | null;
  simple_model: string | null;
};

/** What the form sends. api_key: undefined keeps the saved key, "" removes it. */
export type AIConnectionInput = {
  name: string;
  provider: string;
  model: string;
  api_base: string | null;
  api_version: string | null;
  api_key?: string;
};

/** `cost` is in US dollars and covers only tokens whose price is known. */
export type Used = { calls: number; tokens: number; cost: number; unpriced_tokens: number };
export type AIUsage = {
  today: Used;
  days: (Used & { day: string })[];
  connections: (Used & { id: string; name: string; model: string; fallbacks: number })[];
  tasks: (Used & { task: string })[];
  investigations: {
    id: string;
    cluster_id: string;
    namespace: string | null;
    created_at: string;
    model: string | null;
    tokens: number;
    cost: number | null;
  }[];
};

/** A problem Watch found and follows: open while scans keep seeing it, then resolved. */
export type WatchIncident = {
  id: string;
  cluster_id: string;
  namespace: string | null;
  workload: string; // "Deployment/shop/payment"
  type: string;
  severity: Severity;
  title: string;
  root_cause: string;
  command: string | null;
  source: "rules" | "ai";
  status: "open" | "resolved";
  first_seen: string;
  last_seen: string;
  resolved_at: string | null;
  recurrence: number; // times in the last 7 days, this one included
  changes: Change[]; // what changed before it started, only what the reader may see
  memory: Recall | null; // earlier times of the same problem
  resolution: Episode | null; // how this one ended, once resolved
};

export type ChatChannel = { channel_id: string; project_id: string };
export type ChatBot = {
  slack: {
    enabled: boolean;
    signing_secret_set: boolean;
    bot_token_set: boolean;
    channels: ChatChannel[];
    team_id: string | null; // the one workspace and app it listens to, learned from the first signed request
    app_id: string | null;
    allow_guests: boolean;
  };
  teams: { enabled: boolean; security_token_set: boolean; project_id: string | null };
  /** Where Slack and Teams post to. Null until KubeiQ knows its own address. */
  address: string | null;
};
/** A secret left out keeps the saved one; an empty one removes it. */
/** One of the signed-in user's own chat accounts. */
export type ChatLink = { id: string; platform: "slack" | "teams"; name: string; linked_at: string };
export type ChatBotInput = {
  slack: { enabled: boolean; signing_secret?: string; bot_token?: string; channels: ChatChannel[]; team_id?: string; app_id?: string; allow_guests: boolean };
  teams: { enabled: boolean; security_token?: string; project_id: string | null };
};
export type AlertSender = "alertmanager" | "pagerduty" | "opsgenie" | "falco" | "grafana" | "incidentio" | "rootly" | "jsm" | "betterstack";
/** An alert another tool delivered, and what KubeiQ made of it. */
export type IntakeAlert = {
  id: string;
  source: string; // the alert source's name
  kind: AlertSender;
  title: string;
  summary: string | null;
  severity: string | null; // the sender's word for it
  status: "firing" | "resolved";
  state: "received" | "waiting" | "investigating" | "diagnosed" | "clear" | "unmatched" | "skipped" | "ignored" | "failed" | "recorded";
  reason: string | null; // why there is no diagnosis
  cluster_id: string | null;
  namespace: string | null;
  target: string | null; // the workload its labels name
  workload: string | null; // the diagnosed one, "Deployment/shop/payment"
  root_cause: string | null;
  count: number;
  first_seen: string;
  last_seen: string;
  resolved_at: string | null;
  investigation_id: string | null;
  incident_id: string | null; // the Watch incident on the same workload
  runtime: boolean; // from Falco: shown in Cluster Security, never investigated
};
export type SourceAlert = IntakeAlert & { labels: Record<string, string> };
export type AlertRule = { label: string; value: string; cluster_id: string | null; namespace: string | null; workload: string | null };
export type AlertMapping = { cluster: string[]; namespace: string[]; workload: string[]; rules: AlertRule[] };
export type AlertSourceInput = {
  name: string;
  kind: AlertSender;
  scopes: ProjectScope[];
  mapping?: AlertMapping;
  use_model: boolean;
  enabled: boolean;
  /** PagerDuty's signing secret. Left out keeps the saved one, "" removes it. */
  signing_secret?: string;
};
export type AlertSource = Omit<AlertSourceInput, "signing_secret" | "mapping"> & {
  id: string;
  mapping: AlertMapping;
  signed: boolean;
  hint: string;
  created_by: string;
  created_at: string;
  last_used_at: string | null;
  last_refused_at: string | null;
  last_refusal: string | null;
  firing: number;
  unmatched: number;
  secret?: string; // only right after it was made
};

export type WatchSettings = { enabled: boolean; interval_minutes: number; use_model: boolean };
export type WatchStatus = WatchSettings & { last_scan: string | null; model_available: boolean };

export type TestResult = { ok: boolean; model: string | null; message: string; latency_ms: number | null };

export type StoredKubeconfig = {
  id: string;
  name: string;
  contexts: string[];
  warnings: string[];
  created_at: string;
};

export type About = {
  version: string;
  database: string;
  secrets: string;
  local_kubeconfig: { path: string; contexts: number; error: string | null };
  build: string | null;
  started_at: string | null;
  python: string | null;
  clusters: number;
  users: number;
};

export type GkeProject = { project_id: string; internal_ip: boolean };
export type GkeSettings = {
  identity: {
    email: string | null;
    error: string | null;
    vm: { name: string; zone: string; project_id: string } | null;
  };
  projects: (GkeProject & { clusters: number; error: string | null })[];
};

export type GkeProjectCheck = {
  project_id: string;
  error: string | null;
  clusters: {
    name: string;
    location: string;
    reachable: boolean;
    version: string | null;
    can_read: boolean | null;
    error: string | null;
  }[];
};

/** What a check found in a project, region or subscription, with the commands that fix it. */
export type CloudCheck = {
  error: string | null;
  commands: string[];
  clusters: (GkeProjectCheck["clusters"][number] & { commands: string[] })[];
};
type CloudScope = {
  clusters: number;
  error: string | null;
  skipped: { name: string; location: string; reason: string }[];
};

export type EksScope = { region: string; role_arn: string | null };
export type EksSettings = {
  identity: {
    role_arn: string | null;
    account: string | null;
    region: string | null;
    error: string | null;
    commands: string[];
  };
  scopes: (EksScope & CloudScope)[];
};

export type AksScope = { subscription_id: string; client_id: string | null };
export type AksSettings = {
  identity: {
    principal_id: string | null;
    client_id: string | null;
    name: string | null;
    subscription_id: string | null;
    error: string | null;
    commands: string[];
  };
  scopes: (AksScope & CloudScope)[];
};

/** A one-time code for connect.sh (ADR 0014). `code` is only returned when it is created. */
export type ConnectCode = { id: string; code: string; expires_at: string; project: string | null };

export type ConnectStatus = {
  state: "waiting" | "connected" | "failed" | "expired";
  expires_at: string;
  cluster_id: string | null;
  cluster: string | null;
  version: string | null;
  error: string | null;
  note: string | null;
};

/** A cluster connected through the KubeiQ Agent (ADR 0017). */
export type AgentCluster = {
  name: string;
  cluster_id: string;
  state: "waiting" | "connected" | "offline" | "outdated" | "revoked";
  connected_since: string | null;
  last_seen_at: string | null;
  agent_version: string | null;
  kubernetes_version: string | null;
  registered_at: string | null;
  revoked_at: string | null;
  code_expires_at: string | null;
};

/** A one-time install code, shown once inside the install command. */
export type AgentCode = {
  name: string;
  cluster_id: string;
  code: string;
  expires_at: string;
  project: string | null;
  note: string | null;
};

export type GoogleSettings = {
  enabled: boolean;
  client_id: string;
  client_secret_set: boolean;
  client_secret_hint: string | null;
  redirect_uri: string;
};
export type GoogleSettingsInput = {
  enabled: boolean;
  client_id: string;
  client_secret: string | null; // null keeps the saved secret
};

/** `max` is null when the plan sets no limit. */
export type Usage = { used: number; max: number | null };
export type License = {
  state: "active" | "grace" | "expired" | "invalid";
  source: "settings" | "environment";
  id: string | null;
  customer: string | null;
  plan: string | null;
  issued: string | null;
  expires: string | null;
  grace_ends: string | null;
  key_hint: string | null;
  notice: string | null;
};
export type Plan = {
  plan: string;
  users: Usage;
  projects: Usage;
  clusters: Usage;
  /** Where plans are compared and bought. Empty once there is a license. */
  pricing_url: string;
  features: string[];
  license: License | null;
  accepts_keys: boolean;
};
export type PlanLimits = { users: number | null; projects: number | null; clusters: number | null };
export type PlanFeature = { id: string; name: string; plan: string; area: string; flag: string | null; planned: boolean };
/** One plan and what it adds to the one before it (`auth/plans.py` on the server). */
export type PlanInfo = { id: string; name: string; price: string; billing: string; limits: PlanLimits; summary: string; features: PlanFeature[] };
export type PlanMatrix = { plans: PlanInfo[]; pricing_url: string };
/** Whether the plan has no room for one more. */
export const atLimit = ({ used, max }: Usage) => max !== null && used >= max;

/** Settings › Activity with a license: export, retention and the live stream. */
export type StreamState = {
  on: boolean;
  /** paused: switched on, but the license does not include it. */
  state: "off" | "paused" | "waiting" | "delivering" | "failing";
  last_delivered: string | null;
  behind: number;
  behind_since: string | null;
  error: string | null;
  failing_since: string | null;
};
export type ActivitySettings = {
  can_export: boolean;
  retention: { licensed: boolean; days: number | null };
  stream: { licensed: boolean; host: string | null; secret_set: boolean; format?: ActivityStreamFormat; webhook: StreamState; log: StreamState };
};
/** otlp: each event as an OpenTelemetry log request */
export type ActivityStreamFormat = "kubeiq" | "otlp";
export type ActivityStreamInput = { webhook: boolean; log: boolean; format?: ActivityStreamFormat; url?: string; secret?: string };
export type ActivityFilters = { action?: string; username?: string; cluster_id?: string; q?: string };

export type WorkloadPod = { name: string; status: string; ready: string; restarts: number };

export type Role = "admin" | "user";
/** What a role is made of (ADR 0036). */
export type Permission =
  | "read"
  | "logs"
  | "investigate"
  | "notes"
  | "fix"
  | "edit"
  | "scale"
  | "restart"
  | "jobs"
  | "delete"
  | "cordon"
  | "drain"
  | "files"
  | "exec";
/** "viewer", "editor" or the id of a custom role. */
export type ProjectRole = string;
export type InviteRole = "admin" | ProjectRole;
export type ProjectAccess = { project_id: string; project: string; role: ProjectRole; role_name: string };
export type ProjectRoleInfo = { id: ProjectRole; name: string; built_in: boolean; permissions: Permission[] };
export type PermissionInfo = { id: Permission; label: string; text: string; group: string; includes: Permission[] };
export type Roles = {
  roles: ProjectRoleInfo[];
  permissions: PermissionInfo[];
  /** the plan includes making custom roles and giving them to more people */
  can_manage: boolean;
};
export type RoleInput = { name: string; permissions: Permission[] };

/** The product modules (ADR 0006). An install may run only some of them. */
export type ProductId = "doctor" | "map" | "manager" | "security" | "cost" | "upgrades";

export type Me = {
  username: string;
  role: Role;
  builtin: boolean;
  projects: ProjectAccess[];
  access: { cluster_id: string; namespaces: string[] | null; role: ProjectRole; permissions: Permission[] }[];
  changes_enabled: boolean;
  setup_needed: boolean;
  auth_provider: AuthProvider;
  /** an admin requires two-factor sign-in, and nothing else works until it is set up */
  two_factor_setup: boolean;
  /** what this KubeiQ runs (ADR 0037) */
  products: ProductId[];
  /** KubeiQ Cloud: we run this install, so nothing about its server is shown or used */
  hosted?: boolean;
};

/** Where an account signs in. The last three are the company's identity provider (ADR 0031). */
export type AuthProvider = "password" | "google" | SsoKind;
export type SsoKind = "oidc" | "saml" | "ldap";
/** One more way in on the login page. `form` asks for a name and password here. */
export type SsoOption = { id: SsoKind; label: string; path: string; form: boolean };
export type SsoRule = { group: string; role: "admin" | ProjectRole; project_id: string | null };
/** One provider: these fields, and those of its kind as text or numbers. */
export type SsoProvider = {
  enabled: boolean;
  rules: SsoRule[];
  secret_set?: boolean;
  [field: string]: unknown;
};
export type SsoSettings = { licensed: boolean; providers: Record<SsoKind, SsoProvider> };
export type SsoTest = { ok: boolean; message: string; member_of: string[] };
/** The OpenID Connect provider every plan has. `by_groups`: groups decide who signs in (a paid feature), not invitations. */
export type OidcSettings = { provider: SsoProvider; by_groups: boolean };
/** Proof that it is the account's owner; for LDAP also who they are in the directory. */
export type SsoConnect = { password?: string; code?: string; directory_username?: string; directory_password?: string };

export type TwoFactor = {
  /** false where KubeiQ sees no password: Google, OpenID Connect, SAML, the master key */
  available: boolean;
  enabled: boolean;
  enabled_at: string | null;
  backup_codes_left: number;
  required: boolean;
};
/** Shown once, while setting up. `qr` holds the rows of the QR code, "1" for a dark square. */
export type TwoFactorSetup = { secret: string; qr: string[] };
export type TwoFactorPolicy = { required: boolean };

export type User = {
  id: string;
  username: string;
  role: Role;
  builtin: boolean;
  /** admin through a company group, so not to be changed here */
  group_admin: boolean;
  auth_provider: AuthProvider;
  created_at: string;
  projects: ProjectAccess[];
  password?: string | null; // only right after it was generated
  /** waiting: someone took this admin invitation at the provider; an admin confirms it was them */
  status?: "invited" | "waiting" | "active";
  waiting_as?: string | null;
  /** who at the identity provider the account belongs to; matched_by: how the invitation's address counted */
  identity?: { subject: string; matched_by: "verified" | "unstated" | "username" | null; since: string } | null;
  last_sign_in?: string | null;
  two_factor: boolean;
};
export type WorkspaceSettings = { show_usage: boolean; namespace_badges: boolean; compact_rows: boolean; confirm_delete: boolean };

/** A personal API token. `token` is its value, only right after it was created. */
export type ApiToken = {
  id: string;
  name: string;
  hint: string;
  created_at: string;
  expires_at: string | null;
  last_used_at: string | null;
  expired: boolean;
  token?: string;
};

/** `invite_with`: how an allowed email signs in without a password, the default first. Empty: they get a password. */
export type InviteWay = "google" | "oidc";
export type Users = { users: User[]; max_users: number | null; plan: string; invite_with: InviteWay[] };

export type ProjectScope = { cluster_id: string; namespaces: string[] };
export type ProjectMember = { user_id: string; role: ProjectRole; username?: string };

export type Project = {
  id: string;
  name: string;
  description: string | null;
  scopes: ProjectScope[];
  members: ProjectMember[];
  /** through their company groups; changed at the identity provider */
  group_members: ProjectMember[];
  created_at: string;
};

export type ProjectInput = Omit<Project, "id" | "created_at" | "group_members">;

export type AuditEvent = {
  id: number;
  created_at: string;
  username: string;
  action: string;
  target: string | null;
  cluster_id: string | null;
  namespace: string | null;
  detail: string | null;
  ok: boolean;
};

export type KindInfo = {
  group: string;
  version: string;
  resource: string;
  kind: string;
  label: string;
  namespaced: boolean;
  verbs: string[];
};
export type KindCategory = { name: string; kinds: KindInfo[] };
export type ContainerState = { name: string; state: "running" | "waiting" | "terminated"; reason: string | null; ready: boolean; restarts: number };
export type RowExtra = {
  tone?: "ok" | "warning" | "bad" | "done";
  status?: string;
  containers?: ContainerState[];
  restarts?: number;
  node?: string | null;
  ip?: string | null;
  cpu?: number | null;
  memory?: number | null;
  cpu_limit?: number | null;
  memory_limit?: number | null;
  cpu_capacity?: number;
  memory_capacity?: number;
  pods?: number;
  pods_capacity?: number;
  roles?: string[];
  taints?: string[];
  unschedulable?: boolean;
  strategy?: string | null;
  images?: string[];
  owner?: string | null;
};
export type ResourceRow = {
  name: string;
  namespace: string | null;
  created: string | null;
  cells: (string | number | boolean | null)[];
  extra?: RowExtra | null;
};
export type ResourceList = {
  columns: { name: string; type: string; description: string }[];
  rows: ResourceRow[];
  truncated: boolean;
};
/** What KubeiQ knows about a popular custom resource (cert-manager, KEDA, Gateway API, ...). */
export type CuratedView = {
  status: string;
  tone: "ok" | "warning" | "bad" | "done";
  summary: string;
  facts: { label: string; value: string }[];
  conditions: { type: string; state: "ok" | "bad" | "waiting"; text: string; message: string | null; since: string | null }[];
  related: { label: string; group: string; version: string; resource: string; namespace: string | null; name: string }[];
};
export type KubeObject = {
  object: Record<string, unknown> & {
    metadata?: {
      name?: string;
      namespace?: string;
      creationTimestamp?: string;
      labels?: Record<string, string>;
      annotations?: Record<string, string>;
      ownerReferences?: { kind: string; name: string }[];
    };
    spec?: Record<string, unknown>;
    status?: Record<string, unknown>;
  };
  yaml: string;
  values_hidden: boolean;
  curated?: CuratedView | null;
  /** `kubectl port-forward` commands. Null for kinds without ports. */
  port_forward: PortForward | null;
};
export type PortForward = {
  ports: { port: number | null; name: string | null; local: number; command: string }[];
  note: string | null;
};

/** How far Helm's own records could be read. */
export type HelmRecords = "read" | "partly" | "refused" | "failed";
export type HelmRelease = {
  name: string;
  namespace: string;
  /** "objects": known only from what it installed, so its status and revisions are unknown. */
  source: "record" | "objects";
  storage: "secrets" | "configmaps" | null;
  status: string | null;
  revision: number | null;
  revisions: number | null;
  changed: string | null;
  charts: { label: string; name: string; version: string | null }[];
  advice: { tone: "critical" | "info"; title: string; text: string; commands: string[] } | null;
};
export type HelmReleaseList = { releases: HelmRelease[]; records: HelmRecords; unchecked: string[]; cut: string[] };
export type HelmRevision = { revision: number; status: string; created: string | null; changed: string | null; rollback: string | null };
export type HelmObject = { group: string; version: string; resource: string; kind: string; namespace: string | null; name: string };
export type HelmReleaseDetail = HelmRelease & {
  records: HelmRecords;
  history: HelmRevision[];
  more_revisions: number;
  objects: HelmObject[];
  more_objects: number;
  commands: { label: string; command: string }[];
  /** Objects were looked for only in the namespaces this user may see. */
  limited: boolean;
  unchecked: string[];
  cut: string[];
};
export type KubeEvent = {
  type: string;
  reason: string;
  message: string;
  count: number;
  last_seen: string | null;
  first_seen?: string | null;
  kind?: string | null;
  name?: string | null;
  namespace?: string | null;
  source?: string | null;
};
export type UsagePoint = { at: string; cpu: number | null; memory: number | null; pods_running: number | null };
export type PodLogs = { container: string; containers: string[]; lines: string[]; truncated: boolean };
export type ObjectRef = {
  group: string;
  version: string;
  resource: string;
  namespace: string | null;
  name: string;
};
export type ClusterAction = ObjectRef & {
  cluster_id: string;
  action: "scale" | "restart" | "delete" | "cordon" | "uncordon" | "trigger" | "suspend" | "resume" | "drain";
  replicas?: number;
  confirm?: string;
};

/** What a change would affect, shown in its confirmation. Never a reason to block the change. */
export type ImpactEffect = {
  tone: "danger" | "warning" | "info";
  text: string;
  objects: { kind: string; name: string; namespace: string | null; detail: string | null }[];
  /** Further objects, not listed. */
  more: number;
  /** Objects in namespaces this user may not see: counted, never named. */
  hidden: number;
};
export type Impact = {
  checked: boolean;
  error: string | null;
  /** False: KubeiQ has no rules for what depends on this kind. */
  known: boolean;
  effects: ImpactEffect[];
  unchecked: string[];
};

export type Measure = {
  /** Null without metrics-server. */
  used: number | null;
  requested: number;
  limit: number;
  /** Containers that set no limit. */
  unlimited: number;
};
export type QuotaItem = { resource: string; used: number; hard: number; unit: "cores" | "bytes" | "count" };
export type LimitRule = {
  name: string;
  type: string;
  resource: string;
  default: string | null;
  default_request: string | null;
  min: string | null;
  max: string | null;
};
export type NamespaceOverview = {
  namespace: string;
  created: string | null;
  terminating: boolean;
  pods: number;
  containers: number;
  cpu: Measure;
  memory: Measure;
  metrics_error: string | null;
  quotas: { name: string; items: QuotaItem[] }[];
  limits: LimitRule[];
  unchecked: string[];
};

export type ApplyResult = { yaml: string; object: Record<string, unknown>; name: string; namespace: string | null; created: boolean; dry_run: boolean };
export type FileListing = { path: string; entries: { name: string; directory: boolean }[]; truncated: boolean };

export type LogAnalysis = {
  summary: string;
  status: "healthy" | "degraded" | "failing";
  errors: { line: number; meaning: string; severity: "critical" | "warning" | "info" }[];
  root_cause: string | null;
  fix_steps: string[];
  commands: string[];
  watch: string[];
};
export type AnalyzedLogs = { pod: string; namespace: string; container: string; previous: boolean; lines: string[]; analysis: LogAnalysis } & AnsweredBy;
export type Conversation = { id: string; cluster_id: string; title: string; created_at: string; updated_at: string };
export type AssistantMessage = { id: number; role: "user" | "assistant"; content: string; steps: string[]; created_at: string } & AnsweredBy;

export type TimelineItem = {
  id: string;
  source: "kubernetes" | "kubeiq";
  type: "Normal" | "Warning";
  reason: string;
  message: string;
  kind: string | null;
  name: string | null;
  namespace: string | null;
  count: number;
  first_seen: string | null;
  last_seen: string | null;
  component: string | null;
  link: string | null;
};
export type PodDot = { name: string; namespace: string; phase: string; tone: "ok" | "warning" | "bad" | "done" };
export type NodeLoad = {
  name: string;
  ready: boolean;
  unschedulable: boolean;
  roles: string[];
  taints: string[];
  pods: PodDot[];
  running: number;
  pending: number;
  failed: number;
  pods_capacity: number;
  cpu_used: number | null;
  cpu_capacity: number;
  cpu_requested: number;
  memory_used: number | null;
  memory_capacity: number;
  memory_requested: number;
  candidate: string | null;
};
export type Distribution = {
  score: number;
  verdict: "Well balanced" | "Moderate" | "Imbalanced";
  average: number;
  nodes: NodeLoad[];
  pending: PodDot[];
  issues: string[];
  metrics: boolean;
};

export type ChannelType = "slack" | "teams" | "discord" | "telegram" | "webhook" | "email";
export type Channel = { id: string; name: string; type: ChannelType; enabled: boolean; config: Record<string, unknown>; secrets: string[]; last_error: string | null };
export type ChannelInput = { id?: string; name: string; type: ChannelType; enabled: boolean; config: Record<string, unknown> };
export type AlertRules = {
  enabled: string[];
  failing_minutes: number;
  event_reasons: string[];
  cooldown_minutes: number;
  quiet_start: number | null;
  quiet_end: number | null;
  ai_summary: boolean; // one AI sentence in each alert
};
export type Notifications = { channels: Channel[]; rules: AlertRules; available: { id: string; label: string }[] };
export type ClusterAlerts = { channels: string[] | null; events: string[] | null };

export type Gauge = { used: number; capacity: number };
export type ClusterHealthState = "healthy" | "degraded" | "unhealthy" | "no-access" | "offline";
export type ClusterSummary = {
  health: ClusterHealthState;
  reason: string | null;
  version: string | null;
  nodes: number | null;
  nodes_ready: number | null;
  namespaces: number | null;
  pods: number | null;
  pods_running: number | null;
  cpu: Gauge | null;
  memory: Gauge | null;
  disk: Gauge | null;
  metrics: boolean;
  metrics_error: string | null;
};
export type SearchHit = ObjectRef & { kind: string };
export type Preferences = Record<string, unknown>;

/** Fired when the backend says the session is gone, so the app can send the user to sign in. */
export const UNAUTHORIZED_EVENT = "kubeiq:unauthorized";

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

export type TrafficState = "denied" | "limited" | "open" | "none" | "partial" | "exempt" | "unknown";
export type TrafficDirection = { state: TrafficState; policies: string[]; note: string | null };
export type WorkloadCoverage = {
  kind: string;
  name: string;
  namespace: string;
  ingress: TrafficDirection;
  egress: TrafficDirection;
  /** Null: the cluster has no Istio. */
  mtls: { state: "strict" | "permissive" | "disabled" | "partial" | "outside" | "unknown"; source: string | null; note: string | null } | null;
};
export type NetworkSummary = {
  enforcement: "enforced" | "not_enforced" | "unknown";
  plugin: string | null;
  enforcement_note: string | null;
  policies: number;
  calico: boolean;
  istio: boolean;
  missing: string[];
};
export type NetworkCoverage = NetworkSummary & { workloads: WorkloadCoverage[] };
export type SecurityNetwork = { summary: NetworkSummary | null; workloads: WorkloadCoverage[] };
export type PolicyRule = { kind: string; name: string; action: string; violations: number; listed: number; audited_at: string | null };
export type SecuritySeverity = "critical" | "high" | "medium" | "low";
export type SecurityTarget = { kind: string; name: string; namespace: string | null };
/** ``access``: the registry asked for credentials, or refused those it got. */
export type FailedImage = { image: string; reason: "access" | "other" };
export type ImageRegistry = { host: string; username: string; password_set: boolean; created_by: string; updated_at: string };
/** The last three are results other tools left in the cluster, which KubeiQ only reads. */
export type SecurityTool =
  | "trivy"
  | "kubescape"
  | "kubelinter"
  | "gatekeeper"
  | "kubeiq"
  | "kube-bench"
  | "trivy-operator"
  | "policy-report"
  | "kubescape-operator";
/** ``version``: of the scanner that reported it. ``by``: the engine a policy report names, such as kyverno. */
export type SecurityCheck = { tool: SecurityTool; id: string; name: string; frameworks: string[]; version?: string; by?: string };
/** Someone accepted it until a date. It stays listed. */
export type SecurityAccepted = { id: string; reason: string; by: string; at: string; until: string; scope: "object" | "namespace" | "image" };
export type SecurityFinding = {
  key: string;
  title: string;
  severity: SecuritySeverity;
  category: "workload" | "access" | "network" | "policy" | "cluster" | "image" | "infrastructure" | "node";
  target: SecurityTarget;
  checks: SecurityCheck[];
  description: string;
  remediation: string;
  fixes: { path: string; value: string }[];
  risk: number;
  reasons: string[];
  /** A manifest check: where it is written. */
  file?: string | null;
  line?: number | null;
  /** Not there in the scan before. */
  new?: boolean;
  accepted?: SecurityAccepted | null;
};
export type ManifestReport = {
  findings: SecurityFinding[];
  checked: number;
  not_checked: { file: string; reason: string }[];
  notes: string[];
  tools: SecurityToolRun[];
};
export type ManifestProblem = { title: string; severity: SecuritySeverity; detail: string; line: number | null };
/** ``added``: not in the YAML it replaces. */
export type ManifestCheck = { added: ManifestProblem[]; present: ManifestProblem[]; compared: boolean };
export type SecurityVulnerability = {
  image: string;
  id: string;
  package: string;
  installed: string;
  fixed: string | null;
  severity: SecuritySeverity;
  title: string;
  url: string | null;
  workloads: SecurityTarget[];
  new?: boolean;
  /** loaded at runtime in one of these workloads; false: in none; null: not known */
  loaded?: boolean | null;
  /** what an uploaded VEX document says about it for this image */
  vex?: "not_affected" | "fixed" | "under_investigation" | "affected" | null;
  vex_note?: string | null;
  scanners?: { tool: SecurityTool; version: string }[];
  accepted?: SecurityAccepted | null;
};
export type SecurityControl = {
  framework: string;
  id: string;
  name: string;
  severity: SecuritySeverity;
  status: "passed" | "failed" | "skipped";
  passed: number;
  failed: number;
  note: string | null;
};
export type SecurityFramework = { name: string; score: number; passed: number; failed: number; skipped: number };
/** ``notes``: absent in scans made before they existed. */
export type SecurityToolRun = { tool: SecurityTool; version: string; ok: boolean; seconds: number; error: string | null; notes?: string[] };
export type SecurityScan = {
  id: string;
  status: "running" | "completed" | "failed";
  step: string | null;
  started_by: string;
  started_at: string;
  finished_at: string | null;
  score: number | null;
  error: string | null;
  trigger: "manual" | "schedule";
};
export type ScanPlan = {
  mode: "off" | "hours" | "daily" | "weekly";
  every: number; // hours
  hour: number;
  weekday: number; // 0 is Monday
  timezone: string;
};
/** ``note``: why there was no scan the last time it was due. */
export type ScanSchedule = ScanPlan & { next_run_at: string | null; note: string | null; note_at: string | null };
export type SecurityStatus = {
  latest: SecurityScan | null;
  last_completed: SecurityScan | null;
  tools: { name: string; version: string; installed: boolean; custom: boolean }[];
  can_scan: boolean;
  schedule: ScanSchedule;
  last_scheduled: SecurityScan | null;
};
export type FixedItem = { kind: "finding" | "vulnerabilities"; title: string; severity: SecuritySeverity; target: SecurityTarget };
export type SecurityChanges = {
  state: "first" | "compared" | "none";
  since: string | null;
  notes: string[]; // what could not be compared, and why
  findings: number;
  vulnerabilities: number;
  critical: number;
  top: SecurityFinding[];
  fixed: FixedItem[];
  fixed_total: number;
};
export type NodeCheck = {
  name: string;
  state: "ok" | "old" | "unreadable" | "waiting" | "missing";
  finished_at: string | null;
  benchmark: string | null;
  passed: number;
  failed: number;
  manual: number;
  note: string | null;
};
export type NodeChecks = {
  /** As of the last scan. */
  scan: {
    state: "not_installed" | "waiting" | "ok" | "old" | "unreadable" | "unknown";
    note: string | null;
    managed: boolean;
    checked_at: string | null;
    nodes: NodeCheck[];
  } | null;
  /** At this moment, or null with the problem. */
  now: {
    installed: boolean;
    suspended: boolean;
    schedule: string | null;
    last_finished_at: string | null;
    nodes: number;
    reported: number;
    waiting: string | null;
  } | null;
  problem: string | null;
  namespace: string;
};
export type RuntimeAlert = {
  id: string;
  source: string;
  title: string;
  level: SecuritySeverity;
  priority: string; // Falco's word
  namespace: string | null;
  pod: string | null;
  workload: SecurityTarget | null;
  facts: Record<string, string>;
  events: { at: string; text: string }[];
  count: number;
  first_seen: string;
  last_seen: string;
  triage: ({ urgency: "now" | "soon" | "unclear" | null; meaning: string; check: string[]; error: string | null } & AnsweredBy) | null;
  asking: boolean;
};
export type PostureSummary = {
  headline: string;
  summary: string;
  priorities: { title: string; why: string; target: string | null }[];
  quick_wins: string[];
} & AnsweredBy;
export type SecurityOverview = {
  scan: SecurityScan;
  cluster_wide: boolean;
  /** Open ones. What someone accepted is counted in ``accepted`` and stays listed. */
  findings: Record<SecuritySeverity, number>;
  vulnerabilities: Record<SecuritySeverity, number>;
  accepted: { findings: number; vulnerabilities: number };
  fixable: number;
  images: number;
  images_failed: FailedImage[];
  frameworks: SecurityFramework[];
  tools: SecurityToolRun[];
  refused: Record<string, number>;
  top: SecurityFinding[];
  history: { at: string; score: number | null; critical: number | null; high: number | null }[];
  ai_summary: PostureSummary | null;
  changes: SecurityChanges | null;
};
export type FindingFix = {
  summary: string;
  patch: Record<string, unknown> | null;
  command: string | null;
  steps: string[];
  caution: string | null;
} & AnsweredBy;

// --- Cluster Cost (ADR 0060). Money is a monthly run-rate in the price sheet's currency. ---

/** What a price rests on: a public list price, generic per-resource rates, the admin's own sheet. */
export type CostBasis = "list" | "generic" | "custom" | "opencost" | "mixed";
export type CostGroup = "namespace" | "workload" | "label" | "node";

export type CostRow = {
  key: string;
  name: string;
  namespace: string | null;
  kind: string | null;
  monthly: number;
  cpu_monthly: number;
  memory_monthly: number;
  gpu_monthly: number;
  storage_monthly: number;
  network_monthly: number;
  cpu_request: number;
  cpu_usage: number | null;
  memory_request: number;
  memory_usage: number | null;
  pods: number;
  basis: CostBasis;
};

export type CostNode = {
  name: string;
  instance: string | null;
  region: string | null;
  provider: string | null;
  spot: boolean;
  basis: CostBasis;
  cores: number;
  memory: number;
  gpus: number;
  monthly: number;
  idle_monthly: number;
  pods: number;
  cpu_requested: number;
  memory_requested: number;
};

export type CostReport = {
  cluster_id: string;
  at: string;
  currency: string;
  source: "kubeiq" | "opencost";
  /** The OpenCost in the cluster, if there is one, and whether its prices are used. */
  opencost: {
    found: boolean; // an admin confirmed one, and it is there
    used: boolean;
    suggested: CostService[]; // what looks like OpenCost; none is read until an admin confirms it
    namespace: string | null;
    name: string | null;
    nodes: number;
    error: string | null;
    grant: string | null;
  };
  group: CostGroup;
  label: string | null;
  whole: boolean;
  monthly: number;
  compute_monthly: number | null;
  storage_monthly: number;
  network_monthly: number;
  idle_monthly: number | null;
  idle_share: number | null;
  accuracy: Partial<Record<CostBasis, number>>;
  metrics: boolean;
  gaps: Record<string, string>;
  rows: CostRow[];
  nodes: CostNode[];
  prices_updated: string;
  notes: string[];
};

export type CostFleet = {
  currency: string;
  monthly: number;
  idle_monthly: number;
  prices_updated: string;
  clusters: {
    cluster_id: string;
    name: string;
    monthly: number | null;
    idle_monthly: number | null;
    idle_share: number | null;
    nodes: number | null;
    basis: CostBasis | null;
    source: "kubeiq" | "opencost";
    error: string | null;
  }[];
};

export type CostConfidence = "high" | "medium" | "low";
export type WasteType =
  | "idle_workload"
  | "abandoned_namespace"
  | "over_requested"
  | "never_ready"
  | "empty_node"
  | "unattached_volume"
  | "unused_claim"
  | "idle_load_balancer"
  | "zero_replicas";
export type WasteFinding = {
  id: string;
  type: WasteType;
  title: string;
  cause: string;
  namespace: string | null;
  kind: string;
  name: string;
  monthly: number;
  confidence: CostConfidence;
  evidence: string[];
  action: string;
  check: string | null; // read-only, shown first
  command: string | null;
  destructive: boolean; // the command stops or deletes something
  basis: CostBasis;
};
export type CostSavings = {
  cluster_id: string;
  currency: string;
  monthly: number;
  idle_monthly: number | null;
  possible_monthly: number;
  by_type: Partial<Record<WasteType, number>>;
  findings: WasteFinding[];
  whole: boolean;
  measured_hours: number;
  notes: string[];
};
/** One resource of one container: CPU in cores, memory in bytes. */
export type SizingAmount = {
  request: number | null;
  limit: number | null;
  recommended: number | null;
  recommended_limit: number | null;
  p95: number | null;
  peak: number | null;
  mean: number | null;
  now: number | null;
};
export type SizingNote = { kind: "oom" | "at_limit" | "jvm" | "python" | "autoscaler" | "short_history" | "first_look" | "no_request"; text: string };
export type Recommendation = {
  id: string;
  namespace: string;
  kind: string;
  name: string;
  container: string;
  pods: number;
  cpu: SizingAmount;
  memory: SizingAmount;
  hours: number;
  samples: number;
  since: string | null;
  source: string;
  confidence: CostConfidence;
  direction: "lower" | "raise" | "mixed";
  monthly: number;
  notes: SizingNote[];
  needs_restart: boolean;
  applicable: boolean;
  blocked: string | null; // why KubeiQ does not apply it yet
};
export type RightSizing = {
  cluster_id: string;
  currency: string;
  source: string;
  measured_hours: number;
  metrics: boolean;
  lower_monthly: number;
  raise_monthly: number;
  recommendations: Recommendation[];
  whole: boolean;
};

export type SizingLine = { container: string; field: string; before: string | null; after: string | null };
export type SizingReview = {
  id: string;
  summary: string;
  namespace: string;
  kind: string;
  name: string;
  lines: SizingLine[];
  before: string;
  after: string;
  owners: { tool: string; text: string }[];
  warnings: string[];
  confirm_name: string | null;
  monthly: number;
  currency: string;
  expires_at: string;
};
export type LedgerEntry = {
  id: string;
  namespace: string;
  kind: string;
  name: string;
  summary: string;
  lines: SizingLine[];
  status: "applying" | "applied" | "kept" | "reverted" | "undone" | "changed" | "gone" | "failed" | "dropped";
  monthly: number;
  saved: number;
  currency: string;
  username: string;
  applied_at: string | null;
  watch_until: string | null;
  ended_at: string | null;
  ended_by: string | null;
  reason: string | null;
  can_undo: boolean;
};
// The two totals count entries in `currency` only; `other_currencies` are listed and not added up.
export type CostLedger = {
  cluster_id: string;
  currency: string;
  in_effect_monthly: number;
  saved: number;
  other_currencies: string[];
  entries: LedgerEntry[];
  confirm_name: string | null;
};

export type SleepHours = { days: number[]; wake_at: string; sleep_at: string; timezone: string; enabled: boolean };
export type SleepSchedule = SleepHours & {
  id: string;
  cluster_id: string;
  namespace: string;
  state: "awake" | "asleep";
  held: { kind: string; name: string; replicas: number }[];
  skipped: { kind: string; name: string; reason: string }[];
  next_change: string | null;
  awake_until: string | null;
  asleep_share: number;
  monthly: number;
  saved: number;
  currency: string;
  paused: string | null;
  username: string;
  created_at: string;
};
export type SleepSchedules = { cluster_id: string; production: boolean; changes: boolean; schedules: SleepSchedule[] };
/** What a schedule would do, read from the cluster now: shown before it is saved. */
export type SleepPreview = {
  asleep_now: boolean;
  next_change: string | null;
  workloads: { kind: string; name: string; replicas: number }[];
  skipped: { kind: string; name: string; reason: string }[];
};
export type CostService = { namespace: string; name: string; port: number };
/** The services of one cluster an admin said KubeiQ may read prices and GPU use from. */
export type CostSources = { opencost: CostService | null; dcgm_namespace: string | null };
/** Something KubeiQ changed in a cluster and means to change back, with the commands that do it by hand. */
export type HeldChange = { product: string; cluster_id: string; what: string; restore: string[] };
export type ChangesSetting = { enabled: boolean; held: HeldChange[] };

export type GpuNode = {
  name: string;
  instance: string | null;
  model: string | null;
  sharing: "whole" | "time_sliced" | "mig";
  gpus: number;
  requested: number;
  monthly: number;
  unallocated_monthly: number;
  basis: CostBasis;
};
export type GpuWorkload = {
  namespace: string;
  kind: string;
  name: string;
  role: "notebook" | "model_server" | "training" | "other";
  gpus: number;
  pods: number;
  monthly: number;
  since: string | null;
  reading: { percent: number; memory_gb: number } | null;
  flags: ("idle" | "notebook" | "pending" | "oom")[];
};
export type GpuWaiting = { namespace: string; name: string; queue: string | null; gpus: number; reason: string; since: string | null };
export type GpuReport = {
  cluster_id: string;
  currency: string;
  gpus: number;
  requested: number;
  monthly: number;
  unallocated_monthly: number;
  idle_monthly: number;
  nodes: GpuNode[];
  workloads: GpuWorkload[];
  waiting: GpuWaiting[];
  // "found": exporter pods exist and no admin has confirmed their namespace, so none is read.
  dcgm: { state: "none" | "found" | "read" | "forbidden" | "error"; namespace: string | null; suggested: string[]; exporters: number; grant: string | null };
  kueue: boolean;
};
export type ScalingAdvice = {
  kind: string;
  tone: "blocks" | "limits" | "info";
  title: string;
  text: string;
  todo: string;
  objects: { kind: string; namespace: string | null; name: string }[];
  more: number;
  nodes: string[];
  monthly: number;
};
export type CostAutoscaling = {
  cluster_id: string;
  currency: string;
  autoscaler: "karpenter" | "cluster_autoscaler" | "none";
  idle_monthly: number;
  idle_share: number;
  advice: ScalingAdvice[];
};

export type CostBudget = {
  id: string;
  name: string;
  cluster_id: string;
  namespace: string | null;
  monthly: number;
  currency: string;
  spent: number;
  forecast: number;
  run_rate: number;
  seen_days: number;
  elapsed_days: number;
  month_days: number;
  state: "ok" | "near" | "forecast" | "over" | "unknown"; // unknown: set in another currency than the price sheet
  sheet_currency: string | null;
};
export type CostAlertSettings = { anomaly_percent: number; anomaly_min_daily: number; digest_weekday: number; digest_hour: number };

export type CostTrend = { currency: string; points: { day: string; cost: number; hours: number; idle: number | null }[] };

export type PriceSheet = {
  currency: string;
  usd_rate: number;
  mode: "auto" | "custom";
  cpu_core_hour: number;
  memory_gb_hour: number;
  gpu_hour: number;
  storage_gb_month: number;
  load_balancer_hour: number;
  discount: number;
  spot_discount: number;
  instances: Record<string, number>;
  storage_classes: Record<string, number>;
  opencost: boolean;
};

export type PriceTableInfo = { updated: string; prices: number; loaded: boolean; providers: Record<string, number> };
export type CostPrices = { sheet: PriceSheet; table: PriceTableInfo; shipped: PriceTableInfo };

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      cache: "no-store",
      credentials: "include",
      ...init,
      headers: { "content-type": "application/json", ...init?.headers },
    });
  } catch {
    throw new ApiError("Cannot reach the KubeiQ backend. Is it running?", 0);
  }
  if (!response.ok) {
    let detail = `Request failed (${response.status})`;
    try {
      const body = await response.json();
      if (typeof body.detail === "string") detail = body.detail;
      // FastAPI validation errors are a list; show the first message, not a bare status code.
      else if (Array.isArray(body.detail) && body.detail[0]?.msg)
        detail = `${body.detail[0].msg}: ${(body.detail[0].loc ?? []).slice(1).join(".")}`;
    } catch {
      // keep the generic message
    }
    if (response.status === 401 && !path.startsWith("/api/v1/auth/")) {
      window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
    }
    throw new ApiError(detail, response.status);
  }
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

export type UpgradeLevel = "blocker" | "warning" | "info" | "ok";
export type UpgradeReport = {
  cluster_id: string;
  current: string;
  current_full: string;
  target: string;
  targets: string[];
  ready: boolean;
  apis: {
    level: UpgradeLevel;
    kind: string;
    namespace: string | null;
    name: string;
    api_version: string;
    removed_in: string;
    replacement: string | null;
    writers: { manager: string; api_version: string; at: string | null }[];
    advice: string;
    command: string | null;
  }[];
  api_calls: { level: UpgradeLevel; api_version: string; resource: string; removed_in: string | null; replacement: string | null }[];
  addons: { level: UpgradeLevel; id: string; name: string; version: string | null; image: string; where: string; summary: string; link: string | null }[];
  nodes: { level: UpgradeLevel; summary: string; nodes: string[]; count: number }[];
  support: {
    provider: string | null;
    level: UpgradeLevel;
    summary: string;
    standard_until: string | null;
    extended_until: string | null;
    extra_per_month: number | null;
    link: string | null;
    as_of: string | null; // set only when the bundled provider dates are turned on
  };
  unknown: { what: string; why: string }[];
  apis_cover: string;
  data_checked: string; // the day the list was read against apis_source
  apis_source: string;
  scanned_objects: number;
  truncated: boolean;
};

export type MetricMeasure = "cpu" | "memory" | "throttling" | "restarts" | "network_errors";
export type MetricSeries = { labels: Record<string, string>; points: [number, number][] };
export type MetricHistory = { what: MetricMeasure; unit: string; query: string; series: MetricSeries[]; truncated: boolean };
/** Where a cluster's Prometheus-compatible metrics are: an address, or a Service in the cluster. */
export type MetricsConfig = {
  mode: "url" | "service";
  url?: string | null;
  namespace?: string | null;
  service?: string | null;
  port?: number | null;
  scheme?: "http" | "https";
  path_prefix?: string;
  auth?: "none" | "bearer" | "basic";
  username?: string | null;
  headers?: Record<string, string>;
};
export type MetricsSource = { config: MetricsConfig; secret_set: boolean; updated_at: string | null; updated_by: string | null };
export type MetricsCandidate = { namespace: string; service: string; port: number; product: string };
export type MetricsTest = { ok: boolean; detail: string | null; targets: number; containers: boolean; throttling: boolean; kube_state: boolean };

const encodeCluster = (id: string) => id.split("/").map(encodeURIComponent).join("/");

export const json = (method: string, body?: unknown): RequestInit => ({
  method,
  body: body === undefined ? undefined : JSON.stringify(body),
});

export const query = (params: Record<string, string | number | boolean | null | undefined>) =>
  Object.entries(params)
    .filter(([, v]) => v !== null && v !== undefined && v !== "")
    .map(([k, v]) => `${k}=${encodeURIComponent(String(v))}`)
    .join("&");

export const api = {
  me: () => request<Me>("/api/v1/auth/me"),
  login: (username: string, password: string) =>
    request<Me | { two_factor_required: true }>("/api/v1/auth/login", json("POST", { username, password })),
  /** The second step. The first one left a short-lived cookie that says who is signing in. */
  loginCode: (code: string) => request<Me>("/api/v1/auth/login/code", json("POST", { code })),
  logout: () => request<void>("/api/v1/auth/logout", json("POST")),
  signInMethods: () => request<{ google: boolean; sso: SsoOption[]; hosted?: boolean }>("/api/v1/auth/providers"),
  directoryLogin: (username: string, password: string) =>
    request<Me | { two_factor_required: true }>("/api/v1/auth/sso/ldap/login", json("POST", { username, password })),
  connectSso: (kind: SsoKind, proof: SsoConnect) =>
    request<{ url: string | null }>(`/api/v1/me/sso/${kind}/connect`, json("POST", proof)),
  oidcSettings: () => request<OidcSettings>("/api/v1/settings/oidc"),
  saveOidc: (body: Record<string, unknown>) => request<OidcSettings>("/api/v1/settings/oidc", json("PUT", body)),
  testOidc: (settings: Record<string, unknown>) =>
    request<{ ok: boolean; message: string }>("/api/v1/settings/oidc/test", json("POST", { settings })),
  ssoSettings: () => request<SsoSettings>("/api/v1/settings/sso"),
  saveSso: (kind: SsoKind, body: Record<string, unknown>) =>
    request<SsoSettings>(`/api/v1/settings/sso/${kind}`, json("PUT", body)),
  testSso: (kind: SsoKind, settings: Record<string, unknown>, username?: string) =>
    request<SsoTest>(`/api/v1/settings/sso/${kind}/test`, json("POST", { settings, username: username || null })),
  googleSettings: () => request<GoogleSettings>("/api/v1/settings/google"),
  saveGoogleSettings: (body: GoogleSettingsInput) =>
    request<GoogleSettings>("/api/v1/settings/google", json("PUT", body)),
  changePassword: (current: string, next: string) =>
    request<void>("/api/v1/auth/password", json("POST", { current, new: next })),
  twoFactor: () => request<TwoFactor>("/api/v1/me/two-factor"),
  startTwoFactor: (password: string) =>
    request<TwoFactorSetup>("/api/v1/me/two-factor/setup", json("POST", { password })),
  confirmTwoFactor: (code: string) =>
    request<{ codes: string[] }>("/api/v1/me/two-factor/confirm", json("POST", { code })),
  newBackupCodes: (password: string, code: string) =>
    request<{ codes: string[] }>("/api/v1/me/two-factor/backup-codes", json("POST", { password, code })),
  turnOffTwoFactor: (password: string, code: string) =>
    request<void>("/api/v1/me/two-factor/off", json("POST", { password, code })),
  twoFactorPolicy: () => request<TwoFactorPolicy>("/api/v1/settings/two-factor"),
  saveTwoFactorPolicy: (required: boolean) =>
    request<TwoFactorPolicy>("/api/v1/settings/two-factor", json("PUT", { required })),
  confirmFirstSignIn: (userId: string) => request<void>(`/api/v1/users/${userId}/first-sign-in`, json("POST", {})),
  refuseFirstSignIn: (userId: string) => request<void>(`/api/v1/users/${userId}/first-sign-in`, json("DELETE")),
  resetTwoFactor: (userId: string) => request<void>(`/api/v1/users/${userId}/two-factor`, json("DELETE")),
  apiTokens: () => request<ApiToken[]>("/api/v1/me/tokens"),
  createApiToken: (name: string, expires_days: number | null) =>
    request<ApiToken>("/api/v1/me/tokens", json("POST", { name, expires_days })),
  revokeApiToken: (id: string) => request<void>(`/api/v1/me/tokens/${id}`, json("DELETE")),
  users: () => request<Users>("/api/v1/users"),
  inviteUser: (body: { email: string; role: InviteRole; project_id?: string; sign_in?: InviteWay }) =>
    request<User>("/api/v1/users/invite", json("POST", body)),
  createUser: (body: { username: string; role: Role; password?: string }) =>
    request<User>("/api/v1/users", json("POST", body)),
  updateUser: (id: string, body: { role?: Role; reset_password?: boolean; company_sign_in?: boolean }) =>
    request<User>(`/api/v1/users/${id}`, json("PATCH", body)),
  deleteUser: (id: string) => request<void>(`/api/v1/users/${id}`, json("DELETE")),
  roles: () => request<Roles>("/api/v1/roles"),
  createRole: (body: RoleInput) => request<ProjectRoleInfo>("/api/v1/roles", json("POST", body)),
  updateRole: (id: string, body: RoleInput) => request<ProjectRoleInfo>(`/api/v1/roles/${id}`, json("PUT", body)),
  deleteRole: (id: string) => request<void>(`/api/v1/roles/${id}`, json("DELETE")),
  projects: () => request<Project[]>("/api/v1/projects"),
  createProject: (body: ProjectInput) => request<Project>("/api/v1/projects", json("POST", body)),
  updateProject: (id: string, body: ProjectInput) =>
    request<Project>(`/api/v1/projects/${id}`, json("PUT", body)),
  deleteProject: (id: string) => request<void>(`/api/v1/projects/${id}`, json("DELETE")),
  audit: (limit = 100) => request<AuditEvent[]>(`/api/v1/audit?limit=${limit}`),
  health: (signal?: AbortSignal) => request<Health>("/healthz", { signal }),
  /** Clusters in the signed-in user's projects (ADR 0012). */
  clusters: () => request<Cluster[]>("/api/v1/clusters"),
  /** Admins: every connected cluster, also those not in a project yet. */
  allClusters: () => request<Cluster[]>("/api/v1/clusters?all=true"),
  plan: () => request<Plan>("/api/v1/plan"),
  plans: () => request<PlanMatrix>("/api/v1/plans"),
  saveLicense: (key: string) => request<License>("/api/v1/settings/license", json("PUT", { key })),
  removeLicense: () => request<void>("/api/v1/settings/license", json("DELETE")),
  /** Open incidents and the ones resolved in the last `hours`, within the caller's access. */
  incidents: (hours = 24) => request<WatchIncident[]>(`/api/v1/incidents?hours=${hours}`),
  /** An empty note removes it. */
  saveNote: (id: string, note: string) =>
    request<Episode>(`/api/v1/memory/${encodeURIComponent(id)}/note`, json("PUT", { note })),
  memorySettings: () => request<{ days: number }>("/api/v1/memory/settings"),
  saveMemorySettings: (days: number) =>
    request<{ days: number }>("/api/v1/memory/settings", json("PUT", { days })),
  ruleCandidates: () => request<RuleCandidate[]>("/api/v1/memory/candidates"),
  dismissCandidate: (cluster_id: string, signature: string) =>
    request<void>("/api/v1/memory/candidates/dismiss", json("POST", { cluster_id, signature })),
  watch: () => request<WatchStatus>("/api/v1/watch"),
  saveWatch: (body: WatchSettings) => request<WatchStatus>("/api/v1/watch", json("PUT", body)),
  clusterSummary: (clusterId: string) =>
    request<ClusterSummary>(`/api/v1/clusters/${encodeCluster(clusterId)}/summary`),
  upgradeReport: (clusterId: string, target: string | null) =>
    request<UpgradeReport>(`/api/v1/upgrades?${query({ cluster_id: clusterId, target })}`),
  metricsStatus: (clusterId: string) => request<{ connected: boolean }>(`/api/v1/metrics/status?${query({ cluster_id: clusterId })}`),
  metricHistory: (clusterId: string, opts: { namespace: string; pod: string; owner: "pod" | "workload"; what: MetricMeasure; minutes: number }) =>
    request<MetricHistory>(`/api/v1/metrics/history?${query({ cluster_id: clusterId, ...opts })}`),
  metricsSource: (clusterId: string) => request<MetricsSource | null>(`/api/v1/metrics/source?${query({ cluster_id: clusterId })}`),
  metricsCandidates: (clusterId: string) => request<MetricsCandidate[]>(`/api/v1/metrics/discover?${query({ cluster_id: clusterId })}`),
  saveMetricsSource: (clusterId: string, body: { config: MetricsConfig; secret?: string | null }) =>
    request<MetricsSource>(`/api/v1/metrics/source?${query({ cluster_id: clusterId })}`, json("PUT", body)),
  testMetricsSource: (clusterId: string, body: { config: MetricsConfig; secret?: string | null }) =>
    request<MetricsTest>(`/api/v1/metrics/source/test?${query({ cluster_id: clusterId })}`, json("POST", body)),
  removeMetricsSource: (clusterId: string) => request<void>(`/api/v1/metrics/source?${query({ cluster_id: clusterId })}`, json("DELETE")),
  usage: (clusterId: string, hours = 24) =>
    request<UsagePoint[]>(`/api/v1/clusters/${encodeCluster(clusterId)}/usage?hours=${hours}`),
  feed: (clusterId: string, opts: { namespace?: string | null; warnings?: boolean; limit?: number } = {}) =>
    request<KubeEvent[]>(`/api/v1/manager/feed?${query({ cluster_id: clusterId, ...opts })}`),
  aiStatus: () => request<{ enabled: boolean }>("/api/v1/ai/status"),
  analyzeLogs: (body: { cluster_id: string; namespace: string; pod: string; container?: string; previous: boolean }) =>
    request<AnalyzedLogs>("/api/v1/ai/logs/analyze", json("POST", body)),
  conversations: (clusterId: string) =>
    request<Conversation[]>(`/api/v1/ai/conversations?${query({ cluster_id: clusterId })}`),
  createConversation: (clusterId: string) =>
    request<Conversation>("/api/v1/ai/conversations", json("POST", { cluster_id: clusterId })),
  conversation: (id: string) =>
    request<Conversation & { messages: AssistantMessage[] }>(`/api/v1/ai/conversations/${id}`),
  renameConversation: (id: string, title: string) =>
    request<Conversation>(`/api/v1/ai/conversations/${id}`, json("PATCH", { title })),
  deleteConversation: (id: string) => request<void>(`/api/v1/ai/conversations/${id}`, json("DELETE")),
  suggestions: (clusterId: string) => request<string[]>(`/api/v1/ai/suggestions?${query({ cluster_id: clusterId })}`),
  timeline: (clusterId: string, namespace: string | null) =>
    request<TimelineItem[]>(`/api/v1/insights/timeline?${query({ cluster_id: clusterId, namespace })}`),
  securityStatus: (clusterId: string) => request<SecurityStatus>(`/api/v1/security/status?${query({ cluster_id: clusterId })}`),
  startSecurityScan: (clusterId: string) => request<SecurityScan>("/api/v1/security/scans", json("POST", { cluster_id: clusterId })),
  saveSecuritySchedule: (clusterId: string, body: ScanPlan) =>
    request<ScanSchedule>("/api/v1/security/schedule", json("PUT", { cluster_id: clusterId, ...body })),
  securityNodes: (clusterId: string) => request<NodeChecks>(`/api/v1/security/nodes?${query({ cluster_id: clusterId })}`),
  nodeChecksInstall: (clusterId: string, image?: string) =>
    request<{ command: string; complete: boolean }>(`/api/v1/security/nodes/install?${query({ cluster_id: clusterId, image })}`),
  securityRuntime: (clusterId: string) =>
    request<{ connected: boolean; alerts: RuntimeAlert[] }>(`/api/v1/security/runtime?${query({ cluster_id: clusterId })}`),
  securityOverview: (clusterId: string) => request<SecurityOverview>(`/api/v1/security/overview?${query({ cluster_id: clusterId })}`),
  securityFindings: (clusterId: string) => request<SecurityFinding[]>(`/api/v1/security/findings?${query({ cluster_id: clusterId })}`),
  securityVulnerabilities: (clusterId: string) =>
    request<SecurityVulnerability[]>(`/api/v1/security/vulnerabilities?${query({ cluster_id: clusterId })}`),
  securityControls: (clusterId: string) => request<SecurityControl[]>(`/api/v1/security/controls?${query({ cluster_id: clusterId })}`),
  checkManifest: (yaml: string) => request<ManifestReport>("/api/v1/security/manifests/check", json("POST", { yaml })),
  uploadManifest: (file: File) =>
    request<ManifestReport>(`/api/v1/security/manifests/upload?${query({ name: file.name })}`, {
      method: "POST",
      body: file,
      headers: { "content-type": "application/octet-stream" },
    }),
  checkEdit: (body: { cluster_id: string; namespace: string | null; yaml: string; before?: string }) =>
    request<ManifestCheck>("/api/v1/manager/check", json("POST", body)),
  securityNetwork: (clusterId: string) => request<SecurityNetwork>(`/api/v1/security/network?${query({ cluster_id: clusterId })}`),
  securityPolicies: (clusterId: string) => request<PolicyRule[]>(`/api/v1/security/policies?${query({ cluster_id: clusterId })}`),
  securitySummary: (clusterId: string) => request<PostureSummary>("/api/v1/security/summary", json("POST", { cluster_id: clusterId })),
  securityFix: (clusterId: string, key: string) => request<FindingFix>("/api/v1/security/fix", json("POST", { cluster_id: clusterId, key })),
  costReport: (clusterId: string, group: CostGroup, label?: string | null) =>
    request<CostReport>(`/api/v1/cost/report?${query({ cluster_id: clusterId, group, label: group === "label" ? label : null })}`),
  costLabels: (clusterId: string) => request<string[]>(`/api/v1/cost/labels?${query({ cluster_id: clusterId })}`),
  costFleet: () => request<CostFleet>("/api/v1/cost/fleet"),
  costTrend: (clusterId: string, days = 30) => request<CostTrend>(`/api/v1/cost/trend?${query({ cluster_id: clusterId, days })}`),
  costSavings: (clusterId: string) => request<CostSavings>(`/api/v1/cost/savings?${query({ cluster_id: clusterId })}`),
  costRightSizing: (clusterId: string) => request<RightSizing>(`/api/v1/cost/rightsizing?${query({ cluster_id: clusterId })}`),
  reviewRightSizing: (body: { cluster_id: string; namespace: string; kind: string; name: string }) =>
    request<SizingReview>("/api/v1/cost/rightsizing/review", json("POST", body)),
  applyCostChange: (id: string, watchMinutes: number, confirm?: string) =>
    request<LedgerEntry>(`/api/v1/cost/changes/${encodeURIComponent(id)}/apply`, json("POST", { watch_minutes: watchMinutes, confirm })),
  undoCostChange: (id: string, confirm?: string) => request<LedgerEntry>(`/api/v1/cost/changes/${encodeURIComponent(id)}/undo`, json("POST", { confirm })),
  costLedger: (clusterId: string) => request<CostLedger>(`/api/v1/cost/ledger?${query({ cluster_id: clusterId })}`),
  costSleep: (clusterId: string) => request<SleepSchedules>(`/api/v1/cost/sleep?${query({ cluster_id: clusterId })}`),
  addCostSleep: (body: SleepHours & { cluster_id: string; namespace: string }) => request<SleepSchedule>("/api/v1/cost/sleep", json("POST", body)),
  saveCostSleep: (id: string, body: SleepHours & { cluster_id: string; namespace: string }) =>
    request<SleepSchedule>(`/api/v1/cost/sleep/${encodeURIComponent(id)}`, json("PUT", body)),
  previewCostSleep: (body: SleepHours & { cluster_id: string; namespace: string }) => request<SleepPreview>("/api/v1/cost/sleep/preview", json("POST", body)),
  costSources: (clusterId: string) => request<CostSources>(`/api/v1/cost/sources?${query({ cluster_id: clusterId })}`),
  saveCostSources: (clusterId: string, sources: CostSources) => request<CostSources>("/api/v1/cost/sources", json("PUT", { cluster_id: clusterId, ...sources })),
  wakeCostSleep: (id: string, hours: number) => request<SleepSchedule>(`/api/v1/cost/sleep/${encodeURIComponent(id)}/wake`, json("POST", { hours })),
  removeCostSleep: (id: string) => request<void>(`/api/v1/cost/sleep/${encodeURIComponent(id)}`, { method: "DELETE" }),
  costGpu: (clusterId: string) => request<GpuReport>(`/api/v1/cost/gpu?${query({ cluster_id: clusterId })}`),
  costAutoscaling: (clusterId: string) => request<CostAutoscaling>(`/api/v1/cost/autoscaling?${query({ cluster_id: clusterId })}`),
  costBudgets: (clusterId: string) => request<CostBudget[]>(`/api/v1/cost/budgets?${query({ cluster_id: clusterId })}`),
  addCostBudget: (body: { name: string; cluster_id: string; namespace: string | null; monthly: number }) => request<CostBudget>("/api/v1/cost/budgets", json("POST", body)),
  removeCostBudget: (id: string) => request<void>(`/api/v1/cost/budgets/${encodeURIComponent(id)}`, { method: "DELETE" }),
  costAlerts: () => request<CostAlertSettings>("/api/v1/cost/alerts"),
  saveCostAlerts: (body: CostAlertSettings) => request<CostAlertSettings>("/api/v1/cost/alerts", json("PUT", body)),
  costPrices: () => request<CostPrices>("/api/v1/cost/prices"),
  saveCostPrices: (sheet: PriceSheet) => request<CostPrices>("/api/v1/cost/prices", json("PUT", sheet)),
  loadPriceTable: (file: File) =>
    request<CostPrices>("/api/v1/cost/prices/table", { method: "POST", body: file, headers: { "content-type": "application/octet-stream" } }),
  forgetPriceTable: () => request<CostPrices>("/api/v1/cost/prices/table", { method: "DELETE" }),
  distribution: (clusterId: string, namespace: string | null) =>
    request<Distribution>(`/api/v1/insights/distribution?${query({ cluster_id: clusterId, namespace })}`),
  workspace: () => request<WorkspaceSettings>("/api/v1/me/workspace"),
  saveWorkspace: (body: WorkspaceSettings) => request<WorkspaceSettings>("/api/v1/settings/general", json("PUT", body)),
  danger: (action: "clear-activity" | "remove-clusters" | "reset", confirm: string) =>
    request<void>(`/api/v1/settings/danger/${action}`, json("POST", { confirm })),
  notifications: () => request<Notifications>("/api/v1/settings/notifications"),
  saveChannel: (body: ChannelInput) => request<Notifications>("/api/v1/settings/notifications/channels", json("POST", body)),
  deleteChannel: (id: string) => request<Notifications>(`/api/v1/settings/notifications/channels/${id}`, json("DELETE")),
  saveAlertRules: (body: AlertRules) => request<Notifications>("/api/v1/settings/notifications/rules", json("PUT", body)),
  testChannel: (id: string) => request<TestResult>("/api/v1/settings/notifications/test", json("POST", { channel_id: id })),
  registries: () => request<ImageRegistry[]>("/api/v1/settings/registries"),
  saveRegistry: (body: { host: string; username: string; password?: string }) =>
    request<ImageRegistry>("/api/v1/settings/registries", json("PUT", body)),
  removeRegistry: (host: string) => request<void>(`/api/v1/settings/registries/${encodeURIComponent(host)}`, json("DELETE")),
  chatBot: () => request<ChatBot>("/api/v1/settings/chat-bot"),
  saveChatBot: (body: ChatBotInput) => request<ChatBot>("/api/v1/settings/chat-bot", json("PUT", body)),
  chatLinkCode: () => request<{ code: string; command: string; expires_in_seconds: number }>("/api/v1/chat/link-code", json("POST")),
  chatLinks: () => request<ChatLink[]>("/api/v1/chat/links"),
  removeChatLink: (id: string) => request<void>(`/api/v1/chat/links/${encodeURIComponent(id)}`, { method: "DELETE" }),
  alertSources: () => request<AlertSource[]>("/api/v1/settings/alert-sources"),
  createAlertSource: (body: AlertSourceInput) => request<AlertSource>("/api/v1/settings/alert-sources", json("POST", body)),
  saveAlertSource: (id: string, body: AlertSourceInput) => request<AlertSource>(`/api/v1/settings/alert-sources/${id}`, json("PUT", body)),
  replaceAlertSecret: (id: string) => request<AlertSource>(`/api/v1/settings/alert-sources/${id}/secret`, json("POST")),
  deleteAlertSource: (id: string) => request<void>(`/api/v1/settings/alert-sources/${id}`, json("DELETE")),
  sourceAlerts: (id: string) => request<SourceAlert[]>(`/api/v1/settings/alert-sources/${id}/alerts`),
  /** Alerts of the last day, or those of one investigation: only what the reader may see. */
  alerts: (investigationId?: string) => request<IntakeAlert[]>(`/api/v1/alerts?${query({ investigation_id: investigationId })}`),
  clusterAlerts: (clusterId: string) => request<ClusterAlerts>(`/api/v1/settings/clusters/alerts?${query({ cluster_id: clusterId })}`),
  saveClusterAlerts: (clusterId: string, body: ClusterAlerts) =>
    request<ClusterAlerts>("/api/v1/settings/clusters/alerts", json("PUT", { cluster_id: clusterId, ...body })),
  searchAudit: (params: Record<string, string | number | undefined>) =>
    request<{ items: AuditEvent[]; total: number }>(`/api/v1/audit/search?${query(params)}`),
  activitySettings: () => request<ActivitySettings>("/api/v1/settings/activity"),
  saveActivityRetention: (days: number | null) => request<ActivitySettings>("/api/v1/settings/activity/retention", json("PUT", { days })),
  saveActivityStream: (body: ActivityStreamInput) => request<ActivitySettings>("/api/v1/settings/activity/stream", json("PUT", body)),
  removeActivityReceiver: () => request<ActivitySettings>("/api/v1/settings/activity/stream/webhook", json("DELETE")),
  testActivityStream: () => request<{ ok: boolean; error: string | null }>("/api/v1/settings/activity/stream/test", json("POST")),
  preferences: () => request<Preferences>("/api/v1/me/preferences"),
  savePreference: (key: string, value: unknown) =>
    request<void>(`/api/v1/me/preferences/${key}`, json("PUT", value)),
  search: (clusterId: string, q: string, signal?: AbortSignal) =>
    request<SearchHit[]>(`/api/v1/manager/search?${query({ cluster_id: clusterId, q })}`, { signal }),
  namespaces: (clusterId: string) =>
    request<string[]>(`/api/v1/clusters/${encodeCluster(clusterId)}/namespaces`),
  startInvestigation: (clusterId: string, namespace: string | null) =>
    request<InvestigationSummary>("/api/v1/investigations", {
      method: "POST",
      body: JSON.stringify({ cluster_id: clusterId, namespace }),
    }),
  investigation: (id: string) => request<Investigation>(`/api/v1/investigations/${id}`),
  /** Newest first; pass the last item's created_at as `before` for the next page. */
  investigations: (limit = 20, before?: string) =>
    request<InvestigationSummary[]>(
      `/api/v1/investigations?limit=${limit}${before ? `&before=${encodeURIComponent(before)}` : ""}`,
    ),
  /** The same list for one cluster (or all of them when `clusterId` is null). */
  investigationHistory: (clusterId: string | null, limit = 20, before?: string) =>
    request<InvestigationSummary[]>(`/api/v1/investigations?${query({ cluster_id: clusterId, limit, before })}`),
  report: (investigationId: string, incidentId: string | null) =>
    request<IncidentReport>(`/api/v1/investigations/${investigationId}/report?${query({ incident_id: incidentId })}`),
  chat: (investigationId: string, incidentId: string) =>
    request<ChatThread>(
      `/api/v1/investigations/${investigationId}/chat?${query({ incident_id: incidentId })}`,
    ),
  providers: () => request<Provider[]>("/api/v1/settings/providers"),
  aiSettings: () => request<AISettings>("/api/v1/settings/ai"),
  saveAISettings: (body: AIChoices) => request<AISettings>("/api/v1/settings/ai", json("PUT", body)),
  addAIConnection: (body: AIConnectionInput) => request<AISettings>("/api/v1/settings/ai/connections", json("POST", body)),
  updateAIConnection: (id: string, body: AIConnectionInput) =>
    request<AISettings>(`/api/v1/settings/ai/connections/${id}`, json("PUT", body)),
  removeAIConnection: (id: string) => request<AISettings>(`/api/v1/settings/ai/connections/${id}`, json("DELETE")),
  testAIConnection: (id: string) => request<TestResult>(`/api/v1/settings/ai/connections/${id}/test`, json("POST")),
  testAIValues: (body: AIConnectionInput & { id?: string }) =>
    request<TestResult>("/api/v1/settings/ai/connections/test", json("POST", body)),
  aiUsage: (days: number) => request<AIUsage>(`/api/v1/settings/ai/usage?days=${days}`),
  kubeconfigs: () => request<StoredKubeconfig[]>("/api/v1/settings/kubeconfigs"),
  addKubeconfig: (name: string, content: string) =>
    request<StoredKubeconfig>("/api/v1/settings/kubeconfigs", {
      method: "POST",
      body: JSON.stringify({ name, content }),
    }),
  // force: remove it even though KubeiQ could not give back what it holds in its clusters.
  deleteKubeconfig: (id: string, force = false) =>
    request<void>(`/api/v1/settings/kubeconfigs/${id}${force ? "?force=true" : ""}`, { method: "DELETE" }),
  about: () => request<About>("/api/v1/settings/about"),
  gke: () => request<GkeSettings>("/api/v1/settings/gke"),
  putGke: (projects: GkeProject[]) =>
    request<GkeSettings>("/api/v1/settings/gke", { method: "PUT", body: JSON.stringify({ projects }) }),
  checkGke: (project: GkeProject) =>
    request<GkeProjectCheck>("/api/v1/settings/gke/check", json("POST", project)),
  eks: () => request<EksSettings>("/api/v1/settings/eks"),
  putEks: (scopes: EksScope[]) => request<EksSettings>("/api/v1/settings/eks", json("PUT", { scopes })),
  checkEks: (scope: EksScope) => request<CloudCheck>("/api/v1/settings/eks/check", json("POST", scope)),
  aks: () => request<AksSettings>("/api/v1/settings/aks"),
  putAks: (scopes: AksScope[]) => request<AksSettings>("/api/v1/settings/aks", json("PUT", { scopes })),
  checkAks: (scope: AksScope) => request<CloudCheck>("/api/v1/settings/aks/check", json("POST", scope)),
  /** `replaces`: Fix a cluster KubeiQ cannot use; the new one takes its place in its projects. */
  createConnectCode: (projectId: string | null, replaces?: string) =>
    request<ConnectCode>(
      "/api/v1/connect/codes",
      json("POST", { project_id: projectId, replaces: replaces ?? null }),
    ),
  /** Probe one cluster now (Test). */
  cluster: (clusterId: string) => request<Cluster>(`/api/v1/clusters/${encodeCluster(clusterId)}`),
  saveClusterMeta: (clusterId: string, body: ClusterMeta) =>
    request<ClusterMeta>("/api/v1/settings/clusters/meta", json("PUT", { cluster_id: clusterId, ...body })),
  testTokenCluster: (body: TokenClusterInput) =>
    request<ClusterProbe>("/api/v1/settings/token-clusters/test", json("POST", body)),
  addTokenCluster: (body: TokenClusterInput) =>
    request<ClusterProbe>("/api/v1/settings/token-clusters", json("POST", body)),
  updateTokenCluster: (body: TokenClusterInput) =>
    request<ClusterProbe>(`/api/v1/settings/token-clusters/${body.name}`, json("PUT", body)),
  deleteTokenCluster: (name: string, force = false) =>
    request<void>(`/api/v1/settings/token-clusters/${name}${force ? "?force=true" : ""}`, json("DELETE")),
  hideCluster: (clusterId: string, hidden: boolean) =>
    request<void>("/api/v1/settings/clusters/hidden", json("PUT", { cluster_id: clusterId, hidden })),
  /** Admins: every connected cluster, without probing them (fast). */
  connectedClusters: () => request<Cluster[]>("/api/v1/clusters?all=true&check=false"),
  connectStatus: (id: string) => request<ConnectStatus>(`/api/v1/connect/codes/${id}`),
  agentClusters: () => request<AgentCluster[]>("/api/v1/agent/clusters"),
  addAgentCluster: (name: string, projectId: string | null) =>
    request<AgentCode>("/api/v1/agent/clusters", json("POST", { name, project_id: projectId })),
  agentCode: (name: string) => request<AgentCode>(`/api/v1/agent/clusters/${name}/code`, json("POST", {})),
  revokeAgent: (name: string) => request<AgentCluster>(`/api/v1/agent/clusters/${name}/revoke`, json("POST", {})),
  deleteAgentCluster: (name: string, force = false) => request<void>(`/api/v1/agent/clusters/${name}${force ? "?force=true" : ""}`, json("DELETE")),
  kinds: (clusterId: string) =>
    request<KindCategory[]>(`/api/v1/manager/resources?${query({ cluster_id: clusterId })}`),
  resources: (clusterId: string, kind: KindInfo, namespace: string | null) =>
    request<ResourceList>(
      `/api/v1/manager/list?${query({
        cluster_id: clusterId,
        group: kind.group,
        version: kind.version,
        resource: kind.resource,
        namespace: kind.namespaced ? namespace : null,
      })}`,
    ),
  object: (clusterId: string, ref: ObjectRef) =>
    request<KubeObject>(`/api/v1/manager/object?${query({ cluster_id: clusterId, ...ref })}`),
  events: (clusterId: string, kind: string, namespace: string | null, name: string) =>
    request<KubeEvent[]>(
      `/api/v1/manager/events?${query({ cluster_id: clusterId, kind, namespace, name })}`,
    ),
  workloadPods: (clusterId: string, ref: ObjectRef & { namespace: string }) =>
    request<WorkloadPod[]>(`/api/v1/manager/pods?${query({ cluster_id: clusterId, ...ref })}`),
  logs: (
    clusterId: string,
    namespace: string,
    pod: string,
    opts: { container?: string; tail: number; previous: boolean },
  ) =>
    request<PodLogs>(
      `/api/v1/manager/logs?${query({ cluster_id: clusterId, namespace, pod, ...opts })}`,
    ),
  /** Only the lines after `since`, the timestamp of the last line already shown. */
  logsSince: (clusterId: string, namespace: string, pod: string, opts: { container?: string; tail: number; since: string }) =>
    request<PodLogs>(`/api/v1/manager/logs?${query({ cluster_id: clusterId, namespace, pod, ...opts })}`),
  fixOffer: (investigationId: string, incidentId: string) =>
    request<FixOffer>(`/api/v1/investigations/${investigationId}/fixes?${query({ incident_id: incidentId })}`),
  reviewFix: (investigationId: string, incidentId: string, value?: string) =>
    request<FixReview>(`/api/v1/investigations/${investigationId}/fixes`, json("POST", { incident_id: incidentId, value })),
  applyFix: (fixId: string, confirm?: string) => request<Fix>(`/api/v1/fixes/${fixId}/apply`, json("POST", { confirm })),
  undoFix: (fixId: string, confirm?: string) => request<Fix>(`/api/v1/fixes/${fixId}/undo`, json("POST", { confirm })),
  checkFix: (fixId: string) => request<Fix>(`/api/v1/fixes/${fixId}/check`, json("POST")),
  applyYaml: (body: {
    cluster_id: string;
    yaml: string;
    namespace?: string | null;
    existing?: string | null;
    dry_run: boolean;
    confirm?: string;
  }) => request<ApplyResult>("/api/v1/manager/apply", json("POST", body)),
  files: (clusterId: string, namespace: string, pod: string, container: string, path: string, confirm?: string) =>
    request<FileListing>(`/api/v1/manager/files?${query({ cluster_id: clusterId, namespace, pod, container, path, confirm })}`),
  runAction: (body: ClusterAction) =>
    request<{ ok: boolean; message: string }>("/api/v1/manager/actions", json("POST", body)),
  impact: (clusterId: string, ref: ObjectRef, action: "delete" | "drain" | "scale" | "restart", replicas?: number, signal?: AbortSignal) =>
    request<Impact>(`/api/v1/manager/impact?${query({ cluster_id: clusterId, action, ...ref, replicas })}`, { signal }),
  namespaceOverview: (clusterId: string, namespace: string) =>
    request<NamespaceOverview>(`/api/v1/manager/namespace?${query({ cluster_id: clusterId, namespace })}`),
  helmReleases: (clusterId: string, namespace: string | null) =>
    request<HelmReleaseList>(`/api/v1/manager/helm/releases?${query({ cluster_id: clusterId, namespace: namespace || undefined })}`),
  helmRelease: (clusterId: string, namespace: string, name: string) =>
    request<HelmReleaseDetail>(`/api/v1/manager/helm/release?${query({ cluster_id: clusterId, namespace, name })}`),
  shares: () => request<Shares>("/api/v1/shares"),
  createShare: (investigationId: string, incidentId: string | null, days: number) =>
    request<Share>(`/api/v1/investigations/${investigationId}/shares`, json("POST", { incident_id: incidentId, days })),
  revokeShare: (id: string) => request<void>(`/api/v1/shares/${id}`, json("DELETE")),
  saveSharingSetting: (enabled: boolean) => request<{ enabled: boolean }>("/api/v1/settings/sharing", json("PUT", { enabled })),
  registrySetting: () => request<{ enabled: boolean }>("/api/v1/settings/registry-lookup"),
  saveRegistrySetting: (enabled: boolean) =>
    request<{ enabled: boolean }>("/api/v1/settings/registry-lookup", json("PUT", { enabled })),
  changesSetting: () => request<ChangesSetting>("/api/v1/settings/changes"),
  saveChangesSetting: ({ enabled, force = false }: { enabled: boolean; force?: boolean }) =>
    request<ChangesSetting>("/api/v1/settings/changes", json("PUT", { enabled, force })),
  workloadHealth: (clusterId: string, namespace?: string | null, fresh = false) =>
    request<WorkloadHealth>(`/api/v1/fleet/health?${query({ cluster_id: clusterId, namespace: namespace || undefined, fresh: fresh || undefined })}`),
  map: (clusterId: string, namespace: string | null) =>
    request<ClusterMap>(
      `/api/v1/map?cluster_id=${encodeURIComponent(clusterId)}` +
        (namespace ? `&namespace=${encodeURIComponent(namespace)}` : ""),
    ),
  mapNetwork: (clusterId: string, namespace: string | null) =>
    request<NetworkCoverage>(`/api/v1/map/network?${query({ cluster_id: clusterId, namespace })}`),
};

/** Server-sent "change" events while objects of a kind change (lists refetch on each batch). */
export function watchUrl(clusterId: string, kind: KindInfo, namespace: string | null): string {
  return `${API_BASE_URL}/api/v1/manager/watch?${query({
    cluster_id: clusterId,
    group: kind.group,
    version: kind.version,
    resource: kind.resource,
    namespace: kind.namespaced ? namespace : null,
  })}`;
}

export function fileDownloadUrl(clusterId: string, namespace: string, pod: string, container: string, path: string, confirm?: string) {
  return `${API_BASE_URL}/api/v1/manager/files/download?${query({ cluster_id: clusterId, namespace, pod, container, path, confirm })}`;
}

/** A link, not a request: the browser writes the file as it arrives, however long the log is. */
export function activityExportUrl(format: "csv" | "jsonl" | "otlp", range: { since?: string; until?: string }, filters: ActivityFilters) {
  return `${API_BASE_URL}/api/v1/audit/export?${query({ format, ...range, ...filters })}`;
}

/** The terminal's WebSocket address (same host as the API, ws or wss). */
export function terminalUrl(clusterId: string, namespace: string, pod: string, container: string, confirm?: string) {
  const base = (API_BASE_URL || window.location.origin).replace(/^http/, "ws");
  return `${base}/api/v1/manager/exec?${query({ cluster_id: clusterId, namespace, pod, container, confirm })}`;
}

/** The address of KubeiQ's API as seen from outside: the page's own origin behind the proxy. */
export function apiOrigin(): string {
  return API_BASE_URL || (typeof window === "undefined" ? "" : window.location.origin);
}

/** Subscribe to live progress. Returns a function that closes the stream. */
export function streamInvestigation(
  id: string,
  onEvent: (event: ProgressEvent) => void,
  onEnd: (status: InvestigationStatus | "unknown") => void,
): () => void {
  const source = new EventSource(`${API_BASE_URL}/api/v1/investigations/${id}/events`, {
    withCredentials: true,
  });
  source.addEventListener("progress", (message) => {
    onEvent(JSON.parse((message as MessageEvent).data) as ProgressEvent);
  });
  source.addEventListener("end", (message) => {
    onEnd(JSON.parse((message as MessageEvent).data).status);
    source.close();
  });
  source.onerror = () => {
    // EventSource retries on its own; give up only if the server closed the stream for good.
    if (source.readyState === EventSource.CLOSED) onEnd("unknown");
  };
  return () => source.close();
}


/**
 * POST and read server-sent events: `step` events go to `onStep` ("Reading logs of pod web-1"),
 * then the `messages` event's data is returned, or an `error` event throws.
 */
export async function postStream<T>(
  path: string,
  body: unknown,
  onStep: (detail: string) => void,
  signal?: AbortSignal,
): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      method: "POST",
      credentials: "include",
      headers: { "content-type": "application/json", accept: "text/event-stream" },
      body: JSON.stringify(body),
      signal,
    });
  } catch (error) {
    if (signal?.aborted) throw error;
    throw new ApiError("Cannot reach the KubeiQ backend. Is it running?", 0);
  }
  if (!response.ok || !response.body) {
    let detail = `Request failed (${response.status})`;
    try {
      const data = await response.json();
      if (typeof data.detail === "string") detail = data.detail;
    } catch {
      // keep the generic message
    }
    if (response.status === 401) window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
    throw new ApiError(detail, response.status);
  }

  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value.replace(/\r\n/g, "\n");
    let end: number;
    while ((end = buffer.indexOf("\n\n")) !== -1) {
      const block = buffer.slice(0, end);
      buffer = buffer.slice(end + 2);
      let event = "message";
      const data: string[] = [];
      for (const line of block.split("\n")) {
        if (line.startsWith("event:")) event = line.slice(6).trim();
        else if (line.startsWith("data:")) data.push(line.slice(5).replace(/^ /, ""));
      }
      if (!data.length) continue; // pings
      const payload = JSON.parse(data.join("\n"));
      if (event === "step") onStep(payload.detail);
      else if (event === "messages") return payload as T;
      else if (event === "error") throw new ApiError(payload.detail, 502);
    }
  }
  throw new ApiError("The answer was interrupted. Try again", 0);
}

/**
 * Ask a follow-up question about an incident. `onStep` gets each live check the AI runs
 * ("Reading logs of pod web-1"); resolves with the stored question and answer.
 */
export function askIncident(
  investigationId: string,
  incidentId: string,
  message: string,
  onStep: (detail: string) => void,
  signal?: AbortSignal,
): Promise<ChatMessage[]> {
  return postStream<ChatMessage[]>(
    `/api/v1/investigations/${investigationId}/chat`,
    { incident_id: incidentId, message },
    onStep,
    signal,
  );
}

/** For feature modules that keep their own types and calls beside this file (lib/log-sources.ts). */
export { request as apiRequest, json as jsonBody };

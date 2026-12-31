# 0051 — Git connections, the commit behind a change, and fixes as pull requests

- **Status:** Accepted
- **Date:** 2026-12-31
- **Builds on:** ADR 0050 (GitOps awareness), ADR 0023 (Apply Fix), ADR 0009 (cluster changes),
  ADR 0030 (registry lookups: the same rules for a stored token and an outgoing request)

## Context
ADR 0050 gives an incident the commit id its GitOps tool applied. People want the rest: what the
commit said, who wrote it, which pull request it came in with. And when the fix belongs in Git, a
`kubectl` command is the wrong answer: the tool reverts it. The fix should be proposed where the
workload is defined, reviewed by the people who own that repository.

This is the first time KubeiQ holds a credential that can write somewhere outside the cluster.

## Decision

### Connections
1. **An admin adds a connection in Settings › Git**: GitHub or GitLab, optionally a company's own
   server (GitHub Enterprise Server, self-managed GitLab), and an access token. Tokens only: no
   OAuth app and no GitHub App yet, because those need a public callback address that a self-hosted
   install often does not have.
2. **The token is encrypted, write-only and bound to its host.** It is never returned, and changing
   the host of a saved connection requires entering the token again.
3. **A token is only ever sent over HTTPS to the host it was saved for**, to an address that was
   checked first and is then connected to directly: never a cloud metadata or loopback address,
   for github.com and gitlab.com only a public address, and no redirect is followed. A company's own
   server may be on a private network.
4. **A connection lists what it is for**: the organisations, groups or repositories, and the
   clusters (optionally the namespaces of the workloads) whose GitOps apps may use it. No cluster
   listed means it is not used. "All repositories the token can see" is a separate, warned choice
   that only reads: it never opens a pull request or writes a comment. When several connections fit,
   the narrowest is used, and a write never falls back to a broader one. *(Amended 2026-12-31.)*
5. **No API takes a repository address, and a cluster object alone never unlocks a token.** The
   repository comes from a GitOps app, and whoever may write that app chooses it. So a connection is
   used only when all of this holds: the app is in one of the cluster's trusted GitOps namespaces
   (ADR 0050, decision 7a) and really delivers the workload; the connection lists that cluster (and
   namespace); and the connection lists the repository or its owner. One function decides it,
   `git.connections.for_app` (with `for_source` and `for_owner` for what was recorded of an app),
   and every use of a token goes through it: commits, pull requests and comments.
   *(Amended 2026-12-31. The first version said "KubeiQ decides which repository is read, never the
   caller", which was not true in effect: the writer of an Application or a GitRepository decided,
   and the only check was the host and an optional owner list.)*

### The commit behind a change
6. **A change that was delivered from Git gets the commit's first line, its author, and the pull or
   merge request it came in with.** Those are text from outside: one bounded line, masked like logs
   before a model sees it, and shown as text.
7. **Looking it up never fails or slows a scan**: a few lookups per scan, a time limit, a short
   cache, and a failing host means the change is shown without those details.

### Fixes as pull requests
8. **Off until an admin allows it, per connection** ("May open pull requests"). It is separate from
   the cluster changes switch (ADR 0009): a pull request changes nothing in a cluster until the
   owners of the repository merge it.
9. **Who may ask: whoever has the `fix` permission on the workload's namespace**, the same people
   who may apply a fix. Personal API tokens and MCP clients may not.
10. **Only the typed fixes of ADR 0023**, written into the file with the same rules that validate
    them for the cluster. A value a person types for an environment variable is refused: Git would
    hold it as plain text.
11. **The file is found, not guessed.** KubeiQ reads the YAML files of the folder the app delivers,
    and needs exactly one that defines the object and holds the value the cluster runs. It also
    understands a Kustomize folder (name prefix and suffix, the `images` list) and the usual shape of
    a Helm chart's values (`image.tag`, `resources`). Templates, two definitions, or a file that
    differs from the cluster are refused with the reason. A wrong edit in someone's repository is
    worse than none.
12. **Only the changed value is rewritten**, in the file's own text, so comments, order and quoting
    stay and the diff is that line. The result is parsed again and has to equal the old content plus
    the edit, or nothing is proposed. A string that YAML would read as a number is quoted.
13. **Review first.** The person sees the repository, the branch, the file and the diff. Opening
    sends back a digest of what was shown; when the repository moved in between, nothing is opened.
14. **One branch, one commit, one pull request**, to the branch the app follows. An app pinned to a
    tag or a commit has no branch to propose to and is refused. KubeiQ never merges, never pushes to
    an existing branch, never deletes a branch and never force-pushes: the client has no such calls.
15. **The pull request says what it is**: the diagnosis, the evidence (masked), what the change
    affects, who asked, whether the cluster accepted the same change in a server-side dry run (only
    when cluster changes are on), and that KubeiQ does not merge it.
16. **Every attempt is in the activity log** (`git.pull_request`), refused ones too. A branch that
    was pushed before a failure is named there.
17. **KubeiQ keeps the pull requests it opened** and asks the host what became of them when someone
    looks. That is how the share of merged ones is known. An open one is shown on later scans of the
    same workload, in place of the button.

### For automatic fixes (Phase 4)
18. **One function is the whole write path**: `fixes.pulls.open_change_pull_request(session,
    registry, Request(...), expect=None)`. It applies decisions 8 and 10 to 16 itself. The caller
    decides who may ask (decision 9) and passes `automatic=True` when no person clicked, which the
    pull request then says. `fixes.pulls.prepare` returns the same change without writing.

## Amended 2026-12-31 (security review of Phase 2)
- **A repository file is measured before it is trusted** (decisions 11 and 12). A file over 512 KB
  is not parsed. A file whose YAML aliases expand to more than 200,000 values is refused before
  anything is built from it: a few hundred bytes of nested aliases took a minute to compare and
  held up every request. Reading the repository and writing the change runs in a thread with a
  limit of 30 seconds (10 for the YAML), which the work checks itself between steps, because a
  thread cannot be stopped from outside. One step on a file near the size limit can overrun it.
- **A value shared through an anchor is never edited** (`&name`, `*name`, `<<`): the edit would
  reach every place that uses it. The expected result is built from a copy without that sharing,
  so the read-back check of decision 12 refuses such an edit even where the anchor is not seen.
- **Decision 11 holds for files KubeiQ did not read too.** When the folder has more than 40 YAML
  files, or one that is too large or unreadable, the fix is refused: the object could be defined
  a second time there. Only a Kustomize `images` tag is still proposed, with a note.
- **Decision 13: the review also shows the title and the text**, and the digest covers them.
- **Decision 14: the app's revision is checked as a branch name** before it is sent to the host
  (letters, digits and `._+=-` in segments separated by `/`; no `..`, no leading dot, no `.lock`).
- **Decision 15: nothing in the text is acted on by the host.** Diagnosis text goes in as a
  blockquote with mentions, issue and merge request references, addresses, HTML, links and a
  leading `/` made plain; log lines go in as code spans without backticks. One module
  (`git/text.py`) does this for the pull request and for the rollout comment of ADR 0052. Commit
  and pull request titles and the app's message are named as untrusted data in the prompts.
- **Decision 17: one open pull request per workload** (cluster, namespace, object). A second is
  refused with 409 after asking the host whether the first is still open. **Ten an hour per
  asker** (429); automatic requests (decision 18) are counted under their own actor. Previews and
  openings are also limited to 30 in five minutes per person.
- Not covered: two replicas opening for the same workload in the same second (the check is in the
  database, the lock in the process), and pull request titles, which hold only validated values.
## Amended 2026-12-31 (security review)
- Decisions 4 and 5 were rewritten as above. Before, a Flux tenant could repoint a GitRepository,
  or anyone could write an Application, at a private repository on the same host and get its commit
  and pull request titles, a pull request opened there, or a comment posted there.
- **Upgrading is to the safe side.** Existing connections list no cluster, so none is used until an
  admin chooses the clusters; Settings says so on each. A connection that listed no repositories
  becomes "all repositories" and loses "May open pull requests".
- Who trusts what is the admin's call: Argo CD lets its own users create Applications in `argocd`
  within what their AppProject allows. That, and the explicit repository list, are the limits there.
- A folder's recent commits are kept for a minute per connection, repository, folder and branch, and
  `GET /git/commits` answers each user 30 times a minute.
- When GitHub cannot list a whole repository (an answer of 502, or a cut list), only the app's
  folder is listed, one level a request down to it.
- Connections, the trusted namespaces and the kept GitOps state carry the organisation (`org_id`).

## Amended 2026-12-31 (third review)
- **No pattern runs on a whole repository file.** Whether a file is a template (`{{ ... }}`) was a
  pattern that took minutes on one long line of `{{`, and a running pattern holds the whole
  process: no time limit can stop it. It is two finds per line now, after the size check. File
  names are checked without a pattern too. Text is cut to 8,192 characters before it is masked
  (the masking patterns of `security/redaction.py` also slow down on very long input, about 1.5
  seconds for 64 KB), and to its line limit before `git/text.py` works on it.
- **Decision 15 covers the title, which is also the commit's message.** Nothing can be escaped
  there, so only letters, digits, spaces and `. _ / : , + ( ) -` are kept, `@` is written "at",
  and `GH-12`, an issue key in capitals (`OPS-42`) and an address are broken up. An image name can
  be any text: `[skip ci]`, `Fixes #12` or a mention in one no longer reaches the host. The exact
  values are in the diff and in the text. Not covered: a tracker that also links lower-case keys
  (`eng-42`) can link a title that names a workload called that, because Kubernetes names are
  lower case and are left whole.
- **In the text**, issue keys of any tracker (`OPS-42`, `eng-7`) are broken like `GH-12`, and
  Markdown that only changes how the quote looks is shown as typed: `*`, `_`, `~`, `|`, `#`, a
  list or task marker at the start, and `:emoji:`.
- **What became of a pull request is asked with the connection that covers it now**, chosen by
  decisions 2 and 3 for the pull request's cluster, namespace and repository, not with the one
  that opened it by its id. A connection that no longer lists them is not used, and the pull
  request then stays "open" in KubeiQ until one does.
- **A repository on GitHub is `owner/name`.** A longer path is refused for a GitHub connection
  (when saving its list, when choosing a connection, and in the client): there it would be another
  address of the API. GitLab keeps up to eight segments.
- **KubeiQ does not read Argo CD's AppProject.** `sourceRepos` there limits which repositories an
  Application may use, and Argo CD enforces it; KubeiQ only reads the Application. So whoever may
  create an Application in a trusted namespace decides which repository KubeiQ reads, and proposes
  to, within the owners, clusters and namespaces the connection lists, whatever their AppProject
  allows. The connection's own list is the limit: keep it to the deploy repositories.
- Still not covered: two replicas opening for the same workload in the same second.
- The organisation of a request comes from `auth.deps.org_of` in the routes, and from the pull
  request's own row when its state is asked.

## Consequences
- Fine-grained GitHub tokens need Contents and Pull requests, read for decisions 6 and 7 and
  read-write for pull requests. GitLab needs `read_api`, or `api` with the Developer role.
- Tried against a fake of both hosts' APIs only, and on kind with a real Argo CD and Flux for
  everything up to the request to the host. Not tried against github.com, GitHub Enterprise Server,
  gitlab.com or a self-managed GitLab.
- A fix KubeiQ has no typed change for (a wrong argument, a missing ConfigMap key) gets no pull
  request, and neither does "revert the commit that broke it". Both are follow-ups.
- Helm values in other files than `values.yaml`, Kustomize patches and overlays that set the field
  elsewhere, Jsonnet and CUE are not understood.
- New dependency: `ruamel.yaml` (MIT), to know where in a file a value is written.

# 0030 — Ask a public registry which tag was meant

- **Status:** Accepted
- **Date:** 2026-12-25
- **Extends:** ADR 0005 (hybrid diagnosis), ADR 0023 (Apply Fix)

## Context
When a tag does not exist, the fix is a tag that does. KubeiQ suggests one when another workload in the
cluster runs the same repository. Otherwise it said `<existing-tag>` and left the search to the person,
although public registries list their tags to anybody.

Asking has two costs. It tells a registry which image the cluster runs. And the image name was written
by whoever may create a pod, so it is a request to an address an outsider chose.

## Decision

### When
1. **Off until an admin turns it on** (Settings › Image Registries, or `KUBEIQ_REGISTRY_LOOKUP`; the
   setting wins). Air-gapped installs lose nothing.
2. **An evidence step before the rules**, not a call inside one. The answer goes into the evidence
   (`nearby_tags`), and detectors stay free of network calls. It runs only for tags a registry said do
   not exist, and only when no image in the cluster answers the question.
3. **Without signing in, always.** Anonymous tokens as `docker pull` gets them, scoped to reading that one
   repository. KubeiQ does not read pull Secrets (ADR 0009), so private repositories have no answer.

### Where to (`core/public_https.py`)
4. **HTTPS on port 443, full DNS names, public addresses.** Private, loopback, link-local, metadata,
   multicast and reserved addresses are refused, also inside an IPv6 address. One such address among
   several refuses the name.
5. **The connection goes to the address that was checked**, with the certificate checked for the name.
   Looking the name up a second time would let its owner answer differently.
6. **Every further address is checked the same way**: the token service and each redirect (at most 3).
   A token is not carried along a redirect, and the next page must be on the same server. Proxy variables are ignored, because a proxy
   would look the name up itself.
7. No list of allowed registries: company and vendor registries on the internet are as useful as the big
   ones, and the checks above do not depend on who runs them.
8. **Limits:** 5 images and 10 seconds per scan, 10 pages of 1,000 tags, 5 MB, 64 KB for a token. Answers
   are kept 15 minutes, failures 5, "too many requests" 30, because Watch scans every few minutes.
9. A registry that does not answer changes nothing: the diagnosis is the one without the lookup.

### Which tag (`registries/nearest.py`)
10. **Same flavour first** (`-alpine` stays `-alpine`, a release never becomes a release candidate), then
    the closest version of the same major, or the same minor for 0.x. A misspelled word may match a word.
    Commits and dates have no closest one.
11. **Another major version is mentioned, never put in the command.** No tag close enough: nothing is
    suggested.

### What it says
12. **The text says that the tag exists in the registry and is a suggestion.** Where there is no room for
    that, in an alert or a chat message, the command keeps `<existing-tag>`.
13. **Apply Fix still asks for the tag.** The field is filled in, with the same sentence under it, and the
    person sends it, sees the exact change and applies it. A tag from a running image of the same
    repository, which the cluster has pulled, is still put in the change directly.

## Consequences
- The registry, and whoever can see its logs, learns the repository and the address of KubeiQ.
- KubeiQ that reaches the internet only through a proxy has no lookup.
- A tag can exist for another CPU architecture than the nodes have. KubeiQ does not read manifests.

# Chat Bot for Slack and Microsoft Teams

Ask KubeiQ from the channel where the incident is being discussed. `/kubeiq diagnose -n shop` scans the
namespace and answers with the root cause, the evidence and the fix. It is in the free core, works with
no AI model, and only reads.

An admin sets it up under **Settings › Chat Bot**.

## What a Channel May See

A chat channel is tied to one KubeiQ [project](users-and-projects.md). Everyone in the channel sees what
a **viewer** of that project sees: its clusters and namespaces, and nothing outside them. KubeiQ never
says whether something outside the project exists.

So connect a channel to a project only when everyone in the channel may see that project. For Teams,
one project is chosen for the team the bot is added to.

## Commands

| Command | What it does |
|---|---|
| `/kubeiq diagnose -n shop` | Scans one namespace |
| `/kubeiq diagnose deploy/api -n shop` | Looks at one workload. `sts/db`, `ds/agent`, `cronjob/report`, `pod/api-7f9c-x` or just `api` work too |
| `/kubeiq diagnose prod -n shop` | Picks the cluster, when the project has several |
| `/kubeiq diagnose` | Scans every namespace, when the project covers the whole cluster |
| `/kubeiq link <code>` | Ties your chat account to your KubeiQ user |
| `/kubeiq help` | Lists these |

KubeiQ answers at once that it is looking, and posts the result when the scan ends: how many problems,
and for each the root cause, the evidence, the fix and the commands to copy. At most three are shown;
the link opens the full investigation in KubeiQ.

A channel may start 6 scans a minute.

## Set Up Slack

1. In KubeiQ open **Settings › Chat Bot** and copy the address shown under **Slack**. KubeiQ must be
   reachable from Slack at that address over HTTPS.
2. At [api.slack.com/apps](https://api.slack.com/apps) select **Create New App › From a manifest** and
   paste this, with the address in place of `https://kubeiq.example.com/api/v1/chat`:

   ```yaml
   display_information:
     name: KubeiQ
     description: Finds what is broken in a cluster, why, and the fix
   features:
     bot_user:
       display_name: KubeiQ
       always_online: true
     slash_commands:
       - command: /kubeiq
         url: https://kubeiq.example.com/api/v1/chat/slack/commands
         description: Find what is broken
         usage_hint: diagnose [deploy/name] -n <namespace>
         should_escape: false
   oauth_config:
     scopes:
       bot:
         - commands
         - chat:write
         - app_mentions:read
   settings:
     event_subscriptions:
       request_url: https://kubeiq.example.com/api/v1/chat/slack/events
       bot_events:
         - app_mention
     interactivity:
       is_enabled: true
       request_url: https://kubeiq.example.com/api/v1/chat/slack/actions
     org_deploy_enabled: false
     socket_mode_enabled: false
   ```

3. Install the app to your workspace.
4. Copy the **Signing Secret** (under **Basic Information**) into KubeiQ. KubeiQ takes only requests
   Slack signed with it, and none older than five minutes.
5. Optional, for threads: copy the **Bot User OAuth Token** (under **OAuth & Permissions**) into KubeiQ as
   **Bot token**, and invite the bot to the channel with `/invite @KubeiQ`.
6. Under **Channels**, add the channel's ID and choose its project. The ID is at the bottom of the
   channel's details in Slack and looks like `C0123ABCDEF`.

Save the bot in KubeiQ before Slack checks the event address: Slack's check is signed too.

### With and Without the Bot Token

| | Without | With |
|---|---|---|
| `/kubeiq diagnose` | The result is posted as the answer to the command | The summary is a message and each diagnosis is in its thread |
| Questions | Not possible | Mention `@KubeiQ` in the thread: "how do I fix it?", "why?", "how do I check it worked?" |

### Questions in the Thread

A question in a result's thread is answered from that investigation and from nothing else.

- With no AI model, KubeiQ answers with the part of the diagnosis you ask about: the fix, the evidence,
  how to check it, how to prevent it.
- With an AI model connected under **Settings › AI Model**, the model answers from the diagnosis. It gets
  no tools and looks at nothing new in the cluster: a channel is not a person whose access could be
  checked. For a deeper look, open the investigation in KubeiQ.

KubeiQ answers only when it is mentioned, and at most 20 questions a minute per channel.

## Set Up Microsoft Teams

1. In the team, open **Manage team › Apps** and select **Create an outgoing webhook**.
2. Name it `KubeiQ`, and use the address shown under **Microsoft Teams** in KubeiQ as the callback URL.
3. Teams shows a **security token** once. Enter it in KubeiQ, choose the team's **Project**, and save.

Then mention the bot: `@KubeiQ diagnose -n shop`.

Teams shows only what a bot answers within a few seconds, and an outgoing webhook cannot say something
later. When the scan is done in time, the answer is the result. When it is not, KubeiQ says so: mention
the bot again with `@KubeiQ result`, or open the link. Threads, questions and buttons are for Slack.

## Link Your Account

Under **Settings › Chat Bot** select **Link My Account**, and send the command it shows (in Teams: mention
the bot and type `link <code>`). The code works once, for 10 minutes. From then on KubeiQ knows which
KubeiQ user you are in chat, and Activity shows your name on the scans you start there.

Reading never needs it: what a channel sees comes from its project. It is needed before anything can be
approved from chat.

## Approvals

This release has nothing to approve from chat: KubeiQ does not change clusters by itself. The bot is built
so that a later release can ask for an approval in a channel. When it does, a press of **Approve** counts
only when it is signed by Slack, comes from a channel that may see the cluster, is made by a person who
linked their account, and that KubeiQ user is allowed to make the change. Every press is in Activity.

## Safety

- The bot's addresses open nothing but the bot, and only for requests signed by Slack or Teams.
- Secrets are saved encrypted and are never shown again.
- Everything KubeiQ posts was redacted first, as everywhere else, and is escaped so that a log line
  cannot ping a channel or hide a link.
- Results are posted where the whole channel reads them. That is the point of it, and the reason a
  channel is tied to a project.

## What Can Go Wrong

| Symptom | Cause and fix |
|---|---|
| Slack says "dispatch_failed" or "operation_timeout" | Slack cannot reach KubeiQ at the address, or the signing secret is not saved yet |
| "This channel is not connected to a KubeiQ project" | Add the channel's ID under **Settings › Chat Bot**. The message names the ID |
| The result comes as one message, with no thread | There is no bot token, or the bot is not in the channel. Invite it with `/invite @KubeiQ` |
| Nothing answers a question in the thread | Mention `@KubeiQ` in the thread of a result. Needs the bot token, and the event address in the Slack app |
| "Namespace ... is not in this channel's project" | The project does not cover it. Change the project, or use another channel |
| Teams says the bot did not respond | KubeiQ is not reachable from Teams, or the security token is of another webhook |

## Not Tried on the Real Thing

The bot was tested with requests signed the way Slack and Teams sign them, and the Teams path was run
against a real KubeiQ and a real cluster. It has not been installed in a real Slack workspace or a real
Teams team yet. Slack's Socket Mode, for a KubeiQ that Slack cannot reach, is not built.

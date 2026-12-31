"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useState, type FormEvent } from "react";

import { dangerAction, Field, input, primaryButton, QueryState, Section, Switch } from "@/components/settings/fields";
import { useToast } from "@/components/toast";
import { CodeBlock } from "@/components/ui";
import { api, apiOrigin, type ChatBot, type ChatChannel } from "@/lib/api";
import { GITHUB_URL } from "@/lib/products";

const KEY = ["chat-bot"];

/** Settings › Chat Bot: which Slack channels and which Teams team may ask KubeiQ, and about what. */
export function ChatBotSection() {
  const bot = useQuery({ queryKey: KEY, queryFn: api.chatBot });
  return (
    <Section
      id="chat"
      title="Chat Bot"
      preview="in a real Slack workspace or Teams team"
      description="Ask KubeiQ from Slack or Microsoft Teams. A channel sees what a viewer of its project sees, and nothing else. Starting a scan needs a linked KubeiQ user. The bot only reads"
    >
      <QueryState query={bot} rows={4} title="The chat bot settings did not load" />
      {bot.data && <BotForm key={JSON.stringify(bot.data)} bot={bot.data} />}
    </Section>
  );
}

function BotForm({ bot }: { bot: ChatBot }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const projects = useQuery({ queryKey: ["projects"], queryFn: api.projects });
  const [slackOn, setSlackOn] = useState(bot.slack.enabled);
  const [signing, setSigning] = useState("");
  const [token, setToken] = useState("");
  const [channels, setChannels] = useState<ChatChannel[]>(bot.slack.channels);
  const [workspace, setWorkspace] = useState(bot.slack.team_id ?? "");
  const [app, setApp] = useState(bot.slack.app_id ?? "");
  const [guests, setGuests] = useState(bot.slack.allow_guests);
  const [teamsOn, setTeamsOn] = useState(bot.teams.enabled);
  const [teamsToken, setTeamsToken] = useState("");
  const [teamsProject, setTeamsProject] = useState(bot.teams.project_id ?? "");
  const address = bot.address ?? `${apiOrigin()}/api/v1/chat`;

  const save = useMutation({
    mutationFn: () =>
      api.saveChatBot({
        slack: {
          enabled: slackOn,
          signing_secret: signing.trim() || undefined,
          bot_token: token.trim() || undefined,
          channels: channels.filter((c) => c.channel_id.trim() && c.project_id).map((c) => ({ ...c, channel_id: c.channel_id.trim() })),
          team_id: workspace.trim(),
          app_id: app.trim(),
          allow_guests: guests,
        },
        teams: { enabled: teamsOn, security_token: teamsToken.trim() || undefined, project_id: teamsProject || null },
      }),
    onSuccess: (saved) => {
      queryClient.setQueryData(KEY, saved);
      toast("Chat bot saved");
    },
    onError: (error) => toast.error(error.message),
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    save.mutate();
  };
  const setChannel = (index: number, patch: Partial<ChatChannel>) => setChannels(channels.map((c, i) => (i === index ? { ...c, ...patch } : c)));
  const options = projects.data ?? [];
  const secretHint = (set: boolean, where: string) => (set ? "Configured. Type a new value to replace it" : where);

  return (
    <form onSubmit={submit} className="flex flex-col gap-8">
      <div className="flex flex-col gap-4">
        <div className="flex items-center justify-between gap-3">
          <h2 className="text-sm font-medium">Slack</h2>
          <Switch checked={slackOn} onChange={setSlackOn} label={slackOn ? "Slack is on" : "Slack is off"} />
        </div>
        <p className="text-sm text-muted">
          Create a Slack app from the manifest in <a href={`${GITHUB_URL}/blob/main/docs/user/chat-bot.md`} target="_blank" rel="noreferrer" className="text-accent hover:underline">the guide</a>, with this address in place of its placeholder, and install it to your workspace.
        </p>
        <CodeBlock text={address} className="whitespace-pre-wrap break-all" />
        <Field label="Signing secret" hint={secretHint(bot.slack.signing_secret_set, "In the Slack app, under Basic Information. KubeiQ takes only what Slack signed with it")}>
          <input className={`${input} font-mono text-[13px]`} type="password" autoComplete="off" value={signing} onChange={(e) => setSigning(e.target.value)} placeholder={bot.slack.signing_secret_set ? "Configured" : ""} maxLength={256} />
        </Field>
        <Field label="Bot token" hint={secretHint(bot.slack.bot_token_set, "Optional. In the Slack app, under OAuth & Permissions. With it, each result gets a thread and KubeiQ answers questions there")}>
          <input className={`${input} font-mono text-[13px]`} type="password" autoComplete="off" value={token} onChange={(e) => setToken(e.target.value)} placeholder={bot.slack.bot_token_set ? "Configured" : "xoxb-..."} maxLength={512} />
        </Field>
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Workspace ID" hint="KubeiQ listens to this workspace only. Left empty, it is taken from the first request Slack signs">
            <input className={`${input} font-mono text-[13px]`} value={workspace} onChange={(e) => setWorkspace(e.target.value)} placeholder="T0123ABCD" pattern="[TEte][A-Za-z0-9]{2,23}" title="The workspace's ID, such as T0123ABCD" maxLength={24} />
          </Field>
          <Field label="App ID" hint="In the Slack app, under Basic Information. Left empty, it is taken the same way">
            <input className={`${input} font-mono text-[13px]`} value={app} onChange={(e) => setApp(e.target.value)} placeholder="A0123ABCD" pattern="[Aa][A-Za-z0-9]{2,23}" title="The app's ID, such as A0123ABCD" maxLength={24} />
          </Field>
        </div>
        <div className="flex items-start justify-between gap-3">
          <span className="flex flex-col gap-0.5">
            <span className="text-sm font-medium">Guests and Other Organisations</span>
            <span className="text-[13px] text-subtle">Whether they may start scans and ask in threads. Off: guests of the workspace and people from other organisations (Slack Connect) only read results. Telling guests apart needs the bot token with the users:read scope</span>
          </span>
          <span className="shrink-0">
            <Switch checked={guests} onChange={setGuests} label={guests ? "Allowed" : "Not allowed"} />
          </span>
        </div>
        <div className="flex flex-col gap-2">
          <span className="text-sm font-medium">Channels</span>
          <p className="text-[13px] text-subtle">Everyone in a channel sees what a viewer of its project sees. The channel ID is at the bottom of the channel&apos;s details in Slack</p>
          {channels.map((channel, index) => (
            <div key={index} className="grid items-center gap-2 sm:grid-cols-[1fr_1fr_auto]">
              <input className={`${input} font-mono text-[13px]`} value={channel.channel_id} onChange={(e) => setChannel(index, { channel_id: e.target.value })} placeholder="C0123ABCDEF" aria-label="Channel ID" pattern="[CG][A-Z0-9]{8,23}" title="The channel's ID, such as C0123ABCDEF, not its name" required />
              <select className={input} value={channel.project_id} onChange={(e) => setChannel(index, { project_id: e.target.value })} aria-label="Project" required>
                <option value="">Choose a project</option>
                {options.map((project) => (
                  <option key={project.id} value={project.id}>
                    {project.name}
                  </option>
                ))}
              </select>
              <button type="button" className={`px-2 ${dangerAction}`} onClick={() => setChannels(channels.filter((_, i) => i !== index))}>
                Remove
              </button>
            </div>
          ))}
          <div>
            <button type="button" className="text-sm text-accent hover:underline" onClick={() => setChannels([...channels, { channel_id: "", project_id: options.length === 1 ? options[0].id : "" }])}>
              Add Channel
            </button>
          </div>
        </div>
      </div>

      <div className="flex flex-col gap-4 border-t border-border pt-6">
        <div className="flex items-center justify-between gap-3">
          <h2 className="text-sm font-medium">Microsoft Teams</h2>
          <Switch checked={teamsOn} onChange={setTeamsOn} label={teamsOn ? "Teams is on" : "Teams is off"} />
        </div>
        <p className="text-sm text-muted">In a team, open <b className="font-medium text-fg">Manage team</b>, <b className="font-medium text-fg">Apps</b> and create an outgoing webhook named KubeiQ with this address. Teams then shows a security token once.</p>
        <CodeBlock text={`${address}/teams/messages`} className="whitespace-pre-wrap break-all" />
        <Field label="Security token" hint={secretHint(bot.teams.security_token_set, "Shown once by Teams when the outgoing webhook is created")}>
          <input className={`${input} font-mono text-[13px]`} type="password" autoComplete="off" value={teamsToken} onChange={(e) => setTeamsToken(e.target.value)} placeholder={bot.teams.security_token_set ? "Configured" : ""} maxLength={256} />
        </Field>
        <Field label="Project" hint="Everyone who can mention the bot in that team sees what a viewer of this project sees">
          <select className={input} value={teamsProject} onChange={(e) => setTeamsProject(e.target.value)}>
            <option value="">Choose a project</option>
            {options.map((project) => (
              <option key={project.id} value={project.id}>
                {project.name}
              </option>
            ))}
          </select>
        </Field>
      </div>

      <p className="border-t border-border pt-6 text-sm text-muted">
        To start a scan from chat, each person ties their chat account to their KubeiQ user once, under <Link href="/settings#account" className="text-accent hover:underline">Settings, Account</Link>. Reading a result needs nothing.
      </p>

      <div>
        <button type="submit" className={primaryButton} disabled={save.isPending}>
          {save.isPending ? "Saving" : "Save"}
        </button>
      </div>
    </form>
  );
}

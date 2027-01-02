"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { dangerAction, QueryState, secondaryButton, Section } from "@/components/settings/fields";
import { useToast } from "@/components/toast";
import { CodeBlock, TimeAgo } from "@/components/ui";
import { api } from "@/lib/api";

const KEY = ["chat-links"];
const TOOLS = { slack: "Slack", teams: "Microsoft Teams" };

/** Settings › Account: tie your Slack or Teams account to your KubeiQ user. Needed to start a scan from chat. */
export function ChatAccountSection() {
  const queryClient = useQueryClient();
  const toast = useToast();
  const links = useQuery({ queryKey: KEY, queryFn: api.chatLinks });
  const code = useMutation({ mutationFn: api.chatLinkCode, onError: (error) => toast.error(error.message) });
  const remove = useMutation({
    mutationFn: api.removeChatLink,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: KEY });
      toast("Chat account unlinked");
    },
    onError: (error) => toast.error(error.message),
  });

  return (
    <Section
      id="chat-account"
      title="Chat Account"
      preview="in a real Slack workspace or Teams team"
      description="Tie your Slack or Teams account to your KubeiQ user. KubeiQ then knows who you are in chat, which it needs before you can start a scan there"
    >
      <QueryState query={links} rows={2} title="Your chat accounts did not load" />
      {links.data && links.data.length > 0 && (
        <ul className="flex flex-col divide-y divide-border rounded-lg border border-border">
          {links.data.map((link) => (
            <li key={link.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-2 text-sm">
              <span className="font-medium">{link.name}</span>
              <span className="text-subtle">
                {TOOLS[link.platform]} · linked <TimeAgo value={link.linked_at} />
              </span>
              <button type="button" className={`ml-auto ${dangerAction}`} disabled={remove.isPending} onClick={() => remove.mutate(link.id)}>
                Unlink
              </button>
            </li>
          ))}
        </ul>
      )}
      <div className="flex max-w-2xl flex-col gap-3">
        {code.data && (
          <>
            <p className="text-sm text-muted">Send this in a channel KubeiQ is connected to, within 10 minutes. In Teams, mention the bot and type the same words without the slash. The code works once.</p>
            <CodeBlock text={code.data.command} />
          </>
        )}
        <div>
          <button type="button" className={secondaryButton} onClick={() => code.mutate()} disabled={code.isPending}>
            {code.data ? "Make Another Code" : "Link a Chat Account"}
          </button>
        </div>
      </div>
    </Section>
  );
}

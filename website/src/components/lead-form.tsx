"use client";

import { useEffect, useId, useRef, useState, type FormEvent } from "react";

import { CONTACT_EMAIL, FORM_ENDPOINT, WAITLIST_URL } from "@/lib/site";

type Kind = "cloud-waitlist" | "contact";

const TOPICS: Record<Kind, string[]> = {
  "cloud-waitlist": [],
  contact: ["A Pro license", "Enterprise", "Something else"],
};
/** /contact?about=pro opens with the matching topic chosen. */
const ABOUT: Record<string, string> = { pro: "A Pro license", enterprise: "Enterprise" };

const field =
  "min-h-14 w-full border-2 border-current bg-transparent px-4 text-lg font-medium placeholder:text-current/75 focus-visible:outline-offset-4";
const label = "text-base font-bold";

/**
 * The waitlist and contact form. Where it sends depends on how the site was built (lib/site.ts):
 * a form endpoint if there is one, else the visitor's own email program, else the public GitHub form.
 * It draws in the current text colour, so it sits on the cyan field and on the page ground alike.
 */
export function LeadForm({ kind }: { kind: Kind }) {
  const id = useId();
  const [state, setState] = useState<"idle" | "sending" | "sent" | "failed">("idle");
  const topics = TOPICS[kind];
  const cloud = kind === "cloud-waitlist";
  const select = useRef<HTMLSelectElement>(null);

  // The page is static, so the address is read in the browser, after the first render.
  useEffect(() => {
    const about = ABOUT[new URLSearchParams(window.location.search).get("about") ?? ""];
    if (about && select.current) select.current.value = about;
  }, []);

  if (!FORM_ENDPOINT && !CONTACT_EMAIL) {
    return (
      <div className="flex flex-col items-start gap-5">
        <p className="max-w-[46ch] text-lg leading-relaxed">
          {cloud ? "The waitlist" : "For now, contact"} is a form on GitHub, so you need a GitHub account and what
          you write is public. Leave out anything private
        </p>
        <a
          href={WAITLIST_URL}
          className="press inline-flex min-h-14 w-full items-center justify-center bg-field-ink px-7 text-lg font-bold text-field hover:bg-field-ink-deep sm:w-auto"
        >
          {cloud ? "Join the Waitlist on GitHub" : "Open the Form on GitHub"}
        </a>
      </div>
    );
  }

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    if (data.get("website")) return; // filled only by bots
    const entry = {
      form: kind,
      email: String(data.get("email") ?? "").trim(),
      topic: String(data.get("topic") ?? (cloud ? "KubeiQ Cloud waitlist" : "")),
      clusters: String(data.get("clusters") ?? "").trim(),
      message: String(data.get("message") ?? "").trim(),
      page: window.location.pathname,
    };

    if (!FORM_ENDPOINT) {
      const subject = cloud ? "KubeiQ Cloud waitlist" : `KubeiQ: ${entry.topic}`;
      const lines = [entry.message, entry.clusters && `Clusters: ${entry.clusters}`, `Reply to: ${entry.email}`];
      const body = lines.filter(Boolean).join("\n\n");
      window.location.href = `mailto:${CONTACT_EMAIL}?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(body)}`;
      return;
    }

    setState("sending");
    try {
      const response = await fetch(FORM_ENDPOINT, {
        method: "POST",
        headers: { "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify(entry),
      });
      setState(response.ok ? "sent" : "failed");
    } catch {
      setState("failed");
    }
  };

  if (state === "sent") {
    return (
      <p role="status" className="max-w-[40ch] text-2xl font-extrabold leading-snug tracking-[-0.02em]">
        {cloud ? "You are on the list. We will write when the private beta opens" : "Sent. We will answer by email"}
      </p>
    );
  }

  return (
    <form onSubmit={submit} className="flex w-full max-w-[560px] flex-col gap-5">
      <div className="flex flex-col gap-2">
        <label htmlFor={`${id}-email`} className={label}>
          Work Email
        </label>
        <input
          id={`${id}-email`}
          name="email"
          type="email"
          required
          autoComplete="email"
          spellCheck={false}
          placeholder="you@company.com"
          className={field}
        />
      </div>
      {topics.length > 0 && (
        <div className="flex flex-col gap-2">
          <label htmlFor={`${id}-topic`} className={label}>
            What It Is About
          </label>
          <select ref={select} id={`${id}-topic`} name="topic" defaultValue={topics[0]} className={`${field} appearance-auto`}>
            {topics.map((t) => (
              <option key={t}>{t}</option>
            ))}
          </select>
        </div>
      )}
      <div className="flex flex-col gap-2">
        <label htmlFor={`${id}-clusters`} className={label}>
          How Many Clusters <span className="font-medium">(optional)</span>
        </label>
        <input id={`${id}-clusters`} name="clusters" inputMode="numeric" maxLength={12} placeholder="8" className={field} />
      </div>
      <div className="flex flex-col gap-2">
        <label htmlFor={`${id}-message`} className={label}>
          {cloud ? "What You Would Need From It" : "Your Message"}{" "}
          {cloud && <span className="font-medium">(optional)</span>}
        </label>
        <textarea
          id={`${id}-message`}
          name="message"
          rows={4}
          maxLength={4000}
          required={!cloud}
          className={`${field} py-3 leading-relaxed`}
        />
      </div>
      {/* Off screen and out of the tab order: people never see it, bots fill it in. */}
      <div aria-hidden className="absolute -left-[9999px] h-0 w-0 overflow-hidden">
        <label>
          Website
          <input name="website" tabIndex={-1} autoComplete="off" />
        </label>
      </div>
      <button
        type="submit"
        disabled={state === "sending"}
        className="press inline-flex min-h-14 w-full items-center justify-center bg-field-ink px-7 text-lg font-bold text-field hover:bg-field-ink-deep disabled:opacity-60 sm:w-auto sm:self-start"
      >
        {state === "sending"
          ? "Sending"
          : FORM_ENDPOINT
            ? cloud
              ? "Join the Waitlist"
              : "Send"
            : "Write the Email"}
      </button>
      {!FORM_ENDPOINT && (
        <p className="max-w-[46ch] text-base leading-relaxed">
          This opens your email program with the message filled in. Nothing is sent until you send it
        </p>
      )}
      {state === "failed" && (
        <p role="alert" className="max-w-[46ch] text-base font-semibold leading-relaxed">
          That did not go through. Try again in a minute
          {CONTACT_EMAIL ? (
            <>
              , or write to <a className="underline underline-offset-4" href={`mailto:${CONTACT_EMAIL}`}>{CONTACT_EMAIL}</a>
            </>
          ) : (
            <>
              , or use the <a className="underline underline-offset-4" href={WAITLIST_URL}>form on GitHub</a>
            </>
          )}
        </p>
      )}
    </form>
  );
}

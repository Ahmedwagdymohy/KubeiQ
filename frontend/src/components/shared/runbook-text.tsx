import { AnswerText } from "@/components/doctor/answer-text";

const HEADING = /^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$/;

type Part = { heading: string | null; text: string };

function parts(body: string): Part[] {
  const found: Part[] = [{ heading: null, text: "" }];
  let fenced = false;
  for (const line of body.replace(/\r\n/g, "\n").split("\n")) {
    if (/^\s*```/.test(line)) fenced = !fenced;
    const heading = fenced ? null : line.match(HEADING);
    if (heading) found.push({ heading: heading[1], text: "" });
    else found[found.length - 1].text += `${line}\n`;
  }
  return found.filter((p) => p.heading !== null || p.text.trim());
}

/**
 * A runbook's Markdown, shown safely: headings, paragraphs, lists, code, bold and links, each
 * built as an element. Nothing in the text is ever used as HTML, and a link goes only to an
 * http(s) address or a page of the app (see `AnswerText`).
 */
export function RunbookText({ body, cluster = null }: { body: string; cluster?: string | null }) {
  return (
    <div className="flex flex-col gap-3 text-sm leading-relaxed text-fg/90">
      {parts(body).map((part, i) => (
        <div key={i} className="flex flex-col gap-2">
          {part.heading && <h5 className="font-semibold text-fg">{part.heading}</h5>}
          {part.text.trim() && <AnswerText text={part.text} cluster={cluster} />}
        </div>
      ))}
    </div>
  );
}

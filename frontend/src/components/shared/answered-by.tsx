import type { AnsweredBy as Answer } from "@/lib/api";

/** Said only when another model stood in: which one answered, so a switch is never silent. */
export function AnsweredBy({ answer }: { answer: Answer }) {
  if (!answer.fell_back || !answer.model) return null;
  return (
    <p className="text-[13px] text-subtle">
      Answered by <span className="break-all">{answer.model}</span>. The model chosen for this did not answer
    </p>
  );
}

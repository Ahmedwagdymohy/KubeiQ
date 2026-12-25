import { API_BASE_URL, ApiError, type IncidentReport } from "@/lib/api";

/** What a public link holds: the fields of a report a stranger may see. */
type SharedIssue = Pick<
  IncidentReport["issues"][number],
  | "title"
  | "workload"
  | "kind"
  | "namespace"
  | "severity"
  | "confidence"
  | "since"
  | "recurrence"
  | "state"
  | "root_cause"
  | "explanation"
  | "evidence"
  | "fix_steps"
  | "prevention"
  | "impact"
  | "affected"
>;
type Answer = Pick<IncidentReport, "title" | "single" | "made" | "facts" | "summary" | "timeline" | "timeline_note"> & {
  issues: SharedIssue[];
  left_out: number;
  expires_at: string;
};
export type Shared = { report: IncidentReport; leftOut: number; expiresAt: string };

/** The address to send. The token is after the #, which browsers never send to a server. */
export const shareUrl = (token: string) => `${window.location.origin}/shared#${token}`;

/** Open a public link. Not through `api`: no cookie goes along, whoever is signed in here. */
export async function openShared(token: string): Promise<Shared> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE_URL}/api/v1/shared-report`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ token }),
      credentials: "omit",
      cache: "no-store",
      referrerPolicy: "no-referrer",
    });
  } catch {
    throw new ApiError("KubeiQ did not answer. Check your connection and try again", 0);
  }
  if (response.status === 429) throw new ApiError("Too many requests. Try again in a minute", 429);
  if (response.status >= 500) throw new ApiError("KubeiQ had a problem. Try again in a moment", response.status);
  if (!response.ok) throw new ApiError("This link does not work", 404);
  const answer = (await response.json()) as Answer;
  return {
    leftOut: answer.left_out,
    expiresAt: answer.expires_at,
    report: {
      ...answer,
      link: null,
      filename: "",
      slack: "",
      markdown: "",
      issues: answer.issues.map((issue, i) => ({
        ...issue,
        incident_id: String(i),
        resolved: null,
        history: null,
        note: null,
        note_by: null,
        commands: [],
        fixes: true,
        verify: [],
      })),
    },
  };
}

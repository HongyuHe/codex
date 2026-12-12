export type Device = [string, string, number, number];
export type Topology = { devices: Device[]; links: [string, string][] };
export type Mode = "Tutor" | "Assistant" | "Autopilot";
export type Grant = {
  mode: Exclude<Mode, "Tutor">;
  device: string;
  operation: string;
  command: string;
  approval: boolean;
  changes: boolean;
};
export type Policy = {
  modes: Mode[];
  defaultMode: Mode;
  maxActions: number;
  timeoutSeconds: number;
  approvalSeconds: number;
  grants: Grant[];
};
export type Action = Omit<Grant, "mode"> & {
  id: string;
  mode: Mode;
  status:
    | "pending"
    | "running"
    | "completed"
    | "failed"
    | "rejected"
    | "cancelled"
    | "denied"
    | "expired";
  output?: string;
  exitCode?: number;
  reason?: string;
};
export type Usage = {
  session: number;
  weekly: number;
  sessionLimit: number;
  weeklyLimit: number;
  week: string;
};
export type Profile = {
  name: string;
  demo: boolean;
  user: string;
  staff: boolean;
  asn: number;
  lab: string;
  model: string;
  captureInput: boolean;
  captureEdits: boolean;
  shellEvents: boolean;
  topology: Topology;
  policy: Policy;
  usage: Usage;
};
export type Visit = {
  id: string;
  student: string;
  name: string;
  asn: number;
  lab: string;
  model: string;
  started: number;
  ended: number | null;
  status: string;
  events: number;
  tokens: number;
};
export type Entry = {
  seq: number;
  time_ns: number;
  device: string | null;
  type: string;
  data: string | null;
  fields: {
    actor?: string;
    operation?: string;
    mode?: Mode;
    approval?: boolean;
    approved?: boolean;
    changes?: boolean;
    reason?: string;
    segment?: string;
    cols?: number;
    rows?: number;
    command_id?: string;
    supported?: boolean;
    protocol?: string;
    command?: string;
    source?: string;
    text?: string;
    context?: string;
    value?: string;
    action?: string;
    removed?: number;
    start?: number;
    key?: string;
    tokens?: number;
    held?: boolean;
    result_code?: number;
    exit_code?: number;
    mode_before?: string;
    mode_after?: string;
    status?: string;
  };
};
export type Send = (type: string, details?: Record<string, unknown>) => void;

export async function api<T>(path: string, data?: object): Promise<T> {
  const result = await fetch(
    "/api/" + path,
    data === undefined
      ? {}
      : {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(data),
        },
  );
  if (!result.ok)
    throw new Error(
      result.status === 401
        ? "Check your course access code."
        : "Course service unavailable.",
    );
  return result.json();
}

export function decode(s: string) {
  return Uint8Array.from(atob(s), (c) => c.charCodeAt(0));
}

export function elapsed(seconds: number) {
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  return [h, m, Math.floor(seconds % 60)]
    .map((x) => String(x).padStart(2, "0"))
    .join(":");
}

export function displayModel(slug: string) {
  return slug
    .replace(/^gpt-/, "GPT-")
    .replace(/-([a-z])/, (_, c) => " " + c.toUpperCase());
}

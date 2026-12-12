import { useEffect, useMemo, useRef, useState } from "react";
import { Terminal } from "@xterm/xterm";
import {
  ArrowLeft,
  Download,
  History as HistoryIcon,
  Pause,
  Play,
  RefreshCw,
  Search,
} from "lucide-react";
import {
  api,
  decode,
  elapsed,
  displayModel,
  type Entry,
  type Profile,
  type Visit,
} from "./api";
import { terminalOptions } from "./Terminals";

const date = (seconds: number) =>
  new Date(seconds * 1000).toLocaleString(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  });

function Replay({ events }: { events: Entry[] }) {
  const segments = useMemo(
    () => events.filter((e) => e.type === "device_start"),
    [events],
  );
  const [selected, setSelected] = useState(0);
  const start = segments[selected];
  const frames = useMemo(
    () => events.filter((e) => e.fields.segment === start?.fields.segment),
    [events, start],
  );
  const [playing, setPlaying] = useState(false);
  const [position, setPosition] = useState(0);
  const [speed, setSpeed] = useState(1);
  const container = useRef<HTMLDivElement>(null);
  const seek = useRef<((time: number) => void) | null>(null);
  const duration = (frames.at(-1)?.time_ns || 0) - (start?.time_ns || 0);
  useEffect(() => {
    if (!container.current || !start) return;
    const screen = new Terminal({
      ...terminalOptions,
      disableStdin: true,
      cursorBlink: false,
      cols: start.fields.cols,
      rows: start.fields.rows,
      fontSize: 12,
    });
    screen.open(container.current);
    let index = 0;
    let target = start.time_ns;
    let writing = false;
    let disposed = false;

    // xterm parses writes asynchronously. Finish each write before resizing or rewinding.
    function render() {
      if (disposed || writing) return;
      if (index && frames[index - 1].time_ns > target) {
        screen.reset();
        screen.resize(start.fields.cols!, start.fields.rows!);
        index = 0;
      }
      while (index < frames.length && frames[index].time_ns <= target) {
        const e = frames[index++];
        if (e.type === "resize") screen.resize(e.fields.cols!, e.fields.rows!);
        if ((e.type === "output" || e.type === "stderr") && e.data) {
          writing = true;
          screen.write(decode(e.data), () => {
            writing = false;
            render();
          });
          return;
        }
      }
    }
    seek.current = (time) => {
      target = start.time_ns + time;
      render();
    };
    return () => {
      disposed = true;
      seek.current = null;
      screen.dispose();
    };
  }, [frames, start]);
  useEffect(() => {
    seek.current?.(position);
  }, [position, start]);
  useEffect(() => {
    if (!playing) return;
    let at = performance.now();
    const id = setInterval(() => {
      const now = performance.now();
      const diff = (now - at) * 1e6 * speed;
      at = now;
      setPosition((current) => Math.min(current + diff, duration));
    }, 40);
    return () => clearInterval(id);
  }, [playing, speed, duration]);
  useEffect(() => {
    if (position >= duration) setPlaying(false);
  }, [position, duration]);
  if (!start) return <div className="empty">No terminal was opened.</div>;
  return (
    <div className="player">
      <div className="row">
        <h2>Terminal replay</h2>
        <div className="grow" />
        <select
          aria-label="Terminal recording"
          value={selected}
          onChange={(e) => {
            setPlaying(false);
            setPosition(0);
            setSelected(Number(e.target.value));
          }}
        >
          {segments.map((item, i) => (
            <option key={i} value={i}>
              {i + 1}. {item.fields.actor === "codex" ? "Codex" : "Student"} /{" "}
              {item.device}
              {item.fields.operation
                ? " / " + item.fields.operation
                : ""} at {elapsed(item.time_ns / 1e9)}
            </option>
          ))}
        </select>
      </div>
      <div className="play-screen" ref={container} />
      <div className="controls">
        <button
          className="icon"
          disabled={!duration}
          title={playing ? "Pause" : "Play"}
          onClick={() => {
            if (position >= duration) setPosition(0);
            setPlaying(!playing);
          }}
        >
          {playing ? <Pause /> : <Play />}
        </button>
        <input
          type="range"
          aria-label="Playback time"
          aria-valuetext={elapsed(position / 1e9)}
          value={position}
          min={0}
          max={duration}
          step="any"
          onChange={(e) => setPosition(Number(e.target.value))}
        />
        <small>
          {elapsed(position / 1e9)} / {elapsed(duration / 1e9)}
        </small>
        <select
          aria-label="Speed"
          value={speed}
          onChange={(e) => setSpeed(Number(e.target.value))}
        >
          {[1, 2, 4, 8].map((x) => (
            <option key={x} value={x}>
              {x}×
            </option>
          ))}
        </select>
      </div>
    </div>
  );
}

function commandKey({ fields }: Entry) {
  return fields.segment + "/" + fields.command_id;
}

function actionLabel({ fields }: Entry) {
  switch (fields.status) {
    case "pending":
      return "Approval requested";
    case "running":
      return fields.approval ? "Running" : "Running automatically";
    case "rejected":
      return "Rejected by student";
    case "expired":
      return "Approval expired";
    case "denied":
      return "Denied by policy";
    default:
      return fields.status;
  }
}

function Timeline({ events }: { events: Entry[] }) {
  const [edits, setEdits] = useState(false);
  const endings = new Map(
    events
      .filter((e) => e.type === "command_end")
      .map((e) => [commandKey(e), e.fields]),
  );
  return (
    <div className="timeline">
      <div className="row">
        <h2>Activity</h2>
        <div className="grow" />
        <label>
          <input
            type="checkbox"
            checked={edits}
            onChange={(e) => setEdits(e.target.checked)}
          />{" "}
          Show inputs
        </label>
      </div>
      <div className="entries">
        {events.map((e) => {
          const f = e.fields;
          const actor =
            f.actor === "codex" || f.source === "codex" ? "Codex" : "Student";
          let title = e.type.replaceAll("_", " ");
          let body = "";
          switch (e.type) {
            case "device_start":
              title = actor + " opened " + e.device;
              break;
            case "device_end":
              title = actor + " closed " + e.device;
              break;
            case "mode":
              title = "Codex mode / " + f.mode;
              break;
            case "mode_denied":
              title = "Mode denied / " + f.mode;
              break;
            case "device_denied":
              title = "Device denied / " + e.device;
              break;
            case "decision":
              title =
                "Student " +
                (f.approved ? "approved" : "rejected") +
                " Codex command on " +
                e.device;
              break;
            case "invalid_decision":
              title = "Invalid approval decision ignored";
              break;
            case "action":
              title =
                "Codex / " + f.mode + " / " + e.device + " / " + actionLabel(e);
              body = [
                f.status === "pending" ||
                f.status === "denied" ||
                (f.status === "running" && !f.approval)
                  ? f.command || f.operation
                  : "",
                f.reason,
              ]
                .filter(Boolean)
                .join("\n");
              break;
            case "device_selected":
              title = "Selected " + e.device;
              break;
            case "application_capability":
              title = e.device + " vtysh command reports";
              if (f.supported) title += " available";
              else if (f.protocol === "absent") title += " unavailable";
              else title += " unsupported";
              break;
            case "command_start": {
              const result = endings.get(commandKey(e));
              title =
                actor +
                " / " +
                e.device +
                (f.source === "vtysh_reported" ? " vtysh" : "") +
                " command";
              if (result?.exit_code != null)
                title += " / exit " + result.exit_code;
              else if (result?.result_code != null)
                title += " / FRR result " + result.result_code;
              else title += " / result unknown";
              body = f.command || "";
              break;
            }
            case "prompt":
              title =
                (f.source === "suggestion"
                  ? "Selected a suggestion on "
                  : "Asked Codex on ") + e.device;
              body = f.text || "";
              break;
            case "reply":
              title = "Codex";
              body = f.text || "";
              break;
            case "stop":
              title = "Requested stop";
              break;
            case "turn_end":
              if (f.status !== "interrupted") return null;
              title = "Response stopped";
              break;
            case "model_usage":
              title = f.held
                ? "Usage pending"
                : f.tokens?.toLocaleString() + " tokens used";
              break;
            case "edit":
              if (!edits) return null;
              title = "Draft / " + f.action;
              body =
                f.key ||
                "At " +
                  f.start +
                  ", removed " +
                  f.removed +
                  ", inserted " +
                  JSON.stringify(f.value);
              break;
            case "input":
              if (!edits) return null;
              title = e.device + " input";
              body = JSON.stringify(new TextDecoder().decode(decode(e.data!)));
              break;
            case "connection_failed":
              title = "Could not connect to " + e.device;
              break;
            case "session_start":
            case "session_end":
            case "quota_denied":
            case "interrupt_error":
            case "agent_error":
            case "count_failed":
            case "model_denied":
            case "trace":
              break;
            default:
              return null;
          }
          return (
            <article key={e.seq}>
              <small>{elapsed(e.time_ns / 1e9)}</small>
              <div>
                <b>{title}</b>
                {body && <pre>{body}</pre>}
                {f.context && (
                  <details>
                    <summary>Shared output</summary>
                    <pre>{f.context}</pre>
                  </details>
                )}
              </div>
            </article>
          );
        })}
      </div>
    </div>
  );
}

export function History({ profile }: { profile: Profile }) {
  const [list, setList] = useState<Visit[]>([]);
  const [selected, setSelected] = useState<Visit>();
  const [events, setEvents] = useState<Entry[]>([]);
  const [query, setQuery] = useState("");
  const [version, setVersion] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  useEffect(() => {
    let stale = false;
    async function load() {
      setError("");
      setLoading(true);
      const sessions = await api<Visit[]>("sessions");
      if (stale) return;
      setList(sessions);
      if (selected) {
        const rows: Entry[] = [];
        const last =
          sessions.find((s) => s.id === selected.id)?.events || selected.events;
        while (!stale && rows.length < last) {
          const page = await api<Entry[]>(
            "sessions/" + selected.id + "/events?after=" + rows.length,
          );
          if (!page.length) break;
          rows.push(...page);
        }
        if (!stale) setEvents(rows);
      }
      if (!stale) setLoading(false);
    }
    load().catch(() => {
      if (!stale) setError("Could not read sessions. Refresh to try again.");
    });
    return () => {
      stale = true;
    };
  }, [version, selected]);
  const matches = list.filter((row) =>
    [row.name, row.student, row.lab, "AS " + row.asn]
      .join(" ")
      .toLowerCase()
      .includes(query.toLowerCase()),
  );
  return (
    <main className="history-view">
      <div className="history-title">
        {selected && (
          <button
            className="icon"
            title="All sessions"
            onClick={() => {
              setSelected(undefined);
              setEvents([]);
            }}
          >
            <ArrowLeft />
          </button>
        )}
        <h1>
          {selected
            ? selected.name + " / AS " + selected.asn
            : profile.staff
              ? "Course activity"
              : "Session history"}
        </h1>
        {selected && <span>{date(selected.started)}</span>}
        <div className="grow" />
        {!selected && (
          <label className="search">
            <Search size={16} />
            <input
              placeholder="Search sessions"
              aria-label="Search sessions"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
          </label>
        )}
        <button
          title="Refresh sessions"
          className="icon"
          onClick={() => setVersion((v) => v + 1)}
        >
          <RefreshCw />
        </button>
        {selected && (
          <a
            className="download"
            href={"/api/sessions/" + selected.id + "/export"}
            download
          >
            <Download size={16} />
            Export
          </a>
        )}
      </div>
      {error ? (
        <p className="error">{error}</p>
      ) : loading ? (
        <p className="empty">Loading activity…</p>
      ) : selected ? (
        <div className="record card">
          <Replay events={events} />
          <Timeline events={events} />
        </div>
      ) : (
        <div className="sessions card">
          <div className="session-row heading">
            <span>Session</span>
            <span>Started</span>
            <span>Model</span>
            <span>Tokens</span>
            <span>Status</span>
          </div>
          {matches.map((row) => (
            <button
              key={row.id}
              className="session-row"
              onClick={() => setSelected(row)}
            >
              <span>
                <b>{row.name}</b>
                <small>
                  {row.lab} / AS {row.asn}
                </small>
              </span>
              <span>{date(row.started)}</span>
              <span>{displayModel(row.model)}</span>
              <span>{row.tokens.toLocaleString()}</span>
              <span className={"status " + row.status}>{row.status}</span>
            </button>
          ))}
          {!matches.length && (
            <div className="empty">
              <HistoryIcon />
              No matching sessions
            </div>
          )}
        </div>
      )}
    </main>
  );
}

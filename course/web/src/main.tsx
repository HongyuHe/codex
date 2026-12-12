import { createRoot } from "react-dom/client";
import { useState, useRef, useCallback, useEffect } from "react";
import {
  Activity,
  ArrowRight,
  ChevronDown,
  History as HistoryIcon,
  LayoutDashboard,
  LogOut,
  X,
  Info,
  CircleHelp,
} from "lucide-react";
import {
  api,
  decode,
  elapsed,
  type Action,
  type Mode,
  type Profile,
  type Send,
  type Usage,
} from "./api";
import { Topology } from "./Topology";
import { Terminals } from "./Terminals";
import { Assistant, type Message } from "./Assistant";
import { History } from "./History";
import type { Terminal } from "@xterm/xterm";
import "@fontsource-variable/inter/wght.css";
import "@fontsource/ibm-plex-mono/latin-400.css";
import "@fontsource/ibm-plex-mono/latin-600.css";
import "@xterm/xterm/css/xterm.css";
import "./style.css";

function Brand() {
  return (
    <div className="brand">
      <svg
        width="34"
        height="34"
        viewBox="0 0 36 36"
        fill="none"
        aria-hidden="true"
      >
        <path d="M3 11 18 3 33 11 18 19Z" fill="#ff8652" />
        <path d="M3 11 14.5 17.2V33L3 26.5Z" fill="#ef4c14" />
        <path d="M33 11 21.5 17.2V33L33 26.5Z" fill="#ff6429" />
        <path
          d="M3 11 18 19 33 11"
          stroke="white"
          strokeWidth="2.4"
          strokeLinejoin="round"
        />
      </svg>
      Twinet
    </div>
  );
}

function Notice({ profile }: { profile: Profile }) {
  return (
    <div className="notice">
      <p>
        Course staff can replay terminal output, device changes, submitted
        questions and Codex replies. Sessions include mode changes, approvals,
        rejections, token usage and model traces. When Codex runs a command, the
        command output goes back to Codex.
      </p>
      {profile.captureInput && (
        <p>
          Terminal input is recorded, including text hidden by a remote prompt.
          Keep personal passwords and keys out of the lab.
        </p>
      )}
      {profile.captureEdits && (
        <p>The Codex prompt box also records edits, deleted text and pastes.</p>
      )}
      {profile.shellEvents && (
        <p>Supported shells report command text and results.</p>
      )}
      {profile.demo && (
        <p>
          The local demo uses simulated devices, scripted answers and estimated
          token counts. Type help in the terminal to see available commands.
        </p>
      )}
    </div>
  );
}

function Login({
  profile,
  refresh,
}: {
  profile: Profile;
  refresh: () => void;
}) {
  const [error, setError] = useState("");
  return (
    <main className="login">
      <form
        className="card"
        onSubmit={async (e) => {
          e.preventDefault();
          const data = new FormData(e.currentTarget);
          try {
            await api("login", {
              code: String(data.get("code")).trim(),
              consent: data.has("consent"),
            });
            refresh();
          } catch (err) {
            setError((err as Error).message);
          }
        }}
      >
        <Brand />
        <h1>Sign in to your lab</h1>
        <label>
          Course access code
          <input
            required
            name="code"
            type="password"
            autoComplete="current-password"
          />
        </label>
        <Notice profile={profile} />
        <label className="consent">
          <input name="consent" type="checkbox" required />I understand and
          agree to lab recording.
        </label>
        {error && <div className="error">{error}</div>}
        <button className="primary">
          Continue <ArrowRight size={17} />
        </button>
      </form>
    </main>
  );
}

function Timer() {
  const [start] = useState(Date.now);
  const [duration, setDuration] = useState(0);
  useEffect(() => {
    const id = setInterval(
      () => setDuration((Date.now() - start) / 1000),
      1000,
    );
    return () => clearInterval(id);
  }, [start]);
  return <span className="timer">{elapsed(duration)}</span>;
}

function Lab({ profile }: { profile: Profile }) {
  const [history, setHistory] = useState(profile.staff);
  const [menu, setMenu] = useState(false);
  const [notice, setNotice] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const [expanded, setExpanded] = useState("");
  const [device, setDevice] = useState(profile.topology.devices[0]?.[0] || "");
  const [tabs, setTabs] = useState([device]);
  const [connected, setConnected] = useState<string[]>([]);
  const [failures, setFailures] = useState<string[]>([]);
  const [usage, setUsage] = useState<Usage>(profile.usage);
  const [messages, setMessages] = useState<Message[]>([]);
  const [mode, setMode] = useState<Mode>(
    profile.policy?.defaultMode ?? "Tutor",
  );
  const [switching, setSwitching] = useState(false);
  const pending = useRef(new Map<string, number>());
  const [busy, setBusy] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [state, setState] = useState("connecting");
  const consoles = useRef(new Map<string, Terminal>());
  const socket = useRef<WebSocket | null>(null);
  const send: Send = useCallback((type, details = {}) => {
    if (socket.current?.readyState === WebSocket.OPEN)
      socket.current.send(JSON.stringify({ type, ...details }));
  }, []);
  useEffect(() => {
    if (profile.staff) return;
    const ws = new WebSocket(
      (location.protocol === "https:" ? "wss://" : "ws://") +
        location.host +
        "/api/live",
    );
    socket.current = ws;
    ws.onmessage = (event) => {
      const msg = JSON.parse(event.data);
      switch (msg.type) {
        case "ready":
          setState("ready");
          setUsage(msg.usage);
          setMode(msg.mode);
          break;
        case "mode":
          setSwitching(false);
          setMode(msg.mode);
          if (msg.error)
            setMessages((list) => [
              ...list,
              { role: "error", text: msg.error },
            ]);
          break;
        case "action": {
          const action: Action = msg;
          if (action.status === "pending" && action.approval) {
            if (!pending.current.has(action.id))
              pending.current.set(
                action.id,
                Date.now() + profile.policy.approvalSeconds * 1000,
              );
          } else pending.current.delete(action.id);
          setMessages((list) => {
            const index = list.findIndex(
              (m) => m.role === "action" && m.action.id === action.id,
            );
            if (index === -1) return [...list, { role: "action", action }];
            const updated = [...list];
            const existing = list[index];
            if (existing.role === "action")
              updated[index] = {
                role: "action",
                action: { ...existing.action, ...action },
              };
            return updated;
          });
          break;
        }
        case "usage":
          setUsage(msg.usage);
          break;
        case "opened":
          setConnected((list) => Array.from(new Set([...list, msg.device])));
          setFailures((list) => list.filter((d) => d !== msg.device));
          break;
        case "closed":
        case "connection_failed":
          setConnected((list) => list.filter((d) => d !== msg.device));
          setFailures((list) =>
            list.includes(msg.device) ? list : [...list, msg.device],
          );
          break;
        case "output":
          consoles.current.get(msg.device)?.write(decode(msg.bytes));
          break;
        case "delta":
        case "reply":
          setMessages((list) => {
            const prev = list.at(-1);
            const replace = prev?.role === "agent" && prev.streaming;
            const text =
              msg.type === "delta" && replace ? prev.text + msg.text : msg.text;
            return [
              ...(replace ? list.slice(0, -1) : list),
              { role: "agent", text, streaming: msg.type === "delta" },
            ];
          });
          break;
        case "done":
          pending.current.clear();
          setBusy(false);
          setStopping(false);
          setUsage(msg.usage);
          if (msg.error)
            setMessages((list) => [
              ...list,
              { role: "error", text: msg.error },
            ]);
          else if (msg.interrupted)
            setMessages((list) => [
              ...list,
              { role: "stopped", text: "Response stopped." },
            ]);
          break;
      }
    };
    ws.onclose = () => {
      pending.current.clear();
      setState("closed");
      setBusy(false);
    };
    const close = () => ws.close(1000);
    window.addEventListener("pagehide", close);
    return () => {
      window.removeEventListener("pagehide", close);
      close();
    };
  }, [profile]);
  useEffect(() => {
    if (notice) dialog.current?.showModal();
  }, [notice]);
  useEffect(() => {
    const escape = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || dialog.current?.open || e.defaultPrevented)
        return;
      if (menu) setMenu(false);
      else setExpanded("");
    };
    window.addEventListener("keydown", escape);
    return () => window.removeEventListener("keydown", escape);
  }, [menu]);

  function choose(name: string) {
    if (!tabs.includes(name)) {
      setFailures((list) => list.filter((d) => d !== name));
      setTabs([...tabs, name]);
    } else send("select", { device: name });
    setDevice(name);
    if (expanded === "topology") setExpanded("");
    consoles.current.get(name)?.focus();
  }

  function close(name: string) {
    send("close", { device: name });
    setConnected((list) => list.filter((d) => d !== name));
    const other = tabs.filter((d) => d !== name);
    setTabs(other);
    if (name === device && other.length)
      choose(other[Math.min(tabs.indexOf(name), other.length - 1)]);
    else consoles.current.get(device)?.focus();
  }

  function stop() {
    pending.current.clear();
    setStopping(true);
    send("stop");
  }

  const decide = useCallback(
    (id: string, approve: boolean) => {
      const deadline = pending.current.get(id);
      pending.current.delete(id);
      if (deadline && deadline > Date.now()) send("decision", { id, approve });
    },
    [send],
  );

  function changeMode(next: Mode) {
    if (
      busy ||
      switching ||
      next === mode ||
      !profile.policy.modes.includes(next)
    )
      return;
    setSwitching(true);
    send("mode", { mode: next });
  }

  function reconnect() {
    const terminal = consoles.current.get(device);
    if (!terminal) return;
    setFailures((list) => list.filter((name) => name !== device));
    terminal.reset();
    send("open", { device, cols: terminal.cols, rows: terminal.rows });
    terminal.focus();
  }

  function ask(text: string, context: string, suggestion: boolean) {
    setBusy(true);
    setMessages((list) => [
      ...list,
      { role: "student", text, device, context },
    ]);
    send("ask", { device, text, context, suggestion });
  }

  return (
    <>
      <header>
        <Brand />
        <nav>
          {!profile.staff && (
            <button
              className={!history ? "active" : ""}
              aria-current={!history ? "page" : undefined}
              onClick={() => setHistory(false)}
            >
              <LayoutDashboard />
              Workspace
            </button>
          )}
          <button
            className={history ? "active" : ""}
            aria-current={history ? "page" : undefined}
            onClick={() => setHistory(true)}
          >
            <HistoryIcon />
            Activity
          </button>
        </nav>
        <div className="grow" />
        {profile.demo && (
          <button
            className="demo"
            title="About the demo"
            onClick={() => setNotice(true)}
          >
            Demo<span> lab</span>
          </button>
        )}
        {state === "ready" && (
          <button
            className="recording"
            onClick={() => setNotice(true)}
            title="Recording details"
          >
            <span className="dot red" />
            Recording
            <Timer />
          </button>
        )}
        <button
          className="profile"
          onClick={() => setMenu(!menu)}
          aria-expanded={menu}
          title="Account"
        >
          <span className="avatar">
            {profile.name
              .split(" ")
              .map((n) => n[0])
              .join("")
              .slice(0, 2)}
          </span>
          <span>{profile.name}</span>
          <ChevronDown size={14} />
        </button>
        {menu && (
          <>
            <div className="scrim" onClick={() => setMenu(false)} />
            <div className="popover profile-menu">
              <div>
                {profile.name}
                <small>
                  {profile.staff
                    ? "Course staff"
                    : "AS " + profile.asn + " / " + profile.lab}
                </small>
              </div>
              <button
                onClick={() => {
                  setNotice(true);
                  setMenu(false);
                }}
              >
                <Info size={16} />
                Recording details
              </button>
              {!profile.staff && (
                <button onClick={() => location.reload()}>
                  <Activity size={16} />
                  New session
                </button>
              )}
              {!profile.demo && (
                <button
                  onClick={async () => {
                    await api("logout", {});
                    location.reload();
                  }}
                >
                  <LogOut size={16} />
                  Sign out
                </button>
              )}
            </div>
          </>
        )}
      </header>
      {notice && (
        <dialog
          ref={dialog}
          className="modal"
          aria-label="Recording details"
          onClose={() => setNotice(false)}
          onClick={() => dialog.current?.close()}
        >
          <section className="card" onClick={(e) => e.stopPropagation()}>
            <div className="row">
              <CircleHelp size={19} />
              <h2>Recording details</h2>
              <div className="grow" />
              <button
                title="Close"
                className="icon"
                onClick={() => dialog.current?.close()}
              >
                <X />
              </button>
            </div>
            <Notice profile={profile} />
          </section>
        </dialog>
      )}
      {history && <History profile={profile} />}
      {!profile.staff && state === "ready" && (
        <main className={"workspace " + expanded} hidden={history}>
          <div className="lab-column">
            <Topology
              profile={profile}
              device={device}
              connected={connected}
              select={choose}
              expanded={expanded === "topology"}
              expand={() => setExpanded(expanded ? "" : "topology")}
            />
            <Terminals
              {...{
                device,
                connected,
                tabs,
                choose,
                close,
                profile,
                consoles,
                send,
                failures,
                reconnect,
              }}
              expanded={expanded === "console"}
              expand={() => setExpanded(expanded ? "" : "console")}
            />
          </div>
          <Assistant
            {...{
              profile,
              usage,
              device,
              consoles,
              messages,
              busy,
              send,
              ask,
              stop,
              stopping,
              mode,
              switching,
              changeMode,
              decide,
            }}
            connected={connected.includes(device)}
          />
        </main>
      )}
      {!history && state !== "ready" && (
        <div className="empty">
          {state === "connecting" ? (
            "Opening lab…"
          ) : (
            <>
              Session ended
              <button className="primary" onClick={() => location.reload()}>
                Reconnect
              </button>
            </>
          )}
        </div>
      )}
    </>
  );
}

function App() {
  const [profile, setProfile] = useState<Profile>();
  const [error, setError] = useState("");
  function refresh() {
    api<Profile>("me")
      .then(setProfile)
      .catch((e) => setError(e.message));
  }
  useEffect(refresh, []);
  if (error)
    return (
      <div className="empty">
        {error}
        <button className="primary" onClick={() => location.reload()}>
          Retry
        </button>
      </div>
    );
  if (!profile) return <div className="empty">Loading…</div>;
  if (!profile.user) return <Login profile={profile} refresh={refresh} />;
  return <Lab profile={profile} />;
}

createRoot(document.getElementById("root")!).render(<App />);

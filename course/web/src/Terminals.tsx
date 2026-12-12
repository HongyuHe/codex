import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Terminal } from "@xterm/xterm";
import { FitAddon } from "@xterm/addon-fit";
import {
  ChevronRight,
  Eraser,
  Maximize2,
  Minimize2,
  Plus,
  SquareTerminal,
  X,
} from "lucide-react";
import type { MutableRefObject } from "react";
import type { Profile, Send } from "./api";

export const terminalOptions = {
  fontFamily: '"IBM Plex Mono", monospace',
  fontSize: 14,
  lineHeight: 1.36,
  cursorBlink: true,
  scrollback: 5000,
  theme: {
    background: "#181b21",
    foreground: "#e5e8ef",
    cursor: "#ff845c",
    selectionBackground: "#404854",
    black: "#181b21",
    brightBlack: "#9399a6",
    red: "#ff8377",
    green: "#75dfb6",
    blue: "#8dbafa",
    yellow: "#ffd488",
    brightGreen: "#84e1bd",
    brightBlue: "#9abffc",
  },
};

export type Consoles = MutableRefObject<Map<string, Terminal>>;

export function deviceText(term?: Terminal) {
  if (!term) return "";
  const selected = term.getSelection();
  if (selected) return Array.from(selected).slice(-8000).join("");
  const buffer = term.buffer.active;
  let end = buffer.length;
  while (end && !buffer.getLine(end - 1)?.translateToString(true)) end--;
  let output = "";
  for (let n = Math.max(0, end - 40); n < end; n++) {
    const line = buffer.getLine(n);
    if (!line) continue;
    if (!line.isWrapped && output) output += "\n";
    output += line.translateToString(!buffer.getLine(n + 1)?.isWrapped);
  }
  return Array.from(output).slice(-8000).join("");
}

type Props = {
  profile: Profile;
  device: string;
  tabs: string[];
  connected: string[];
  failures: string[];
  consoles: Consoles;
  send: Send;
  choose: (name: string) => void;
  close: (name: string) => void;
  reconnect: () => void;
  expanded: boolean;
  expand: () => void;
};

function Pane({
  device,
  active,
  send,
  consoles,
}: {
  device: string;
  active: boolean;
  send: Send;
  consoles: Consoles;
}) {
  const el = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const box = el.current!;
    const term = new Terminal(terminalOptions);
    const fit = new FitAddon();
    term.loadAddon(fit);
    term.open(box);
    consoles.current.set(device, term);
    let opened = false;
    function resize() {
      if (!box.clientWidth || !box.clientHeight) return;
      const size = fit.proposeDimensions();
      if (!size) return;
      term.resize(Math.min(size.cols, 500), Math.min(size.rows, 250));
      if (!opened) {
        send("open", { device, cols: term.cols, rows: term.rows });
        opened = true;
      }
    }
    term.onResize((size) => {
      if (opened) send("resize", { device, ...size });
    });
    term.onData((input) => {
      const bytes = new TextEncoder().encode(input);
      for (let n = 0; n < bytes.length; n += 16384) {
        send("input", {
          device,
          bytes: btoa(String.fromCharCode(...bytes.subarray(n, n + 16384))),
        });
      }
    });
    const observer = new ResizeObserver(resize);
    observer.observe(box);
    resize();
    let mounted = true;
    document.fonts.ready.then(() => {
      if (mounted) resize();
    });
    return () => {
      mounted = false;
      observer.disconnect();
      consoles.current.delete(device);
      term.dispose();
    };
  }, [device, send, consoles]);
  useEffect(() => {
    if (active) consoles.current.get(device)?.focus();
  }, [active, device, consoles]);
  return (
    <div
      className="screen"
      role="region"
      aria-label={device + " terminal"}
      ref={el}
      hidden={!active}
    />
  );
}

export function Terminals(props: Props) {
  const {
    device,
    connected,
    tabs,
    choose,
    close,
    profile,
    consoles,
    send,
    failures,
    expand,
    expanded,
  } = props;
  const [menu, setMenu] = useState(false);
  const activeTab = useRef<HTMLDivElement>(null);
  const opener = useRef<HTMLButtonElement>(null);
  const active = tabs.includes(device)
    ? consoles.current.get(device)
    : undefined;
  const failed = tabs.includes(device) && failures.includes(device);
  useLayoutEffect(() => {
    const tab = activeTab.current;
    const strip = tab?.parentElement;
    if (!tab || !strip) return;
    const reveal = () => {
      const item = tab.getBoundingClientRect();
      const view = strip.getBoundingClientRect();
      strip.scrollLeft +=
        Math.min(0, item.left - view.left) +
        Math.max(0, item.right - view.right);
    };
    reveal();
    const observer = new ResizeObserver(reveal);
    observer.observe(strip);
    return () => observer.disconnect();
  }, [device, tabs]);
  return (
    <section className="term-panel" aria-label="Device terminals">
      <div
        className="term-head"
        onKeyDown={(e) => {
          if (menu && e.key === "Escape") {
            e.stopPropagation();
            setMenu(false);
            opener.current?.focus();
          }
        }}
        onBlur={(e) => {
          if (e.relatedTarget && !e.currentTarget.contains(e.relatedTarget))
            setMenu(false);
        }}
      >
        <div className="tabs">
          {tabs.map((name) => (
            <div
              key={name}
              ref={name === device ? activeTab : null}
              className={"tab " + (name === device ? "current" : "")}
            >
              <button
                onClick={() => choose(name)}
                aria-pressed={name === device}
              >
                <SquareTerminal size={15} />
                {name}
              </button>
              <button
                className="tab-close"
                title={"Close " + name}
                onClick={() => close(name)}
              >
                <X size={14} />
              </button>
            </div>
          ))}
        </div>
        <button
          ref={opener}
          title="Open device"
          aria-expanded={menu}
          className="icon"
          onClick={() => setMenu(!menu)}
        >
          <Plus />
        </button>
        {menu && (
          <>
            <div className="scrim" onClick={() => setMenu(false)} />
            <div className="device-menu popover">
              {profile.topology.devices.map(([name, kind]) => (
                <button
                  key={name}
                  onClick={() => {
                    choose(name);
                    setMenu(false);
                  }}
                >
                  {name}
                  <small>{kind}</small>
                </button>
              ))}
            </div>
          </>
        )}
        <div className="grow" />
        <button
          className="icon"
          title="Clear terminal"
          disabled={!active}
          onClick={() => {
            active?.clear();
            active?.focus();
          }}
        >
          <Eraser />
        </button>
        <button
          className="icon"
          title={expanded ? "Restore layout" : "Expand terminal"}
          onClick={expand}
        >
          {expanded ? <Minimize2 /> : <Maximize2 />}
        </button>
      </div>
      <div className="term-body">
        {tabs.map((name) => (
          <Pane
            key={name}
            device={name}
            active={name === device}
            send={send}
            consoles={consoles}
          />
        ))}
        {!tabs.length && (
          <button className="term-center" onClick={() => choose(device)}>
            Open {device} <ChevronRight size={16} />
          </button>
        )}
        {tabs.length > 0 && !connected.includes(device) && (
          <div className="term-center">
            {failed ? (
              <button onClick={props.reconnect}>
                {device} disconnected. Reconnect
              </button>
            ) : (
              "Connecting to " + device + "…"
            )}
          </div>
        )}
      </div>
      <div className="term-foot" role="status">
        <span
          className={"dot " + (connected.includes(device) ? "green" : "")}
        />
        {connected.includes(device)
          ? "Connected"
          : failed
            ? "Disconnected"
            : tabs.length
              ? "Connecting"
              : "No device open"}
        <span className="grow" />
        {profile.demo ? "Simulated terminal" : "SSH"}
        <span className="divider" />
        {device}
      </div>
    </section>
  );
}

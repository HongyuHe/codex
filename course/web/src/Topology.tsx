import { useRef, useState } from "react";
import {
  Maximize2,
  Minimize2,
  Minus,
  Plus,
  Scan,
  Network,
  Monitor,
  Server,
  Router,
} from "lucide-react";
import type { Profile } from "./api";

function RouterMark() {
  return (
    <g
      fill="none"
      stroke="currentColor"
      strokeWidth="2.1"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d="M-2 -2 -10 -10 M-10 -4V-10H-4 M2 2 10 10 M10 4V10H4" />
      <path d="M10 -10 2 -2 M2 -8V-2H8 M-10 10 -2 2 M-8 2H-2V8" />
    </g>
  );
}

type Props = {
  profile: Profile;
  device: string;
  connected: string[];
  select: (name: string) => void;
  expanded: boolean;
  expand: () => void;
};

export function Topology({
  profile,
  device,
  connected,
  select,
  expanded,
  expand,
}: Props) {
  const { devices, links } = profile.topology;
  const [zoom, setZoom] = useState(1);
  const [offset, setOffset] = useState([0, 0]);
  const [hover, setHover] = useState("");
  const drag = useRef<number[]>([]);
  const graph = useRef<SVGSVGElement>(null);
  const points = new Map(devices.map(([name, , x, y]) => [name, [x, y]]));
  const highlight = hover || device;

  function changeZoom(next: number) {
    setZoom(Math.max(0.65, Math.min(2.4, next)));
  }

  function reset() {
    setZoom(1);
    setOffset([0, 0]);
  }

  return (
    <section className="map card" aria-label="Topology">
      <div className="map-head">
        <div className="row">
          <Network size={18} />
          <h2>Topology</h2>
          <span className="as-label">AS {profile.asn}</span>
        </div>
        <button
          className="icon"
          title={expanded ? "Restore layout" : "Expand topology"}
          onClick={expand}
        >
          {expanded ? <Minimize2 /> : <Maximize2 />}
        </button>
      </div>
      <svg
        ref={graph}
        className="graph"
        viewBox="0 0 800 304"
        aria-label="Select a network device"
        onPointerDown={(e) => {
          if ((e.target as Element).closest("[role=button]")) return;
          e.currentTarget.setPointerCapture(e.pointerId);
          drag.current = [e.clientX, e.clientY, ...offset];
        }}
        onPointerMove={(e) => {
          if (!drag.current.length) return;
          const [x, y, ox, oy] = drag.current;
          const scale = graph.current?.getScreenCTM()?.a || 1;
          setOffset([
            ox + (e.clientX - x) / scale,
            oy + (e.clientY - y) / scale,
          ]);
        }}
        onLostPointerCapture={() => {
          drag.current = [];
        }}
        onDoubleClick={reset}
      >
        <g
          transform={
            "translate(" +
            (400 + offset[0]) +
            " " +
            (152 + offset[1]) +
            ") scale(" +
            zoom +
            ") translate(-400 -152)"
          }
        >
          {links.map(([a, b]) => {
            const [x1, y1] = points.get(a)!;
            const [x2, y2] = points.get(b)!;
            return (
              <line
                className={a === highlight || b === highlight ? "lit" : ""}
                key={a + b}
                {...{ x1, y1, x2, y2 }}
              />
            );
          })}
          {devices.map(([name, kind, x, y]) => {
            const current = device === name;
            const Icon =
              kind === "host" ? Monitor : kind === "switch" ? Server : Router;
            return (
              <g
                key={name}
                role="button"
                tabIndex={0}
                aria-label={"Open " + name + " terminal"}
                aria-pressed={current}
                className={"node " + (current ? "selected" : "")}
                transform={"translate(" + x + " " + y + ")"}
                onClick={() => select(name)}
                onMouseEnter={() => setHover(name)}
                onMouseLeave={() => setHover("")}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    select(name);
                  }
                }}
              >
                <title>
                  {name} {kind}
                </title>
                {current && <circle className="ring" r="31" />}
                <circle r="24" className="node-face" />
                {kind === "router" ? <RouterMark /> : <Icon x={-12} y={-12} />}
                {connected.includes(name) && (
                  <circle cx="18" cy="-17" r="5.5" className="online" />
                )}
                <text y="47" textAnchor="middle">
                  {name}
                </text>
              </g>
            );
          })}
        </g>
      </svg>
      <div className="map-tools">
        <button
          className="icon"
          title="Zoom out"
          disabled={zoom <= 0.65}
          onClick={() => changeZoom(zoom - 0.2)}
        >
          <Minus />
        </button>
        <button
          className="icon"
          title="Zoom in"
          disabled={zoom >= 2.4}
          onClick={() => changeZoom(zoom + 0.2)}
        >
          <Plus />
        </button>
        <button className="icon" title="Fit topology" onClick={reset}>
          <Scan />
        </button>
      </div>
    </section>
  );
}

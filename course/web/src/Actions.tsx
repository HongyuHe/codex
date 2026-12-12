import { memo, useEffect, useRef, useState } from "react";
import {
  Check,
  ShieldCheck,
  SquareTerminal,
  TriangleAlert,
  X,
} from "lucide-react";
import type { Action, Mode, Profile } from "./api";

function explanation(profile: Profile, mode: Mode) {
  if (mode === "Tutor") return "Codex suggests commands. You run them.";
  const grants = profile.policy.grants.filter((g) => g.mode === mode);
  if (mode === "Assistant" || grants.every((g) => g.approval))
    return "You approve each command. Its output goes to Codex.";
  if (grants.some((g) => g.changes && !g.approval))
    return "Codex can change devices without asking and receives command output. Check permissions first.";
  return grants.some((g) => g.approval)
    ? "Codex runs allowed commands and receives their output. Some commands need approval."
    : "Codex runs allowed commands automatically and receives their output.";
}

function Permissions({
  profile,
  mode,
  device,
}: {
  profile: Profile;
  mode: Mode;
  device: string;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [selected, setSelected] = useState(device);
  const { policy, topology } = profile;
  const grants = policy.grants.filter(
    (g) => g.mode === mode && g.device === selected,
  );
  return (
    <>
      <button
        className="permissions"
        aria-haspopup="dialog"
        title="Permissions"
        onClick={() => {
          setSelected(device);
          dialog.current?.showModal();
        }}
      >
        <ShieldCheck size={15} />
        Permissions
      </button>
      <dialog
        ref={dialog}
        className="policy-card card"
        aria-labelledby="policy-title"
        onClick={(e) => {
          if (e.target === e.currentTarget) dialog.current?.close();
        }}
      >
        <div>
          <div className="row">
            <ShieldCheck size={18} />
            <h2 id="policy-title">{mode} permissions</h2>
            <div className="grow" />
            <button
              className="icon"
              title="Close permissions"
              onClick={() => dialog.current?.close()}
            >
              <X />
            </button>
          </div>
          {mode === "Tutor" ? (
            <p>
              Codex cannot run commands on any device. It can explain commands
              and read output you attach to a question.
            </p>
          ) : (
            <>
              <p>
                {explanation(profile, mode)} Commands run separately from your
                terminal.
              </p>
              <dl className="limits">
                <div>
                  <dt>Per prompt</dt>
                  <dd>
                    {policy.maxActions}{" "}
                    {policy.maxActions === 1 ? "action" : "actions"}
                  </dd>
                </div>
                <div>
                  <dt>Command timeout</dt>
                  <dd>{policy.timeoutSeconds} s</dd>
                </div>
                <div>
                  <dt>Approval window</dt>
                  <dd>{policy.approvalSeconds} s</dd>
                </div>
              </dl>
              <label className="row">
                Device
                <select
                  value={selected}
                  onChange={(e) => setSelected(e.target.value)}
                >
                  {topology.devices.map(([name]) => (
                    <option key={name}>{name}</option>
                  ))}
                </select>
              </label>
              <div className="grants" aria-live="polite">
                {grants.length === 0 && (
                  <p>
                    Codex has no commands available on {selected} in this mode.
                  </p>
                )}
                {grants.map((g) => (
                  <div key={g.operation}>
                    <div className="grant-label">
                      <span>
                        {g.approval ? "Approval required" : "Automatic"}
                      </span>
                      {g.changes && <strong>Changes device</strong>}
                    </div>
                    <pre>{g.command}</pre>
                  </div>
                ))}
              </div>
            </>
          )}
        </div>
      </dialog>
    </>
  );
}

export type ModeProps = {
  profile: Profile;
  device: string;
  mode: Mode;
  switching: boolean;
  busy: boolean;
  changeMode: (next: Mode) => void;
};

export function ModePicker({
  profile,
  device,
  mode,
  switching,
  busy,
  changeMode,
}: ModeProps) {
  const modes = profile.policy.modes;
  return (
    <div className="mode-picker">
      <div className="row">
        <div
          role="group"
          aria-label="Codex mode"
          className="modes"
          aria-describedby="mode-note"
        >
          {modes.map((name) => (
            <button
              key={name}
              aria-pressed={name === mode}
              disabled={busy || switching || modes.length === 1}
              title={explanation(profile, name)}
              onClick={() => changeMode(name)}
            >
              {name}
            </button>
          ))}
        </div>
        <Permissions {...{ profile, device, mode }} />
      </div>
      <p id="mode-note" role="status">
        {switching ? "Changing mode…" : explanation(profile, mode)}
      </p>
    </div>
  );
}

const statusLabels: Record<Action["status"], string> = {
  pending: "Needs approval",
  running: "Running",
  completed: "Completed",
  failed: "Failed",
  rejected: "Rejected",
  cancelled: "Cancelled",
  denied: "Denied",
  expired: "Expired",
};

export type Decide = (id: string, approve: boolean) => void;

export const Command = memo(function Command({
  action,
  canDecide,
  decide,
}: {
  action: Action;
  canDecide: boolean;
  decide: Decide;
}) {
  const { device, command, mode, status, output, id } = action;
  const [sent, setSent] = useState(false);
  const outputBox = useRef<HTMLPreElement>(null);
  const follow = useRef(true);
  useEffect(() => {
    const box = outputBox.current;
    if (box && follow.current) box.scrollTop = box.scrollHeight;
  }, [output]);
  function choose(approve: boolean) {
    if (!canDecide || sent || status !== "pending") return;
    setSent(true);
    decide(id, approve);
  }
  return (
    <article
      className={"action " + status}
      aria-label={"Codex command on " + device}
    >
      <div className="action-title">
        <SquareTerminal size={15} />
        <strong>Codex</strong>
        <span>{mode}</span>
        <div className="grow" />
        <b role="status">
          {sent && status === "pending" ? "Sending…" : statusLabels[status]}
        </b>
      </div>
      <div className="action-command">
        <div className="grant-label">
          <strong>{device}</strong>
          {action.changes && (
            <span className="change">
              <TriangleAlert size={13} />
              Changes device
            </span>
          )}
        </div>
        {command && <pre dir="ltr">{command}</pre>}
      </div>
      {status === "pending" && (
        <div className="approval">
          <p>
            Run this command on <strong>{device}</strong> and share its output
            with Codex?
          </p>
          <div className="row" role="group" aria-label={"Command on " + device}>
            <button disabled={sent || !canDecide} onClick={() => choose(false)}>
              <X size={15} />
              Reject
            </button>
            <button
              className="primary"
              disabled={sent || !canDecide}
              onClick={() => choose(true)}
            >
              <Check size={15} />
              Approve
            </button>
          </div>
        </div>
      )}
      {output && (
        <div className="action-output">
          <span>Output</span>
          <pre
            ref={outputBox}
            tabIndex={0}
            onScroll={(e) => {
              const box = e.currentTarget;
              follow.current =
                box.scrollHeight - box.scrollTop - box.clientHeight < 16;
            }}
          >
            {output}
          </pre>
        </div>
      )}
      {status !== "pending" && (
        <div className="action-foot">
          {action.reason && <p>{action.reason}</p>}
          {(status === "running" ||
            status === "completed" ||
            status === "failed") && (
            <>
              <span>{action.approval ? "Approved" : "Automatic"}</span>
              {action.exitCode != null && <span>Exit {action.exitCode}</span>}
            </>
          )}
        </div>
      )}
    </article>
  );
});

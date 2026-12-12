import { memo, useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  ArrowUp,
  ArrowUpRight,
  Check,
  ChevronDown,
  Copy,
  LockKeyhole,
  Network,
  Radio,
  Route,
  Sparkles,
  Square,
  SquareTerminal,
  X,
} from "lucide-react";
import Markdown from "react-markdown";
import type { Action, Send, Usage } from "./api";
import { displayModel } from "./api";
import { deviceText, type Consoles } from "./Terminals";
import { Command, ModePicker, type ModeProps, type Decide } from "./Actions";

export type Message =
  | { role: "action"; action: Action }
  | {
      role: "student" | "agent" | "error" | "stopped";
      text: string;
      context?: string;
      device?: string;
      streaming?: boolean;
    };

// Offsets count Unicode code points so a replacement cannot split an emoji's surrogate pair.
function draftChange(before: string, after: string) {
  const oldChars = Array.from(before);
  const newChars = Array.from(after);
  let start = 0;
  while (start < oldChars.length && oldChars[start] === newChars[start])
    start++;
  let end = oldChars.length,
    nextEnd = newChars.length;
  while (
    end > start &&
    nextEnd > start &&
    oldChars[end - 1] === newChars[nextEnd - 1]
  ) {
    end--;
    nextEnd--;
  }
  return {
    start,
    removed: end - start,
    value: newChars.slice(start, nextEnd).join(""),
  };
}

function Code({ code }: { code: string }) {
  const [copyLabel, setCopyLabel] = useState("Copy");
  return (
    <div className="code">
      <pre>{code}</pre>
      <div className="code-actions">
        <button
          onClick={async () => {
            try {
              await navigator.clipboard.writeText(code);
              setCopyLabel("Copied");
            } catch {
              setCopyLabel("Copy failed");
            }
            setTimeout(() => setCopyLabel("Copy"), 1800);
          }}
        >
          {copyLabel === "Copied" ? <Check /> : <Copy />}
          {copyLabel}
        </button>
      </div>
    </div>
  );
}

const Answer = memo(function Answer({ content }: { content: string }) {
  return (
    <div className="answer">
      <Sparkles size={17} />
      <div>
        <Markdown
          components={{
            img: () => null,
            a: ({ children }) => <>{children}</>,
            pre: ({ children }) => <>{children}</>,
            code: ({ children, className }) => {
              const value = String(children);
              if (className || value.endsWith("\n"))
                return <Code code={value.trimEnd()} />;
              return <code>{children}</code>;
            },
          }}
        >
          {content}
        </Markdown>
      </div>
    </div>
  );
});

function Allowance({ usage }: { usage: Usage }) {
  const [show, setShow] = useState(false);
  const rows = [
    ["Lab session", usage.session, usage.sessionLimit],
    ["Week", usage.weekly, usage.weeklyLimit],
  ] as const;
  const first =
    usage.sessionLimit - usage.session <= usage.weeklyLimit - usage.weekly
      ? rows[0]
      : rows[1];
  return (
    <div
      className="allowance"
      onKeyDown={(e) => {
        if (show && e.key === "Escape") {
          e.stopPropagation();
          setShow(false);
        }
      }}
    >
      <button
        className="balance"
        onClick={() => setShow(!show)}
        aria-expanded={show}
      >
        <span>{first[0]} tokens</span>
        <span className="grow" />
        <strong>
          {Math.max(0, first[2] - first[1]).toLocaleString()}
        </strong>{" "}
        left
        <ChevronDown size={14} />
      </button>
      <div className="meter">
        <div
          style={{
            width: Math.max(0, 100 - (100 * first[1]) / first[2]) + "%",
          }}
        />
      </div>
      {show && (
        <>
          <div className="scrim" onClick={() => setShow(false)} />
          <div className="popover breakdown">
            {rows.map(([name, used, limit]) => (
              <div key={name}>
                <b>{name}</b>
                <span>
                  {used.toLocaleString()} / {limit.toLocaleString()} used
                </span>
              </div>
            ))}
            <p>
              The weekly allowance resets Monday at 00:00 UTC. The lab allowance
              covers every visit to this assignment.
            </p>
          </div>
        </>
      )}
    </div>
  );
}

type Props = ModeProps & {
  decide: Decide;
  usage: Usage;
  consoles: Consoles;
  messages: Message[];
  stopping: boolean;
  stop: () => void;
  send: Send;
  ask: (text: string, context: string, suggestion: boolean) => void;
  connected: boolean;
};

export function Assistant({
  profile,
  usage,
  device,
  consoles,
  messages,
  busy,
  send,
  ask,
  connected,
  stop,
  stopping,
  mode,
  switching,
  changeMode,
  decide,
}: Props) {
  const [draft, setDraft] = useState("");
  const [attached, setAttached] = useState("");
  const [preview, setPreview] = useState(false);
  const input = useRef<HTMLTextAreaElement>(null);
  const chat = useRef<HTMLDivElement>(null);
  const follow = useRef(true);
  const exhausted =
    usage.session >= usage.sessionLimit || usage.weekly >= usage.weeklyLimit;
  const blocked = exhausted || switching;
  const suggestions = [
    {
      icon: Network,
      label: "Explain this topology",
      question:
        "Explain the topology of my AS and where " + device + " fits in.",
    },
    {
      icon: Route,
      label: "Inspect the routing table",
      question:
        mode === "Tutor"
          ? "How do I inspect the routing table on " + device + "?"
          : "Inspect the routing table on " + device + ".",
    },
    {
      icon: Radio,
      label: "Check OSPF neighbors",
      question:
        mode === "Tutor"
          ? "How can I check OSPF neighbors on " + device + "?"
          : "Check OSPF neighbors on " + device + ".",
    },
  ];
  useEffect(() => {
    setAttached("");
    setPreview(false);
  }, [device]);
  useLayoutEffect(() => {
    const box = chat.current!;
    const last = messages.at(-1);
    if (last?.role === "action" && last.action.status === "pending")
      follow.current = true;
    if (follow.current && box.clientHeight) box.scrollTop = box.scrollHeight;
  }, [messages, busy]);
  useEffect(() => {
    const box = chat.current!;
    const observer = new ResizeObserver(() => {
      if (follow.current && box.clientHeight) box.scrollTop = box.scrollHeight;
    });
    observer.observe(box);
    return () => observer.disconnect();
  }, []);
  useEffect(() => {
    const box = input.current!;
    box.style.height = "auto";
    box.style.height = Math.min(155, box.scrollHeight) + "px";
  }, [draft]);

  function submit(question: string, suggestion = false) {
    if (!question.trim() || busy || blocked) return;
    follow.current = true;
    ask(question.trim(), attached, suggestion);
    if (!suggestion) setDraft("");
    setAttached("");
    setPreview(false);
    input.current?.focus();
  }
  return (
    <aside className="assistant card">
      <div className="assistant-head">
        <div className="row">
          <span className="codex-icon">
            <SquareTerminal size={21} />
          </span>
          <h2>Codex</h2>
        </div>
        <span className="model" title="Model set by the course">
          <LockKeyhole size={13} />
          {displayModel(profile.model)}
        </span>
      </div>
      <ModePicker {...{ profile, device, mode, switching, changeMode, busy }} />
      <div
        ref={chat}
        className="chat"
        role="log"
        aria-label="Codex conversation"
        aria-busy={
          busy &&
          !messages.some(
            (m) => m.role === "action" && m.action.status === "pending",
          )
        }
        onScroll={(e) => {
          const box = e.currentTarget;
          follow.current =
            box.scrollHeight - box.scrollTop - box.clientHeight < 36;
        }}
      >
        {!messages.length && (
          <div className="intro">
            <div className="spark">
              <Sparkles size={30} strokeWidth={1.8} />
            </div>
            <h1>How can I help?</h1>
            <p>
              Ask about your network or share terminal output to troubleshoot a
              problem.
            </p>
            <div className="suggestions">
              {suggestions.map(({ icon: Icon, label, question }) => (
                <button
                  key={label}
                  disabled={blocked}
                  onClick={() => submit(question, true)}
                >
                  <Icon size={17} />
                  <span>{label}</span>
                  <ArrowUpRight size={15} />
                </button>
              ))}
            </div>
          </div>
        )}
        {messages.map((msg, i) =>
          msg.role === "action" ? (
            <Command
              key={msg.action.id}
              action={msg.action}
              canDecide={
                busy &&
                !stopping &&
                mode === msg.action.mode &&
                mode !== "Tutor" &&
                msg.action.approval
              }
              decide={decide}
            />
          ) : msg.role === "agent" ? (
            <Answer key={i} content={msg.text} />
          ) : (
            <div key={i} className={msg.role}>
              {msg.context && (
                <details>
                  <summary>{msg.device} output</summary>
                  <pre>{msg.context}</pre>
                </details>
              )}
              {msg.text}
            </div>
          ),
        )}
        {stopping ? (
          <div className="thinking">Stopping…</div>
        ) : (
          busy &&
          messages.at(-1)?.role === "student" && (
            <div className="thinking">
              <Sparkles size={16} />
              Thinking…
            </div>
          )
        )}
      </div>
      <div className="chat-bottom">
        {exhausted && (
          <p className="error">
            Token allowance exhausted. The terminal is still available.
          </p>
        )}
        <div className="composer">
          {attached && (
            <div className="context">
              <button
                aria-expanded={preview}
                onClick={() => setPreview(!preview)}
              >
                <SquareTerminal size={14} />
                {device} output <ChevronDown size={12} />
              </button>
              <button title="Remove output" onClick={() => setAttached("")}>
                <X size={14} />
              </button>
              {preview && <pre>{attached}</pre>}
            </div>
          )}
          <textarea
            ref={input}
            value={draft}
            maxLength={16000}
            disabled={exhausted}
            rows={2}
            placeholder="Ask Codex…"
            aria-label="Ask Codex"
            onChange={(e) => {
              const box = e.currentTarget;
              setDraft(box.value);
              if (profile.captureEdits)
                send("edit", {
                  action: (e.nativeEvent as InputEvent).inputType || "edit",
                  ...draftChange(draft, box.value),
                  cursor: Array.from(box.value.slice(0, box.selectionStart))
                    .length,
                });
            }}
            onKeyDown={(e) => {
              if (
                e.key === "Enter" &&
                !e.shiftKey &&
                !e.nativeEvent.isComposing
              ) {
                e.preventDefault();
                submit(draft);
              } else if (
                profile.captureEdits &&
                [
                  "ArrowLeft",
                  "ArrowRight",
                  "ArrowUp",
                  "ArrowDown",
                  "Home",
                  "End",
                  "Escape",
                  "Tab",
                ].includes(e.key)
              ) {
                send("edit", {
                  action: "navigate",
                  key: e.key,
                  cursor: Array.from(
                    draft.slice(0, e.currentTarget.selectionStart),
                  ).length,
                });
              }
            }}
          />
          <div className="composer-foot">
            <button
              className="attach"
              disabled={!connected || !!attached}
              title="Include selected text or the last 40 lines with your next question (up to 8,000 characters)"
              onClick={() => {
                setAttached(deviceText(consoles.current.get(device)));
                setPreview(true);
                input.current?.focus();
              }}
            >
              <SquareTerminal size={15} />
              Attach output
            </button>
            {busy ? (
              <button
                className="send"
                title="Stop response"
                disabled={stopping}
                onClick={stop}
              >
                <Square size={14} fill="currentColor" />
              </button>
            ) : (
              <button
                className="send"
                title="Send message"
                disabled={!draft.trim() || blocked}
                onClick={() => submit(draft)}
              >
                <ArrowUp size={20} />
              </button>
            )}
          </div>
        </div>
        <Allowance usage={usage} />
      </div>
    </aside>
  );
}

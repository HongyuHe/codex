# Twinet course workspace

The course server connects the browser to two services. It opens device terminals through Twinet’s existing SSH gateway and starts a Codex app-server process for each student conversation. The web server records both streams in one session. A private HTTP endpoint on the same machine checks model requests and charges tokens to the signed-in student.

## Run a local demo

Use Python 3.11 or later, uv, Node.js 22.12 or later, npm, and a Codex CLI with `app-server` and `debug trace-reduce`. From the root of this checkout, run

```sh
cd course
uv sync --locked
npm --prefix web ci
npm --prefix web run build
uv run --locked python -m lab --demo
```

Open [the local workspace](http://127.0.0.1:8088). The demo uses the real CLI, eight simulated routers, scripted model replies, estimated usage and one local student. All demo visitors share the same account. Use a private machine for the demo. The default storage directory is `course/demo-data`.

1. Select NYC in the topology. Type `hostname` or `ip route` in the new terminal. Use `help` to list the demo commands.
2. Start in **Tutor** and ask how to check OSPF neighbors. Use **Copy** to copy a suggestion. **Attach output** previews selected text or the last 40 terminal lines, up to 8,000 characters.
3. Select **Assistant** and ask `Check OSPF neighbors`. Inspect the device and command, then approve or reject. The result appears in the conversation.
4. Switch to **Autopilot** and ask `Compare MSP and NYC routes`. Select **Permissions** to see the exact commands on each router. Try `Set OSPF cost on MSP port_NYC to 20` for an approval followed by automatic verification. Demo changes last only for the current visit.
5. Open **Activity**, choose a recording, and select a device or Codex command to replay. **Show inputs** displays recorded input and prompt edits. **Export** downloads a ZIP snapshot. Use **Refresh** to read new events from an active session.
6. Open the account menu and choose **New session** to start a fresh terminal and Codex conversation. The instructor’s lab and weekly allowances apply across visits.

Use `--codex /absolute/path/to/codex` to select a particular build. To use a CLI built from this checkout, run `cargo build --manifest-path ../codex-rs/Cargo.toml -p codex-cli --bin codex` from `course/` and point `--codex` at the resulting executable. The course server reads model metadata from [the checkout’s catalog](../codex-rs/models-manager/models.json).

## Connect a real class

Run one server process per course data directory on a Linux or macOS host. The server listens on loopback. Put an HTTPS reverse proxy in front of the web port and forward WebSocket upgrades for `/api/live`. Set `origin` to the exact browser origin, including any nonstandard port. The private model endpoint binds a separate, randomly assigned loopback port.

Start with [course.example.toml](course.example.toml). Copy it to `course.toml`, which Git ignores. Paths inside that file resolve relative to its directory.

1. Choose a stable student ID in each `[accounts.ID]` table. Give every student and staff member a separate access code. Run `uv run --locked python -m lab --issue-code` once per person, distribute the private code to that person and save only its `code_hash` in the roster. Staff accounts can inspect and export all course recordings. Students can only read their own. Signing in requires accepting the recording notice. Sessions expire after eight hours. Restart the service to reload the roster and invalidate active logins.
2. Set the Twinet SSH address, port, and `known_hosts` file. For port 2022 the corresponding host entry uses `[gateway.lab.example.edu]:2022` and the verified public host key. Twinet’s default host key lives under the lab’s `.twinet/gateway_host_key`. Keep private keys on their respective servers.
3. Give each student the correct `group`, `asn`, and path to an SSH private key readable by the course service. Authorize its public key in Twinet. For example, on the Twinet host, run `twinet -m /path/to/lab gateway roster add-key group3 /path/to/group3.pub` and restart the gateway after roster changes. Several students can share a Twinet group and still have individual course identities and balances. Keep Twinet's own recording disabled.
4. Edit [topology.toml](topology.toml) to match the short names in the authenticated Twinet device menu. Each device has a name, kind, x coordinate and y coordinate. The map uses an 800 by 300 canvas. Link pairs reference device names. The example uses the eight routers and twelve internal links in Twinet’s COS 461 student AS template. All configured groups use the same device layout. The server checks the AS, group and device names against the SSH menu before opening any device.
5. Provide `OPENAI_API_KEY` to the course service through its environment. Use an API project with access to the configured model and the Responses input-count endpoint. The browser receives the model name. Each Codex process receives a temporary credential valid only at the private course endpoint.
6. Run the service from `course/` using a private, persistent data directory on local storage.

```sh
uv run --locked --no-dev python -m lab --config course.toml --data /var/lib/twinet-course --port 8088
```

The service creates one WebSocket recording per visit. A student can open several device channels at once. Codex sees the configured links for that student, selected device name, questions, attached terminal output, and the results of authorized Codex commands. Switching modes preserves the conversation, including earlier results. Students can only change modes between turns.

## Assign permissions

Assign each student one named policy with `policy = "routing"` or `policy = "tutorial"` as in the [example roster](course.example.toml). You can give every student a different policy. An existing configuration with no policies gives students Tutor and terminals on the full topology. Once you define any policies, every student must have a valid assignment. Restart the service after editing the roster.

| Mode | What the course server permits |
| --- | --- |
| Tutor | Codex can explain and suggest. It cannot send input, execute a command, or open a terminal. |
| Assistant | Each granted command requires its own approval, including reads. Students see the exact router and command. |
| Autopilot | Only grants with `automatic = true` run automatically. Every other grant still requires approval. |

`terminals` lists the devices a student can open manually. The server filters the map, checks terminal requests and limits Codex to a subset of those devices. `modes` determines which choices that student has. Use `modes = ["Tutor"]` with no rules to lock the class to guidance only. `default_mode` selects the initial mode and must be in the list.

Each rule grants every combination of its `devices`, `operations` and `modes`. Use separate rules when devices have different permissions. An omitted combination is denied. The server rejects overlaps, unknown operations, invalid parameters, unassigned devices and Tutor rules at startup. `automatic` defaults to false and only affects Autopilot. Enabling automatic changes gives the model discretion to make those exact changes without a student confirmation. Keep approval on for changes if the model could receive misleading input from a student or a router.

| Operation in a rule | Command on the selected router |
| --- | --- |
| `hostname` | `hostname` |
| `addresses` | `ip -br address` |
| `address:port_NYC` | `ip -br address show dev port_NYC` |
| `routes` | `ip route` |
| `frr_routes` | `vtysh -c 'show ip route'` |
| `ospf_neighbors` | `vtysh -c 'show ip ospf neighbor'` |
| `ospf_interface:port_NYC` | `vtysh -c 'show ip ospf interface port_NYC'` |
| `ospf_cost:port_NYC:20` | `vtysh -c 'configure terminal' -c 'interface port_NYC' -c 'ip ospf cost 20'` |

Use the interface name from your lab image. The last operation changes the running OSPF configuration. Each interface and cost from 1 to 65535 requires an exact grant. The example permits a cost of 20 only on MSP's `port_NYC`. It still requires approval in Autopilot. The example permits no Codex operations on BOS, PHY, SFO or HOU. A router-wide read can report data about adjacent routers. A local cost change can affect routing elsewhere. For interface-specific access, grant only the narrow reads you intend.

### How commands run

The model receives a single [function](https://developers.openai.com/api/docs/guides/function-calling/) with a list of allowed device and operation pairs. The [policy compiler](lab/policy.py) builds the command. The [server](lab/actions.py) checks each request against the current mode, the metered model response, the Codex thread and turn, and the live student session. Students can approve a pending request once on the originating connection. A rejected or expired request stops further commands for that prompt.

The [executor](lab/execute.py) opens a separate authenticated SSH connection to the same Twinet device so that a student's shell state cannot alter the proposed command. Codex has no general shell or access to the course host. Each command has its own replay. Codex and the browser receive up to 16 KiB of output with terminal controls removed. Stop and disconnect cancel pending approvals and close ongoing channels. Once a router has received a command, closing the channel cannot undo its effects.

`max_actions` limits Codex to 1–12 actions per prompt, with at most one additional model request for the final answer. `timeout_seconds` allows 1–60 seconds per command, including SSH setup. `approval_seconds` allows 1–180 seconds for the student to decide. Every model request, including one that reads a command result, uses the same student token allowances.

**Deployment boundary.** These rules govern the course service's device selection and Codex commands. Students retain an interactive shell on their assigned routers. Enforce network isolation and manual user privileges within Twinet and its container images. A student with root access on a device can change its programs and output. Keep the course service and its keys outside those devices.

## Model and token policy

`model` pins the model for the entire course. The example pins `gpt-6.1-sol`. The server constructs a catalog with that single entry, verifies the selected provider and model when the thread starts, and checks every outgoing generation request before contacting OpenAI.

`session_tokens` and `weekly_tokens` are defaults. Set either inside a student’s account table to override it. A teaching session is identified by `lab`. Change this ID for a new assignment with a fresh session allowance. The weekly total spans all lab IDs in the same database and resets on Monday at 00:00 UTC. Keep student IDs stable across assignments.

The gateway counts the full input, including previous conversation messages, available tools and tool results. It reserves the input and up to `max_output_tokens` in one SQLite transaction, using the smaller remaining allowance to cap output. A request needs room for at least 16 output tokens. The terminal stays available when a student exhausts the model allowance. See the [Responses input token count](https://developers.openai.com/api/reference/resources/responses/subresources/input_tokens/methods/count/) and [response generation](https://developers.openai.com/api/reference/resources/responses/methods/create/) references.

A valid provider report replaces the reservation with `usage.total_tokens`, including cached input. A rejected HTTP 4xx request releases its reservation. A failed input count blocks generation. When usage is uncertain, the server retains the reservation and marks the charge `unknown` in the `charges` table. Staff can match the charge ID in the journal against that table and the upstream response ID. The server records the provider's reported total even if it exceeds its estimate.

## Recording coverage

The web service stores ordered events, elapsed nanoseconds, student identity, lab, device, segment and usage in `course.sqlite`. Every visit has an independent recording ID. The server marks sessions left open by a crash as incomplete on restart. It stops a session when its event journal reaches approximately 256 MiB. Native Codex trace bundles and rollouts use separate storage under the recording ID. Keep the data directory private and apply the course’s retention policy to both SQLite and the per-recording directories.

- `capture_input` records bytes sent to device terminals, including text entered at hidden prompts. Output and echoed text are recorded independently. Keep personal credentials out of these terminals.
- `capture_edits` records changes inside the Codex prompt editor, including paste, deletion, and navigation events. Each edit has a starting offset, number of characters removed and inserted text. Offsets count Unicode code points. An editor submission ends the draft. A suggestion leaves the current draft in place and its prompt records `resets_draft=false`. The login form is outside the recorder.
- Mode changes, allowed commands, decisions, denials, outcomes and Codex output are journaled independently of input recording. The action ID links a proposed command to its approval, SSH execution and replay. Command exports identify the Codex actor and mode. Server-issued actions are distinct from commands reported by an interactive shell.
- `shell_events` starts a temporary Bash configuration inside the selected device. It records the accepted history entry, working directory and exit status when the next prompt appears. Devices need Bash with PS0 support, `mktemp`, `sed`, `tr` and `base64` for these reports. A shell replacement can interrupt these supplementary reports. Terminal playback continues.
- The web server accepts native FRR command reports when the router image implements the protocol in [Twinet PR #2](https://github.com/HongyuHe/Twinet/pull/2). A stock router supplies terminal output. Individual interactive `vtysh` result codes and mode transitions require the instrumented executable. Shell and application reports originate inside student-controlled devices.
- The browser records resizes and sends SSH window changes. The Twinet `main` gateway at `c9b4ae9` passes the initial dimensions to the device. Its synchronous execution path prevents later window changes reaching a running shell.

Each ZIP has `session.json`, the SHA-256-checked `events.jsonl`, `commands.csv` and one Asciicast per device segment. On a closed session the staff ZIP also includes native Codex rollouts and trace bundles when available. The service runs `codex debug trace-reduce` with the recording executable at shutdown. Inspect `recording_status` in each bundle’s `state.json` for coverage. Keep the recording executable for any manual reprocessing. [Native trace format](../codex-rs/rollout-trace/README.md)

## Verify changes

Build the web assets before running the server integration tests. The tests use loopback services, isolated temporary workspaces and local model fixtures. To choose a different Codex binary for tests, set `COURSE_CODEX` to its path.

```sh
uv run --locked python -m unittest -v
uv run --locked ruff check lab test*.py
npm --prefix web run build
```

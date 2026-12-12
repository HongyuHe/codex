"""A small, deterministic router fixture. Never execute demo input on the host."""

import codecs
import itertools
import re
import uuid


class DemoDevice:
    def __init__(self, workspace, device):
        if not hasattr(workspace, "demo_costs"):
            workspace.demo_costs = {}
        self.costs = workspace.demo_costs
        self.router = device
        self.neighbors = []
        for i, (a, b) in enumerate(workspace.settings.topology["links"], 1):
            if self.router in (a, b):
                self.neighbors.append(
                    (b if a == self.router else a, i, 1 if a == self.router else 2)
                )

    def execute(self, cmd):
        if cmd == "clear":
            return "\033[2J\033[H", 0
        if cmd == "hostname":
            return self.router + "\n", 0
        port = re.fullmatch(r"ip -br address show dev (port_\w+)", cmd)
        if port or cmd in {"ip -br address", "ip -br addr", "ip addr", "ip a"}:
            body = "lo             UNKNOWN        127.0.0.1/8 ::1/128\n"
            if port:
                body = ""
            for peer, net, side in self.neighbors:
                if port and port[1] != f"port_{peer}":
                    continue
                body += f"port_{peer:<10}\033[32mUP\033[0m             3.0.{net}.{side}/24\n"
            return (body, 0) if body else ("No such device.\n", 1)
        change = re.fullmatch(
            r"vtysh -c 'configure terminal' -c 'interface (port_\w+)' -c 'ip ospf cost ([0-9]{1,5})'",
            cmd,
        )
        show = re.fullmatch(r"vtysh -c 'show ip ospf interface (port_\w+)'", cmd)
        if change or show:
            interface = (change or show)[1]
            if not any(interface == f"port_{peer}" for peer, _, _ in self.neighbors):
                return "No such interface.\n", 1
            key = self.router, interface
            if change:
                if not 1 <= int(change[2]) <= 65535:
                    return "Invalid OSPF cost.\n", 1
                self.costs[key] = int(change[2])
                return "", 0
            return f"{interface} is up\n  OSPF Cost: {self.costs.get(key, 10)}\n", 0
        if cmd in {"ip route", "show ip route"} or "vtysh" in cmd and "show ip route" in cmd:
            return "".join(
                f"C>* 3.0.{n}.0/24 is directly connected, port_{p}\n" for p, n, _ in self.neighbors
            ), 0
        if "show ip ospf neighbor" in cmd:
            return "Neighbor       State         Interface\n" + "".join(
                f"3.0.{n}.{3 - s:<9}Full          port_{p}\n" for p, n, s in self.neighbors
            ), 0
        if cmd.startswith("ping "):
            peer = cmd.split()[-1]
            if any(peer == f"3.0.{net}.{3 - side}" for _, net, side in self.neighbors):
                return f"PING {peer}\n3 packets transmitted, 3 received, 0% packet loss\n", 0
            return "Demo supports directly connected peers only.\n", 1
        return (
            "Demo commands: hostname, ip -br address, ip route, show ip ospf neighbor, ping, clear, exit\n",
            0 if cmd == "help" else 127,
        )


class DemoShell(DemoDevice):
    def __init__(self, terminal):
        super().__init__(terminal.workspace, terminal.device)
        self.terminal = terminal
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.line = ""
        self.after_cr = False
        self.history = []

    @property
    def prompt(self):
        return f"\033[1;32mroot@{self.router}\033[0m:\033[1;34m~\033[0m# "

    async def write(self, text):
        await self.terminal.output(text.replace("\n", "\r\n").encode())

    async def start(self):
        await self.write(f"Twinet demo  /  AS 3  /  {self.router}\n")
        await self.write(self.prompt)
        await self.input(b"ip -br address\r", initial=True)

    async def input(self, data, initial=False):
        text = self.decoder.decode(data)
        if text == "\033[A" and self.history:
            await self.write("\r\033[2K" + self.prompt + self.history[-1])
            self.line = self.history[-1]
            return
        for printable, group in itertools.groupby(text, str.isprintable):
            if printable:
                self.after_cr = False
                added = "".join(group)[: 4096 - len(self.line)]
                if added:
                    self.line += added
                    await self.write(added)
                continue
            for key in group:
                if await self.control(key, initial):
                    return

    async def control(self, key, initial):
        skip = key == "\n" and self.after_cr
        self.after_cr = key == "\r"
        if skip:
            return
        if key in {"\x7f", "\b"}:
            if self.line:
                self.line = self.line[:-1]
                await self.write("\b \b")
        elif key in {"\r", "\n"}:
            await self.write("\n")
            command = self.line.strip()
            self.line = ""
            if command:
                self.history.append(command)
                cid = uuid.uuid4().hex
                self.terminal.record(
                    "command_start", command=command, command_id=cid, source="demo", initial=initial
                )
                if command == "exit":
                    self.terminal.record("command_end", command_id=cid, exit_code=0)
                    await self.terminal.close()
                    return True
                out, code = self.execute(command)
                await self.write(out)
                self.terminal.record("command_end", command_id=cid, exit_code=code)
            await self.write(self.prompt)
        elif key == "\x03":
            self.line = ""
            await self.write("^C\n" + self.prompt)

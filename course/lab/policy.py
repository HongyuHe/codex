"""Compile the instructor's permissions into exact, immutable device operations."""

import re
from dataclasses import asdict, dataclass

MODES = ("Tutor", "Assistant", "Autopilot")
READS = {
    "hostname": "hostname",
    "addresses": "ip -br address",
    "routes": "ip route",
    "frr_routes": "vtysh -c 'show ip route'",
    "ospf_neighbors": "vtysh -c 'show ip ospf neighbor'",
}


def command(operation):
    if operation in READS:
        return READS[operation], False
    parts = operation.split(":")
    if len(parts) >= 2 and re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,14}", parts[1]):
        interface = parts[1]
        if len(parts) == 2:
            if parts[0] == "address":
                return f"ip -br address show dev {interface}", False
            if parts[0] == "ospf_interface":
                return f"vtysh -c 'show ip ospf interface {interface}'", False
        if (
            len(parts) == 3
            and parts[0] == "ospf_cost"
            and re.fullmatch(r"[1-9][0-9]{0,4}", parts[2])
            and int(parts[2]) <= 65535
        ):
            return (
                (
                    f"vtysh -c 'configure terminal' -c 'interface {interface}' "
                    f"-c 'ip ospf cost {parts[2]}'"
                ),
                True,
            )
    raise ValueError(f"Unknown or invalid Twinet operation {operation!r}.")


@dataclass(frozen=True)
class Grant:
    device: str
    operation: str
    mode: str
    command: str
    approval: bool
    changes: bool

    @property
    def key(self):
        return f"{self.device}/{self.operation}"


def selection(raw, name, allowed=None):
    if not isinstance(raw, list) or not raw or not all(isinstance(s, str) for s in raw):
        raise ValueError(f"{name} must be a nonempty list of names.")
    if len(set(raw)) != len(raw) or (allowed is not None and not set(raw).issubset(allowed)):
        raise ValueError(f"Unknown or duplicate entry in {name}.")
    return tuple(raw)


def bound(raw, name, default, maximum):
    value = raw.get(name, default)
    if type(value) is not int or not 1 <= value <= maximum:
        raise ValueError(f"{name} must be an integer from 1 to {maximum}.")
    return value


@dataclass(frozen=True)
class Policy:
    terminals: frozenset[str]
    modes: tuple[str, ...] = ("Tutor",)
    default: str = "Tutor"
    max_actions: int = 4
    timeout: int = 15
    approval_seconds: int = 60
    grants: tuple[Grant, ...] = ()

    def permitted(self, mode):
        return {g.key: g for g in self.grants if mode == g.mode and mode != "Tutor"}

    def profile(self):
        return {
            "modes": self.modes,
            "defaultMode": self.default,
            "maxActions": self.max_actions,
            "timeoutSeconds": self.timeout,
            "approvalSeconds": self.approval_seconds,
            "grants": [asdict(g) for g in self.grants],
        }

    def topology(self, topology):
        return {
            "devices": [d for d in topology["devices"] if d[0] in self.terminals],
            "links": [pair for pair in topology["links"] if set(pair) <= self.terminals],
        }

    @classmethod
    def parse(cls, raw, devices):
        keys = {
            "terminals",
            "modes",
            "default_mode",
            "max_actions",
            "timeout_seconds",
            "approval_seconds",
            "rules",
        }
        if not isinstance(raw, dict) or raw.keys() - keys:
            raise ValueError("Invalid policy or unknown policy field.")
        terminals = frozenset(selection(raw.get("terminals"), "terminals", devices))
        modes = selection(raw.get("modes", ["Tutor"]), "modes", MODES)
        default = raw.get("default_mode", "Tutor")
        if default not in modes:
            raise ValueError("default_mode must be enabled in modes.")
        grants = {}
        rules = raw.get("rules", [])
        if not isinstance(rules, list) or len(rules) > 256:
            raise ValueError("Use an array of permission rules.")
        for rule in rules:
            if not isinstance(rule, dict) or rule.keys() - {
                "devices",
                "modes",
                "operations",
                "automatic",
            }:
                raise ValueError("Invalid rule or unknown permission field.")
            selected = selection(rule.get("devices"), "devices", terminals)
            enabled = selection(rule.get("modes"), "rule modes", set(modes) - {"Tutor"})
            operations = selection(rule.get("operations"), "operations")
            auto = rule.get("automatic", False)
            if type(auto) is not bool or (auto and "Autopilot" not in enabled):
                raise ValueError("Only Autopilot can receive automatic execution permission.")
            for op in operations:
                cmd, changes = command(op)
                for mode in enabled:
                    for device in selected:
                        key = mode, device, op
                        if key in grants:
                            raise ValueError(f"Overlapping permission rules for {key}.")
                        grants[key] = Grant(
                            device, op, mode, cmd, mode == "Assistant" or not auto, changes
                        )
        if set(modes) - {"Tutor"} != {g.mode for g in grants.values()}:
            raise ValueError("Every enabled execution mode needs an explicit permission rule.")
        if len(grants) > 256:
            raise ValueError("A policy can have at most 256 individual grants.")
        return cls(
            terminals,
            modes,
            default,
            bound(raw, "max_actions", 4, 12),
            bound(raw, "timeout_seconds", 15, 60),
            bound(raw, "approval_seconds", 60, 180),
            tuple(grants.values()),
        )

import hashlib
import json
import os
import re
import shutil
import tomllib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .policy import Policy

ROOT = Path(__file__).resolve().parents[1]
MODELS = ROOT.parent / "codex-rs/models-manager/models.json"


@dataclass(frozen=True)
class Account:
    user: str
    name: str
    session_tokens: int
    weekly_tokens: int
    group: str = ""
    asn: int = 0
    key: str = ""
    staff: bool = False
    policy: Policy | None = None


def digest(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def read_toml(path):
    with open(path, "rb") as source:
        return tomllib.load(source)


def limit(value):
    if type(value) is not int or value <= 0 or value > 10**12:
        raise ValueError("Token limits must be positive integers up to 10^12.")
    return value


class Settings:
    def __init__(self, path, port, codex, data, demo):
        self.demo = demo
        self.data = Path(data or ROOT / ("demo-data" if demo else "data")).resolve()
        binary = shutil.which(codex)
        if not binary:
            raise ValueError("Pass --codex with the path of the Codex CLI executable.")
        self.codex = str(Path(binary).absolute())
        if demo:
            config = {
                "origin": f"http://127.0.0.1:{port}",
                "lab": "demo",
                "model": "gpt-6.1-sol",
                "session_tokens": 50000,
                "weekly_tokens": 200000,
                "accounts": {
                    "maya": {"name": "Maya Singh", "group": "group3", "asn": 3, "policy": "routing"}
                },
                "policies": read_toml(ROOT / "course.example.toml")["policies"],
                "capture_input": True,
                "capture_edits": True,
            }
            directory = ROOT
        else:
            path = Path(path).resolve()
            directory = path.parent
            config = read_toml(path)
        self.origin = config["origin"].rstrip("/")
        origin = urlsplit(self.origin)
        if (
            not origin.hostname
            or origin.scheme not in {"https", "http"}
            or origin.path
            or origin.username
            or origin.query
            or origin.fragment
        ):
            raise ValueError("Set origin to the public web origin.")
        if (
            not demo
            and origin.scheme != "https"
            and origin.hostname not in {"127.0.0.1", "localhost"}
        ):
            raise ValueError("Use HTTPS for the course's public origin.")
        self.model = config["model"]
        entries = [m for m in json.loads(MODELS.read_text())["models"] if m["slug"] == self.model]
        if len(entries) != 1 or not entries[0]["supported_in_api"]:
            raise ValueError("Select an API model from codex-rs/models-manager/models.json.")
        self.catalog = json.dumps({"models": entries})
        self.api_key = "" if demo else os.environ.get("OPENAI_API_KEY", "").strip()
        if not demo and not self.api_key:
            raise ValueError("The course server needs OPENAI_API_KEY.")
        self.lab = config["lab"]
        if not isinstance(self.lab, str) or not self.lab.strip():
            raise ValueError("Use a nonempty lab ID for session accounting.")
        self.output_cap = limit(config.get("max_output_tokens", 4096))
        if self.output_cap < 16:
            raise ValueError("max_output_tokens must be at least 16.")
        self.capture_input = config.get("capture_input") is True
        self.capture_edits = config.get("capture_edits") is True
        self.shell_events = config.get("shell_events") is True
        topology = read_toml(directory / config.get("topology", "topology.toml"))
        self.topology = {key: topology[key] for key in ("devices", "links")}
        self.devices = {name for name, kind, x, y in self.topology["devices"]}
        if (
            not self.devices
            or len({name.casefold() for name in self.devices}) != len(self.topology["devices"])
            or any(
                not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_-]{0,62}", name) for name in self.devices
            )
        ):
            raise ValueError("Device names must be unique Twinet short names.")
        if any(a not in self.devices or b not in self.devices for a, b in self.topology["links"]):
            raise ValueError("All topology links must reference known devices.")
        self.ssh = {}
        if not demo:
            gateway = config["twinet"]
            self.ssh = {
                "host": gateway["host"],
                "port": gateway.get("port", 2022),
                "known_hosts": str(directory / gateway["known_hosts"]),
            }
        policies = {
            name: Policy.parse(raw, self.devices)
            for name, raw in config.get("policies", {}).items()
        }
        self.accounts = {}
        for user, info in config["accounts"].items():
            staff = info.get("staff") is True
            policy = Policy(frozenset(self.devices))
            if not staff and (policies or "policy" in info):
                if info.get("policy") not in policies:
                    raise ValueError(f"Assign a valid policy to {user}.")
                policy = policies[info["policy"]]
            code_hash = "demo"
            if not demo:
                code_hash = info["code_hash"]
                if (
                    not re.fullmatch(r"[a-f0-9]{64}", code_hash)
                    or code_hash in self.accounts
                    or code_hash == digest("")
                ):
                    raise ValueError("Every account needs a unique SHA-256 course code hash.")
            self.accounts[code_hash] = Account(
                user,
                info["name"],
                limit(info.get("session_tokens", config["session_tokens"])),
                limit(info.get("weekly_tokens", config["weekly_tokens"])),
                group="" if staff else info["group"],
                asn=0 if staff else int(info["asn"]),
                key="" if staff or demo else str(directory / info["key"]),
                staff=staff,
                policy=policy,
            )

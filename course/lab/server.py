"""Course authentication, workspace connections and staff recording access."""

import asyncio
import base64
import contextlib
import json
import logging
import secrets
import tempfile
import time
from datetime import UTC, datetime, timedelta

import asyncssh
from aiohttp import WSMsgType, web

from . import terminal
from .actions import Actions
from .agent import Agent
from .config import ROOT, digest
from .export import archive
from .gateway import Gateway
from .store import Journal, Store

LOG = logging.getLogger(__name__)
COOKIE = "course_session"
LIFETIME = 8 * 3600


def text(message, name, maximum):
    value = message.get(name, "")
    if not isinstance(value, str) or len(value) > maximum:
        raise ValueError("Invalid field.")
    return value


def dimensions(message):
    cols, rows = message["cols"], message["rows"]
    if (
        type(cols) is not int
        or type(rows) is not int
        or not (2 <= cols <= 500 and 1 <= rows <= 250)
    ):
        raise ValueError("Invalid dimensions.")
    return cols, rows


class Workspace:
    def __init__(self, server, ws, account):
        self.server, self.ws, self.account = server, ws, account
        self.settings = server.settings
        self.journal = Journal(server.store, self.settings, account)
        self.actions = Actions(self)
        self.agent = Agent(server.gateway, account, self.journal, self.send, self.actions)
        self.active = {}
        self.ssh = None
        self.task = None
        self.usage_changed = asyncio.Event()
        self.revoked = False
        self.terminal_queue = asyncio.Queue(maxsize=256)
        self.queued_bytes = 0

    def live(self):
        if self.revoked or self.ws.closed or time.monotonic() >= self.expiry:
            return False
        if self.settings.demo:
            return True
        token = self.server.connections[self.ws][0]
        login = self.server.logins.get(token)
        return bool(login and login[0] is self.account and time.monotonic() < login[1])

    async def send(self, kind, **data):
        if not self.ws.closed:
            await self.ws.send_json({"type": kind, **data})

    async def connect(self):
        if self.ssh is None or self.ssh.is_closed():
            self.ssh = await terminal.connect(self.settings, self.account)
        return self.ssh

    async def closed(self, term):
        if self.active.get(term.device) is term:
            del self.active[term.device]
            term.record("device_end", exit_code=term.process.exit_status if term.process else None)
            await self.send("closed", device=term.device)

    async def handle(self, msg, size):
        action = msg["type"]
        device = text(msg, "device", 64)
        if action == "mode":
            error = self.actions.change(text(msg, "mode", 32))
            await self.send("mode", mode=self.actions.mode, error=error)
        elif action == "decision":
            self.actions.decision(text(msg, "id", 64), msg.get("approve"))
        elif action in {"open", "ask"} and device not in self.account.policy.terminals:
            self.journal.add("device_denied", device)
            if action == "ask":
                await self.send(
                    "done",
                    error="Device outside the course policy.",
                    usage=self.server.store.balance(self.account, self.settings.lab),
                )
        elif action in {"open", "select", "input", "resize", "close"}:
            if self.terminal_queue.full() or self.queued_bytes + size > 1024**2:
                raise ValueError("Too many queued terminal messages.")
            self.queued_bytes += size
            self.terminal_queue.put_nowait((msg, size))
        elif action == "edit" and self.settings.capture_edits:
            self.journal.add(
                "edit",
                action=text(msg, "action", 64),
                value=text(msg, "value", 16384),
                start=int(msg.get("start", 0)),
                removed=int(msg.get("removed", 0)),
                key=text(msg, "key", 32),
                cursor=int(msg.get("cursor", 0)),
            )
        elif action == "ask":
            if self.task and not self.task.done():
                return
            prompt = text(msg, "text", 16000).strip()
            context = text(msg, "context", 8000)
            if not prompt:
                raise ValueError("Missing prompt.")
            self.task = asyncio.create_task(
                self.agent.ask(device, prompt, context, msg.get("suggestion") is True)
            )
            self.task.add_done_callback(self.on_error)
        elif action == "stop" and self.task and not self.task.done():
            await self.agent.interrupt()

    async def pump_terminal(self):
        # Keep the control reader available for Stop and disconnect during slow SSH I/O.
        while True:
            msg, size = await self.terminal_queue.get()
            self.queued_bytes -= size
            if not self.live():
                return
            await self.handle_terminal(msg)

    async def handle_terminal(self, msg):
        action = msg["type"]
        device = msg.get("device", "")
        term = self.active.get(device)
        if action == "open":
            if term is None:
                term = terminal.Terminal(self, device, *dimensions(msg))
                self.active[device] = term
                try:
                    await term.start()
                except (OSError, ValueError, asyncssh.Error, asyncio.IncompleteReadError) as exc:
                    self.active.pop(device, None)
                    self.journal.add("connection_failed", device, reason=type(exc).__name__)
                    await self.send("connection_failed", device=device)
            else:
                await self.send("opened", device=device)
        elif action == "select" and term:
            term.record("device_selected")
        elif action == "input" and term:
            await term.input(base64.b64decode(text(msg, "bytes", 90000), validate=True))
        elif action == "resize" and term:
            term.resize(*dimensions(msg))
        elif action == "close" and term:
            await term.close()

    def on_error(self, task):
        if not task.cancelled() and task.exception() is not None:
            self.revoked = True
            LOG.error("Workspace task failed", exc_info=task.exception())
            asyncio.create_task(self.ws.close(code=1011))

    async def sync_usage(self):
        while not self.ws.closed:
            now = datetime.now(UTC)
            monday = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(
                days=7 - now.weekday()
            )
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self.usage_changed.wait(), (monday - now).total_seconds())
            self.usage_changed.clear()
            await self.send(
                "usage", usage=self.server.store.balance(self.account, self.settings.lab)
            )

    async def run(self, lifetime):
        self.expiry = time.monotonic() + lifetime
        status = "incomplete"
        sync = asyncio.create_task(self.sync_usage())
        worker = asyncio.create_task(self.pump_terminal())
        worker.add_done_callback(self.on_error)
        try:
            await self.send(
                "ready",
                session=self.journal.id,
                mode=self.actions.mode,
                usage=self.server.store.balance(self.account, self.settings.lab),
            )
            async with asyncio.timeout(lifetime):
                async for event in self.ws:
                    if event.type != WSMsgType.TEXT or not self.live():
                        break
                    await self.handle(json.loads(event.data), len(event.data.encode()))
            if self.ws.close_code in (1000, 1001, None):
                status = "complete"
        except (TypeError, KeyError, ValueError, OSError, AttributeError, OverflowError):
            self.revoked = True
            await self.ws.close(code=1008)
        finally:
            self.revoked = True
            sync.cancel()
            worker.cancel()
            cleanup = asyncio.create_task(self.finish(status, sync, worker))
            self.server.cleanups.add(cleanup)
            cleanup.add_done_callback(self.server.cleanups.discard)
            await asyncio.shield(cleanup)

    async def finish(self, status, sync, worker):
        pending = [sync, worker]
        if self.task and not self.task.done():
            self.task.cancel()
            pending.append(self.task)
        await asyncio.gather(*pending, return_exceptions=True)
        if self.ssh:
            self.ssh.close()
        jobs = [term.close() for term in list(self.active.values())]
        jobs.append(self.agent.stop())
        for result in await asyncio.gather(*jobs, return_exceptions=True):
            if isinstance(result, BaseException):
                status = "incomplete"
                LOG.error("Workspace cleanup failed", exc_info=result)
        self.journal.close(status)


class Server:
    def __init__(self, settings):
        self.settings = settings
        self.store = Store(settings.data / "course.sqlite")
        self.gateway = Gateway(settings, self.store, notify=self.notify_usage)
        self.logins = {}
        self.connections = {}
        self.cleanups = set()

    def notify_usage(self, account):
        for _, workspace in self.connections.values():
            if workspace.account.user == account.user:
                workspace.usage_changed.set()

    def current(self, request):
        login = self.logins.get(request.cookies.get(COOKIE))
        if login and time.monotonic() < login[1]:
            return login[0]
        if self.settings.demo:
            return self.settings.accounts["demo"]
        raise web.HTTPUnauthorized()

    async def login(self, request):
        try:
            data = await request.json()
            account = self.settings.accounts.get(digest(text(data, "code", 256)))
        except (AttributeError, ValueError) as exc:
            raise web.HTTPBadRequest() from exc
        if not account or data.get("consent") is not True:
            raise web.HTTPUnauthorized()
        now = time.monotonic()
        self.logins = {k: v for k, v in self.logins.items() if now < v[1]}
        token = secrets.token_urlsafe(32)
        self.logins[token] = (account, now + LIFETIME)
        response = web.json_response({"ok": True})
        response.set_cookie(
            COOKIE,
            token,
            httponly=True,
            samesite="Strict",
            max_age=LIFETIME,
            secure=self.settings.origin.startswith("https://"),
        )
        return response

    async def logout(self, request):
        token = request.cookies.get(COOKIE)
        self.logins.pop(token, None)
        for ws, (owner, _) in list(self.connections.items()):
            if token == owner:
                self.connections[ws][1].revoked = True
                await ws.close()
        response = web.json_response({"ok": True})
        response.del_cookie(COOKIE)
        return response

    async def me(self, request):
        s = self.settings
        info = {
            "demo": s.demo,
            "captureInput": s.capture_input,
            "captureEdits": s.capture_edits,
            "shellEvents": s.shell_events,
        }
        try:
            account = self.current(request)
        except web.HTTPUnauthorized:
            return web.json_response(info)
        return web.json_response(
            dict(
                info,
                name=account.name,
                user=account.user,
                staff=account.staff,
                asn=account.asn,
                lab=s.lab,
                model=s.model,
                policy=account.policy.profile(),
                topology=account.policy.topology(s.topology),
                usage=self.store.balance(account, s.lab),
            )
        )

    async def live(self, request):
        account = self.current(request)
        if account.staff:
            raise web.HTTPForbidden()
        token = request.cookies.get(COOKIE)
        expiry = self.logins[token][1] - time.monotonic() if not self.settings.demo else LIFETIME
        ws = web.WebSocketResponse(heartbeat=30, max_msg_size=128 * 1024, compress=False)
        await ws.prepare(request)
        workspace = Workspace(self, ws, account)
        self.connections[ws] = (token, workspace)
        try:
            await workspace.run(expiry)
        finally:
            del self.connections[ws]
        return ws

    async def recordings(self, request):
        return web.json_response(self.store.sessions(self.current(request)))

    async def recording(self, request):
        account = self.current(request)
        sid = request.match_info["sid"]
        row = self.store.find(account, sid)
        if not row:
            raise web.HTTPNotFound()
        if request.match_info["format"] == "events":
            try:
                after = min(2**63 - 1, max(0, int(request.query.get("after", 0))))
            except ValueError as exc:
                raise web.HTTPBadRequest() from exc
            return web.json_response(list(self.store.events(sid, after, 500)))
        with tempfile.TemporaryFile() as temp:
            await asyncio.to_thread(archive, self.settings, dict(row), account.staff, temp)
            temp.seek(0)
            response = web.StreamResponse(
                headers={
                    "Content-Type": "application/zip",
                    "Content-Disposition": f'attachment; filename="twinet-{sid}.zip"',
                }
            )
            await response.prepare(request)
            while data := temp.read(65536):
                await response.write(data)
            return response

    async def lifecycle(self, app):
        await self.gateway.start()
        yield
        await asyncio.gather(*self.cleanups)
        await self.gateway.close()
        self.store.db.close()

    async def shutdown(self, app):
        await asyncio.gather(*(ws.close(code=1001) for ws in list(self.connections)))

    @web.middleware
    async def check_origin(self, request, handler):
        same_origin_required = request.method != "GET" or request.path == "/api/live"
        origins = {self.settings.origin}
        if self.settings.demo:
            origins.add(self.settings.origin.replace("127.0.0.1", "localhost"))
        if same_origin_required and request.headers.get("Origin") not in origins:
            raise web.HTTPForbidden()
        return await handler(request)

    def app(self):
        dist = ROOT / "web/dist"

        async def index(request):
            return web.FileResponse(dist / "index.html")

        async def headers(request, response):
            response.headers.update(
                {
                    "Cache-Control": "no-store",
                    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; "
                    "style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; "
                    "base-uri 'none'; form-action 'self'",
                    "X-Content-Type-Options": "nosniff",
                    "Referrer-Policy": "no-referrer",
                }
            )

        app = web.Application(middlewares=[self.check_origin])
        app.cleanup_ctx.append(self.lifecycle)
        app.on_shutdown.append(self.shutdown)
        app.on_response_prepare.append(headers)
        app.add_routes(
            [
                web.get("/", index),
                web.static("/assets", dist / "assets"),
                web.get("/api/me", self.me),
                web.post("/api/login", self.login),
                web.post("/api/logout", self.logout),
                web.get("/api/live", self.live),
                web.get("/api/sessions", self.recordings),
                web.get("/api/sessions/{sid}/{format:events|export}", self.recording),
            ]
        )
        return app

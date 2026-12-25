"""Ephemeral loopback-only web app for the fictional studio. No publish or proxy routes."""
import argparse
import asyncio
from contextlib import suppress
import json
from pathlib import Path
import secrets
import socket
import sys
import tempfile
import time
import webbrowser

from aiohttp import web, WSMsgType

from lab_api import LabAPI
from lab_services import BgeIndex, LAB
from studio import Conflict, Rejected, Studio

FILES = {
    "/": ("studio.html", "text/html"),
    "/studio.css": ("studio.css", "text/css"),
    "/portrait.js": ("portrait.js", "text/javascript"),
    "/studio.js": ("studio.js", "text/javascript"),
    "/stage.js": ("stage.js", "text/javascript"),
    "/mark.svg": ("mark.svg", "image/svg+xml"),
}
POLICY = ("default-src 'none'; script-src 'self'; connect-src 'self' {watch}; "
          "style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'; "
          "base-uri 'none'; form-action 'none'; object-src 'none'")
MAX_BYTES = 96 * 1024


def answer(status, error):
    return web.json_response({"error": error}, status=status)


def parse_map(items):
    if len(dict(items)) != len(items):
        raise ValueError("Duplicate fields")
    return dict(items)


class Loopback:
    """Only the original launcher holds the capability in the URL fragment."""
    def __init__(self, directory, index=None):
        self.directory = directory
        self.index = index
        self.proof = secrets.token_urlsafe(32)
        self.stop = asyncio.Event()
        self.last = time.monotonic()
        self.runner = self.task = self.host = self.api = None
        self.socket = None
        self.monitors = set()
        self.listening = set()

    async def start(self):
        if self.runner or self.socket:
            raise RuntimeError("Already running")
        try:
            self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            if sys.platform == "win32":
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            self.socket.bind(("127.0.0.1", 0))
            self.address = "127.0.0.1:%s" % self.socket.getsockname()[1]
            self.origin = "http://" + self.address
            self.host = Studio(self.directory, self.index)
            self.api = LabAPI(self.host)
            await self.host.boot()
            app = web.Application(client_max_size=MAX_BYTES)
            app.on_shutdown.append(self._shutdown_monitors)
            app.router.add_route("*", "/{tail:.*}", self.request)
            self.runner = web.AppRunner(app, access_log=None, shutdown_timeout=8,
                                        auto_decompress=False)
            await self.runner.setup()
            await web.SockSite(self.runner, self.socket).start()
            self.task = asyncio.create_task(self._sweep())
            return self.origin + "/#" + self.proof
        except BaseException:
            await self.close()
            raise

    async def _sweep(self):
        while not self.stop.is_set():
            await asyncio.sleep(20)
            self.api.expire()
            if time.monotonic() - self.last > 30 * 60:
                self.stop.set()

    async def request(self, req):
        try:
            response = await self._dispatch(req)
        except Conflict:
            response = answer(409, "conflict")
        except Rejected as exc:
            if exc.status == "cancelled":
                response = answer(409, "retired")
            elif exc.status == "forbidden":
                response = answer(403, "forbidden")
            elif exc.status == "timeout":
                response = answer(504, "timeout")
            else:
                response = answer(503, "unavailable")
        except web.HTTPRequestEntityTooLarge:
            response = answer(413, "too_large")
        except (KeyError, ValueError, TypeError, RecursionError):
            response = answer(400, "invalid")
        except Exception:
            response = answer(503, "unavailable")
        response.headers.update({
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "X-Frame-Options": "DENY",
            "Referrer-Policy": "no-referrer",
            "Cross-Origin-Resource-Policy": "same-origin",
            "Content-Security-Policy": POLICY.format(watch="ws://" + self.address),
            "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
        })
        return response

    async def _dispatch(self, req):
        if (req.remote != "127.0.0.1" or req.headers.getall("Host", []) != [self.address]
                or req.raw_path != req.path):
            return answer(403, "forbidden")
        if req.method == "GET" and req.path == "/watch":
            if (req.headers.getall("Origin", []) != [self.origin]
                    or req.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin"
                    or req.headers.get("Sec-WebSocket-Protocol")):
                return answer(403, "forbidden")
            return await self._monitor(req)
        if req.method == "GET" and req.path in FILES:
            name, kind = FILES[req.path]
            return web.Response(text=(LAB / name).read_text(encoding="utf-8"),
                                content_type=kind, charset="utf-8")
        if req.method != "POST" or not req.path.startswith("/api/"):
            return answer(404, "missing")
        if (req.headers.getall("Origin", []) != [self.origin]
                or req.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin"
                or "Content-Encoding" in req.headers
                or req.content_type != "application/json"
                or len(req.headers.getall("X-Studio", [])) != 1
                or not secrets.compare_digest(req.headers["X-Studio"].encode(), self.proof.encode())):
            return answer(403, "unauthorized")
        data = json.loads((await asyncio.wait_for(req.read(), 4)).decode("utf-8"),
                          object_pairs_hook=parse_map)
        if type(data) is not dict:
            raise ValueError("Expected a JSON object")
        self.last = time.monotonic()
        operation = req.path[len("/api/"):]
        if operation == "exit" and data == {}:
            self.stop.set()
            return web.json_response({"ok": True})
        return web.json_response(await self.api.invoke(operation, data))

    async def _shutdown_monitors(self, app):
        await asyncio.gather(*(ws.close(code=1001) for ws in tuple(self.monitors)),
                             return_exceptions=True)

    async def _monitor(self, req):
        # One loopback socket per preview. A held HTTP request in each window
        # would exhaust the browser's connection pool and block operator edits.
        ws = web.WebSocketResponse(max_msg_size=1024, compress=False, timeout=1)
        if not ws.can_prepare(req).ok:
            return answer(400, "invalid")
        if self.stop.is_set() or len(self.monitors) >= 64:
            return answer(503, "unavailable")
        self.monitors.add(ws)
        tasks = []
        event = None
        try:
            await ws.prepare(req)
            msg = await ws.receive(timeout=4)
            if msg.type != WSMsgType.TEXT:
                return ws
            auth = json.loads(msg.data, object_pairs_hook=parse_map)
            if (type(auth) is not dict or set(auth) != {"proof", "scope"}
                    or type(auth["proof"]) is not str
                    or not secrets.compare_digest(auth["proof"].encode(), self.proof.encode())):
                return ws
            target = self.api.retirement(auth["scope"])
            if target in self.listening:
                return ws
            event = target
            self.listening.add(event)
            await ws.send_str("ready")
            # There is no request protocol after subscription. Close on
            # retirement, browser disconnect or any additional client data.
            tasks = [asyncio.create_task(event.wait()), asyncio.create_task(ws.receive())]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        except (Rejected, ValueError, RecursionError, asyncio.TimeoutError, ConnectionError):
            pass
        finally:
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            self.monitors.discard(ws)
            if event is not None:
                self.listening.discard(event)
            if ws.prepared:
                await ws.close()
        return ws

    async def close(self):
        self.stop.set()
        if self.task:
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
        try:
            if self.runner:
                await self.runner.cleanup()
        finally:
            if self.socket:
                self.socket.close()
            if self.api:
                await self.api.close()
            elif self.host:
                await self.host.close()


async def verify_portable():
    """Verify loopback, assets, role isolation and restart in disposable storage."""
    from aiohttp import ClientSession

    def require(condition):
        if not condition:
            raise RuntimeError("Portable test failed")

    with tempfile.TemporaryDirectory() as tmp:
        first = None
        for boot in range(2):
            app = Loopback(Path(tmp) / "state")
            try:
                await app.start()
                async with ClientSession(trust_env=False) as http:
                    async def invoke(method, **payload):
                        headers = {"Origin": app.origin, "X-Studio": app.proof}
                        async with http.post(app.origin + "/api/" + method, headers=headers,
                                             json=payload) as res:
                            require(res.status == 200)
                            return await res.json()

                    for path in FILES:
                        async with http.get(app.origin + path) as res:
                            require(res.status == 200 and bool(await res.read()))
                    view = await invoke("snapshot")
                    require(len(view["roles"]) == 2 and len(view["pose"]["points"]) == 93)
                    amber, cyan = view["roles"]
                    require(amber["running"] and cyan["running"] == (boot == 0))
                    require(view["gates"][-1]["status"] == "locked")
                    scope = dict(role=amber["role"], version=amber["current"])
                    session = await invoke("connect", **scope, profile="host")
                    scope.update(ticket=session["ticket"])
                    answer = await invoke("ask", **scope, question="今天几点开放",
                                          serial=1, tool=None, recall=bool(boot))
                    require("上午九点" in answer["text"] and "下午三点" not in answer["text"])
                    if boot == 0:
                        first = amber["digest"]
                        receipt = await invoke("delivered", **scope, turn=answer["turn"])
                        require(receipt["status"] == "saved")
                        await invoke("stop", role=cyan["role"], revision=cyan["revision"])
                    else:
                        require(amber["digest"] == first and answer["source"] == "memory")
                        check = await invoke("rehearse")
                        require(check["fault_rollback"] and check["remaining"] == 0)
                    await invoke("disconnect", **scope)
                    await invoke("exit")
                    require(app.stop.is_set())
            finally:
                await app.close()
    print("PASS 2 boots, 2 fictional roles, local assets, FAQ, saved memory, 6 stages and rollback")


async def launch(args):
    if args.check:
        await verify_portable()
        return
    index = BgeIndex(args.models.resolve(strict=True)) if args.models else None
    server = Loopback(args.state, index)
    try:
        url = await server.start()
        print("数字人离线工作台已启动。关闭工作台可用页面中的「退出」，也可在此按 Ctrl+C。", flush=True)
        if not webbrowser.open(url, new=2):
            raise RuntimeError("系统浏览器未能启动")
        await server.stop.wait()
    finally:
        await server.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, default=Path.home() / ".avatar-studio-offline")
    parser.add_argument("--check", action="store_true", help="Test in a disposable studio")
    parser.set_defaults(models=None)
    if not getattr(sys, "frozen", False):
        parser.add_argument("--models", type=Path, help="Optional existing BGE folder. Use separate state.")
    try:
        asyncio.run(launch(parser.parse_args()))
    except KeyboardInterrupt:
        pass
    except Conflict:
        print("工作台目录正在使用或版本冲突。请检查已打开的工作台。")
        return 2
    except (OSError, ValueError, RuntimeError):
        print("工作台启动失败。请检查文件完整性、可写数据目录及系统浏览器。")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

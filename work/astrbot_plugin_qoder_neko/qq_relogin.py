"""Deliver changing QQ login codes to the bound WeChat administrator."""

import asyncio
import base64
import json
import re
import time
from contextlib import suppress
from importlib import import_module

from aiocqhttp.exceptions import Error as OneBotError

POLL_SECONDS = 12
ACTIVE_POLL_SECONDS = 3
WATCH_SECONDS = 600
WECHAT_ID = re.compile(r"[A-Za-z0-9_-]{3,96}")
QR_GENERATION = re.compile(r"[a-f0-9]{40}")
SOCKET = "/run/sibot-qq-private-login.sock"
STATUS_REPLY = {
    "confirming": "已扫码，请在手机 QQ 上确认登录。",
    "starting": "QQ 正在准备新的登录码，稍后会发到这里。",
    "unavailable": "现在查不到 QQ 登录状态，稍后再发 /QQ登录。",
}


class QQRelogin:
    def __init__(self, plugin):
        self.plugin = plugin
        self.wechat_platform = str(plugin.config.get("qq_relogin_wechat_platform") or "wechat-si").strip()
        self.qq_platform = str(plugin.config.get("qq_relogin_qq_platform") or "qq-personal").strip()
        self.socket = str(plugin.config.get("qq_relogin_socket") or SOCKET).strip()
        self.state_key = f"qq-relogin:{self.qq_platform}:{self.wechat_platform}"
        root = __package__.rpartition(".")[0]
        self.native = import_module(f"{root + '.' if root else ''}astrbot_plugin_wechat_native.native_client")
        self.lock = asyncio.Lock()
        self.task = None
        self.scan_checks = 0
        self.last_warning = float("-inf")

    def start(self):
        if self.task is None:
            self.task = asyncio.create_task(self.watch(), name="si-qq-wechat-relogin")
            self.plugin.logger.info("QQ 掉线的微信私聊换码已启用")

    async def close(self):
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None

    async def watch(self):
        while True:
            try:
                async with self.lock:
                    await self._check()
            except Exception as error:
                self.scan_checks = 0
                self._warn(error)
            await asyncio.sleep(ACTIVE_POLL_SECONDS if self.scan_checks >= 2 else POLL_SECONDS)

    def _warn(self, error):
        if time.monotonic() - self.last_warning >= 120:
            self.plugin.logger.warning("QQ 微信换码暂不可用（%s）", type(error).__name__)
            self.last_warning = time.monotonic()

    async def request_code(self, sender):
        async with self.lock:
            try:
                return await self._check(sender)
            except Exception as error:
                self._warn(error)
                return STATUS_REPLY["unavailable"]

    async def _bridge(self, action):
        async with asyncio.timeout(10):
            reader, writer = await asyncio.open_unix_connection(self.socket, limit=400000)
            try:
                writer.write(action.encode("ascii") + b"\n")
                await writer.drain()
                result = json.loads(await reader.readline())
                if not isinstance(result, dict):
                    raise ValueError("Invalid local QQ status")
                return result
            finally:
                writer.close()
                with suppress(OSError):
                    await writer.wait_closed()

    async def _qq_connected(self):
        adapter = self.plugin.context.get_platform_inst(self.qq_platform)
        if adapter is None or adapter.meta().name != "aiocqhttp":
            return False
        try:
            async with asyncio.timeout(3):
                state = await adapter.get_client().call_action("get_status")
        except (OneBotError, TimeoutError, OSError):
            return False
        return isinstance(state, dict) and state.get("online") is True

    async def _peer(self, sender):
        owner = await self.plugin.chat_models.operator(self.wechat_platform)
        if not isinstance(owner, str) or not WECHAT_ID.fullmatch(owner) or (sender is not None and sender != owner):
            return None, None
        adapter = self.plugin.context.get_platform_inst(self.wechat_platform)
        if adapter is None or adapter.meta().name != "wechat_native" or adapter.stopped or adapter.client.closed:
            return None, None
        cfg = adapter.native_config
        if not cfg.enable_private_reply or (cfg.allowed_users and owner not in cfg.allowed_users):
            return None, None
        await self._validate_peer(adapter, owner)
        return adapter, owner

    async def _validate_peer(self, adapter, peer):
        if await self.plugin.chat_models.operator(self.wechat_platform) != peer:
            raise RuntimeError("WeChat operator changed")
        async with asyncio.timeout(5):
            account = await adapter.client.account()
        if (
            account.get("id") != adapter.native_config.account_id or not account.get("ownUsername")
            or account["ownUsername"] == peer or account.get("authenticated") is not True
            or account.get("connection") != "online"
        ):
            raise RuntimeError("WeChat private route unavailable")

    async def _check(self, sender=None):
        manual = sender is not None
        if manual and await self.plugin.chat_models.operator(self.wechat_platform) != sender:
            return None
        phase = (await self._bridge("status")).get("state")
        state = await self.plugin.get_kv_data(self.state_key, None) or {}
        if phase == "online":
            self.scan_checks = 0
            if state:
                await self.plugin.delete_kv_data(self.state_key)
            if manual:
                return "QQ 已重新接入 AstrBot。" if await self._qq_connected() else "QQ 已登录，正在接回 AstrBot。"
            return None
        if phase != "scan" and not (manual and phase == "confirming"):
            if phase not in {"confirming", "starting"}:
                self.scan_checks = 0
            return STATUS_REPLY.get(phase, STATUS_REPLY["unavailable"])

        self.scan_checks = min(2, self.scan_checks + 1)
        now = time.time()
        if not manual:
            if self.scan_checks < 2 or (state.get("until") and now >= state["until"]):
                self.scan_checks = 0 if state.get("until") else self.scan_checks
                return None

        adapter, peer = await self._peer(sender)
        if adapter is None:
            return None
        result = await self._bridge("refresh" if manual else "qr")
        phase = result.get("state")
        if phase != "scan":
            return STATUS_REPLY.get(phase, STATUS_REPLY["unavailable"])
        generation = result.get("generation")
        if not isinstance(generation, str) or not QR_GENERATION.fullmatch(generation):
            raise ValueError("Invalid QQ QR generation")
        if generation == state.get("generation"):
            return "当前二维码已经在这条私聊，请扫最新一张。" if manual else None
        png = base64.b64decode(result["png"], validate=True)
        if not 64 <= len(png) <= 262144 or not png.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("Invalid QQ login image")

        key = "si-qq-live-" + generation
        await self._deliver(adapter, peer, png, key)
        first = not state.get("until") or now >= state["until"]
        state = {
            "until": now + WATCH_SECONDS if first or manual else state["until"],
            "generation": generation,
        }
        await self.plugin.put_kv_data(self.state_key, state)
        if first:
            with suppress(self.native.NativeAPIError, self.native.SendError, OSError, RuntimeError, TimeoutError):
                await self._validate_peer(adapter, peer)
                await adapter.client.send_text(
                    peer, "QQ 登录码换新时我会发到这里。请扫最新一张，并在手机 QQ 上确认。"
                    "这轮换码持续 10 分钟，之后私聊发「二维码」可以续领。", key + "-instructions",
                )
        return None

    async def _deliver(self, adapter, peer, png, key):
        client = adapter.client
        try:
            prior = await client.send_by_key(key)
        except self.native.NativeAPIError as error:
            if error.status != 404:
                raise
        else:
            if prior.get("accountId") != adapter.native_config.account_id or (
                prior.get("threadId") or prior.get("destination")
            ) != peer:
                raise RuntimeError("QQ code receipt belongs to another send")
            if prior.get("state") in {"accepted", "completed", "succeeded"}:
                return
            raise RuntimeError("Prior image send is still pending or was rejected")

        async def before_send():
            await self._validate_peer(adapter, peer)

        await client.send_image(peer, png, "image/png", key, record_job=lambda _: None, before_send=before_send)
        self.plugin.logger.info("已向绑定微信私聊发出新一代 QQ 登录码")

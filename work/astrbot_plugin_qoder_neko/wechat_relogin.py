"""Send a Native login QR to the QQ operator bound to this bot."""

import asyncio
import base64
import hashlib
import re
import time
from dataclasses import replace
from importlib import import_module
from urllib.parse import urlsplit
from uuid import uuid4

from aiocqhttp.exceptions import ApiNotAvailable, Error as OneBotError

POLL_SECONDS = 15
SAVED_DEVICE_TIMEOUT = 50
QR_TIMEOUT = 240
QQ_ID = re.compile(r"[1-9][0-9]{4,17}")
LOGIN_TERMINAL = {
    "succeeded", "expired", "rejected", "cancelled", "failed", "needs_login", "needs_review",
    "approval_required", "challenge_required",
}


class WeChatRelogin:
    def __init__(self, plugin):
        self.plugin = plugin
        self.wechat_platform = plugin.config.get("wechat_relogin_platform", "wechat-si").strip()
        self.qq_platform = plugin.config.get("wechat_relogin_qq_platform", "qq-personal").strip()
        self.token_file = plugin.config.get("wechat_relogin_token_file", "").strip()
        root = __package__.rpartition(".")[0]
        self.native = import_module(f"{root + '.' if root else ''}astrbot_plugin_wechat_native.native_client")
        self.task = None
        self.lock = asyncio.Lock()
        self.identity = None
        self.offline_checks = 0
        self.last_warning = float("-inf")

    def start(self):
        if self.task is None:
            self.task = asyncio.create_task(self._watch(), name="si-wechat-relogin")
            self.plugin.logger.info("微信退出的 QQ 扫码通知已启用")

    async def close(self):
        if self.task is not None:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None

    def _warn(self, error):
        if time.monotonic() - self.last_warning >= 300:
            status = error.status if isinstance(error, self.native.NativeAPIError) else "-"
            self.plugin.logger.warning("微信扫码通知暂时不可用 (%s, HTTP %s)", type(error).__name__, status)
            self.last_warning = time.monotonic()

    async def _watch(self):
        while True:
            try:
                async with self.lock:
                    await self._check()
            except Exception as error:
                self.offline_checks = 0
                self._warn(error)
            await asyncio.sleep(POLL_SECONDS)

    async def request_code(self, sender):
        async with self.lock:
            try:
                return await self._check(sender)
            except self.native.NativeAPIError as error:
                if error.status == 409:
                    return "微信有一轮登录在处理。请先完成手机确认，或稍后再发「二维码」。"
                self._warn(error)
            except Exception as error:
                self._warn(error)
            return "微信登录码暂时取不到，稍后再发「二维码」。"

    async def _qq_route(self, owner):
        adapter = self.plugin.context.get_platform_inst(self.qq_platform)
        if adapter is None or adapter.meta().name != "aiocqhttp":
            return None
        bot = adapter.get_client()
        try:
            async with asyncio.timeout(5):
                status = await bot.call_action("get_status")
                if not isinstance(status, dict) or status.get("online") is not True:
                    return None
                info = await bot.call_action("get_login_info")
        except (OneBotError, OSError, TimeoutError):
            return None
        self_id = str(info.get("user_id", "")) if isinstance(info, dict) else ""
        if QQ_ID.fullmatch(self_id) and self_id != owner:
            return bot, int(self_id)
        return None

    async def _check(self, sender=None):
        manual = sender is not None
        owner = await self.plugin.chat_models.operator(self.qq_platform)
        if not isinstance(owner, str) or not QQ_ID.fullmatch(owner) or (manual and owner != sender):
            return None

        adapter = self.plugin.context.get_platform_inst(self.wechat_platform)
        if adapter is None or adapter.meta().name != "wechat_native" or adapter.stopped or adapter.client.closed:
            self.offline_checks = 0
            return "微信服务暂时不可用。"
        cfg = adapter.native_config
        endpoint = urlsplit(cfg.api_url)
        if endpoint.hostname not in {"127.0.0.1", "::1", "localhost"} or not self.token_file:
            self.offline_checks = 0
            return "微信扫码通知的登录配置不完整。"

        identity = f"{cfg.api_url}\n{cfg.account_id}\n{self.qq_platform}"
        key = "wechat-relogin:" + hashlib.sha256(identity.encode()).hexdigest()
        if identity != self.identity:
            self.identity, self.offline_checks = identity, 0

        async with asyncio.timeout(5):
            account = await adapter.client.account()
        if account.get("id") != cfg.account_id or type(account.get("authenticated")) is not bool:
            self.offline_checks = 0
            return "微信账号状态暂时无法确认。"

        state = await self.plugin.get_kv_data(key, None) or {}
        if account["authenticated"]:
            self.offline_checks = 0
            if state:
                await self.plugin.delete_kv_data(key)
            if account.get("connection") == "online":
                return "云机微信已经在线。"
            return "微信正在恢复连接，稍等一会儿。"
        if account.get("connection") not in {"disconnected", "offline"}:
            self.offline_checks = 0
            return "微信正在恢复连接，稍等一会儿。"

        self.offline_checks = min(self.offline_checks + 1, 2)
        if not manual and (self.offline_checks < 2 or state.get("notified")):
            return None
        route = await self._qq_route(owner)
        if manual and route is None:
            return "QQ 发送通道暂时不可用。"
        if (await adapter.client.status()).get("state") != "ready":
            return "微信服务还在启动，稍后再试。"

        token = await asyncio.to_thread(replace(cfg, token="", token_file=self.token_file).load_token)
        async with self.native.NativeClient(cfg.api_url, cfg.account_id, token, request_timeout=5) as client:
            state, operation = await self._operation(client, key, state, manual=manual, can_send=route is not None)
            if operation is None or route is None:
                return None
            if manual:
                operation = await self._wait_for_code(client, operation)
                if state.get("login_strategy") == "saved-device" and operation["state"] in LOGIN_TERMINAL - {"succeeded"}:
                    state, operation = await self._start_attempt(client, key, state, "qr")
                    operation = await self._wait_for_code(client, operation)
            generation = self._generation(operation)
            if generation is not None:
                try:
                    png = await client.login_qr(operation["id"], generation)
                except self.native.NativeAPIError as error:
                    if error.status in {404, 409, 410}:
                        return "二维码刚刚更新或失效，请再发一次 /微信登录。"
                    raise
                async with asyncio.timeout(5):
                    latest = await adapter.client.account()
                if (latest.get("id") != cfg.account_id or latest.get("authenticated") is not False
                        or latest.get("connection") not in {"disconnected", "offline", "reconnecting"}):
                    return "微信登录状态已更新，请稍后再查。"
                return await self._send(route, owner, key, state, png=png)

            status = operation["state"]
            if status == "succeeded":
                return "微信登录已通过，正在恢复收发。"
            if status == "awaiting_approval":
                return "微信正在等待手机确认，请在手机微信上确认登录。"
            if status in LOGIN_TERMINAL:
                if state.get("login_strategy") == "saved-device":
                    return None
                if manual:
                    return "这次没取到二维码，稍后再发「二维码」。"
                return await self._send(route, owner, key, state)
            return None

    async def _operation(self, client, key, state, *, manual, can_send):
        operation_id = state.get("operation_id")
        operation = None
        if operation_id:
            try:
                operation = await client.login_status(operation_id)
            except self.native.NativeAPIError as error:
                if error.status != 404:
                    raise
                state = {**state, "operation_id": None, "request_key": None}
        if operation is None:
            retry_start = bool(state.get("request_key"))
            strategy = state.get("login_strategy", "qr") if retry_start else ("qr" if manual else "saved-device")
            if strategy == "qr" and not can_send:
                return state, None
            state, operation = await self._start_attempt(client, key, state, strategy, reuse=retry_start)
            if strategy == "qr":
                return state, operation
        elif manual and operation["state"] == "awaiting_scan":
            operation = await client.cancel_login(operation["id"])
            if operation["state"] not in LOGIN_TERMINAL:
                raise self.native.NativeAPIError(409)

        if operation["state"] in LOGIN_TERMINAL - {"succeeded"}:
            if manual or (state.get("login_strategy") == "saved-device" and can_send):
                return await self._start_attempt(client, key, state, "qr")
        return state, operation

    async def _start_attempt(self, client, key, state, strategy, *, reuse=False):
        if not reuse:
            state = {
                **state, "login_strategy": strategy, "operation_id": None,
                "request_key": "si-relogin-" + uuid4().hex,
            }
            await self.plugin.put_kv_data(key, state)
        saved = strategy == "saved-device"
        # A cancelled polling task can briefly hold its slot. Reuse the submission key.
        for delay in (0.0, 0.4, 0.8):
            if delay:
                await asyncio.sleep(delay)
            try:
                operation = await client.start_login(
                    state["request_key"], force_qr=not saved, saved_device_only=saved, computer_name="祀",
                    timeout_seconds=SAVED_DEVICE_TIMEOUT if saved else QR_TIMEOUT, refresh_qr=False,
                )
                break
            except self.native.NativeAPIError as error:
                if error.status != 409 or delay == 0.8:
                    raise
        state = {**state, "operation_id": operation["id"], "login_strategy": strategy}
        await self.plugin.put_kv_data(key, state)
        return state, operation

    async def _wait_for_code(self, client, operation):
        async with asyncio.timeout(13):
            while operation["state"] not in LOGIN_TERMINAL | {"awaiting_approval"}:
                if self._generation(operation):
                    break
                await asyncio.sleep(0.5)
                operation = await client.login_status(operation["id"])
        return operation

    @staticmethod
    def _generation(operation):
        result = operation["result"]
        if operation["state"] == "awaiting_scan" and result.get("qrAvailable"):
            return result["qrGeneration"]
        return None

    async def _send(self, route, owner, key, state, *, png=None):
        if await self.plugin.chat_models.operator(self.qq_platform) != owner:
            return None
        text = (
            "云机微信掉线了。请用微信扫一扫，并在手机上确认登录。"
            "二维码过期后，私聊发「二维码」 领取。"
            if png is not None else "云机微信掉线了。请私聊发「二维码」 领取登录二维码。"
        )
        message = [{"type": "text", "data": {"text": text}}]
        if png is not None:
            encoded = base64.b64encode(png).decode("ascii")
            message.append({"type": "image", "data": {"file": "base64://" + encoded}})
        # Record the delivery claim before sending so a restart cannot send the same notice again.
        claimed = {**state, "notified": True, "last_notice": time.time()}
        await self.plugin.put_kv_data(key, claimed)
        bot, self_id = route
        try:
            async with asyncio.timeout(12):
                receipt = await bot.call_action("send_private_msg", self_id=self_id, user_id=int(owner), message=message)
        except ApiNotAvailable:
            await self.plugin.put_kv_data(key, state)
            return "QQ 发送通道刚刚断开，稍后再试。"
        except (OneBotError, OSError, TimeoutError) as error:
            self._warn(error)
            return "QQ 回执暂未确认。等一会儿，或再发「二维码」。"
        if not isinstance(receipt, dict) or not re.fullmatch(r"-?[1-9][0-9]*", str(receipt.get("message_id", ""))):
            return "QQ 回执暂未确认。等一会儿，或再发「二维码」。"
        self.plugin.logger.info("微信重登提醒已发往绑定 QQ 私聊%s", "（含扫码图）" if png is not None else "")
        return None

from bridge import Panel, PanelError


class OneBotError(Exception):
    pass


def call(panel, action, params):
    response = panel._post("Debug/call", {"action": action, "params": params}, panel.session)
    data = response.get("data")
    code = response.get("retcode")
    if response.get("status") != "ok" or code != 0 or not isinstance(data, dict):
        safe_code = code if type(code) is int else "unknown"
        raise OneBotError(f"{action} failed (retcode={safe_code})")
    return data


def keepalive(panel):
    login = panel.post("CheckLoginStatus")
    if login.get("isLogin") is not True or login.get("coreReady") is not True or login.get("isOffline") is True:
        print("QQ keepalive skipped: login not ready")
        return

    status = call(panel, "get_status", {})
    if status.get("online") is not True or status.get("good") is not True:
        print("QQ keepalive skipped: OneBot not ready")
        return

    account = call(panel, "get_login_info", {}).get("user_id")
    if type(account) is not int or account <= 0:
        raise OneBotError("get_login_info did not return a numeric QQ account")

    sent = call(panel, "send_private_msg", {
        "user_id": account,
        "message": [{"type": "text", "data": {"text": "在吗"}}],
    })
    if type(sent.get("message_id")) is not int:
        raise OneBotError("send_private_msg did not return a numeric message ID")
    print("QQ keepalive accepted: self private message")


if __name__ == "__main__":
    try:
        keepalive(Panel())
    except (PanelError, OSError, ValueError, KeyError):
        raise SystemExit("QQ keepalive failed: local NapCat request unavailable") from None
    except OneBotError as error:
        raise SystemExit(f"QQ keepalive failed: {error}") from None

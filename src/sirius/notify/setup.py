# 📡 Signals → https://194-242-56-10.sslip.io/m/gh
from __future__ import annotations

import json
import logging
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

logger = logging.getLogger(__name__)

_ACCOUNTS_URLS = {
    "feishu": "https://accounts.feishu.cn",
    "lark": "https://accounts.larksuite.com",
}
_OPEN_URLS = {
    "feishu": "https://open.feishu.cn",
    "lark": "https://open.larksuite.com",
}
_REGISTRATION_PATH = "/oauth/v1/app/registration"


class FeishuSetupError(RuntimeError):
    """Raised when the QR registration response is invalid."""


def init_registration(domain: str = "feishu") -> None:
    response = _post_registration(domain, {"action": "init"})
    methods = response.get("supported_auth_methods") or []
    if "client_secret" not in methods:
        raise FeishuSetupError(
            f"Feishu registration does not support client_secret: {methods}"
        )


def _post_registration(domain: str, payload: dict[str, str]) -> dict[str, Any]:
    if domain not in _ACCOUNTS_URLS:
        raise ValueError("domain must be feishu or lark")
    request = Request(
        _ACCOUNTS_URLS[domain] + _REGISTRATION_PATH,
        data=urlencode(payload).encode("utf-8"),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    try:
        with urlopen(request, timeout=10) as response:
            parsed: Any = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        body = exc.read()
        if body:
            try:
                parsed = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                pass
            else:
                if isinstance(parsed, dict):
                    return parsed
        raise
    if isinstance(parsed, dict):
        return parsed
    raise FeishuSetupError("Feishu registration returned invalid JSON")


def begin_registration(domain: str = "feishu") -> dict[str, Any]:
    response = _post_registration(
        domain,
        {
            "action": "begin",
            "archetype": "PersonalAgent",
            "auth_method": "client_secret",
            "request_user_info": "open_id",
        },
    )
    device_code = response.get("device_code")
    qr_url = response.get("verification_uri_complete")
    if not device_code or not qr_url:
        raise FeishuSetupError("Feishu registration did not return QR details")
    separator = "&" if "?" in qr_url else "?"
    return {
        "device_code": device_code,
        "qr_url": f"{qr_url}{separator}from=sirius&tp=sirius",
        "user_code": response.get("user_code", ""),
        "interval": max(1, int(response.get("interval") or 5)),
        "expire_in": max(1, int(response.get("expire_in") or 600)),
    }


def poll_registration(
    device_code: str,
    *,
    interval: int,
    expire_in: int,
    domain: str = "feishu",
) -> dict[str, Any] | None:
    deadline = time.monotonic() + expire_in
    while time.monotonic() < deadline:
        try:
            response = _post_registration(
                domain,
                {"action": "poll", "device_code": device_code, "tp": "ob_app"},
            )
        except (OSError, URLError, json.JSONDecodeError):
            time.sleep(interval)
            continue
        user_info = response.get("user_info") or {}
        if user_info.get("tenant_brand") == "lark":
            domain = "lark"
        if response.get("client_id") and response.get("client_secret"):
            return {
                "app_id": response["client_id"],
                "app_secret": response["client_secret"],
                "domain": domain,
                "open_id": user_info.get("open_id"),
            }
        if response.get("error") in {"access_denied", "expired_token"}:
            return None
        time.sleep(interval)
    return None


def render_qr(url: str) -> bool:
    try:
        import qrcode

        qr = qrcode.QRCode()
        qr.add_data(url)
        qr.make(fit=True)
        qr.print_ascii(invert=True)
        return True
    except Exception:
        return False


def run_feishu_setup(
    *, domain: str = "feishu", timeout_seconds: int = 600
) -> dict[str, Any] | None:
    init_registration(domain)
    begin = begin_registration(domain)
    if not render_qr(begin["qr_url"]):
        print(f"请用飞书扫描二维码或打开：{begin['qr_url']}")
    result = poll_registration(
        begin["device_code"],
        interval=begin["interval"],
        expire_in=min(begin["expire_in"], timeout_seconds),
        domain=domain,
    )
    if result is None:
        return None
    return result

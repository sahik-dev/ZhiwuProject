"""寄驗證信之前的真人驗證（Cloudflare Turnstile）。TURNSTILE_SITE_KEY 和 TURNSTILE_SECRET 都填了才啟用。"""
import json
import urllib.error
import urllib.parse
import urllib.request

from . import config, notices

URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
# 這些是使用者那邊的問題，其他的（密鑰錯、Cloudflare 壞掉）要通知管理員
_USER_ERRORS = {"missing-input-response", "invalid-input-response", "timeout-or-duplicate"}


def enabled() -> bool:
    return bool(config.TURNSTILE_SITE_KEY and config.TURNSTILE_SECRET)


def _verify(token: str) -> dict:
    data = urllib.parse.urlencode({"secret": config.TURNSTILE_SECRET, "response": token}).encode()
    req = urllib.request.Request(URL, data, {"User-Agent": "turnstile-client"})
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            return json.load(e)   # 4xx 也會附上錯誤代碼
        except ValueError:
            raise e from None


def ok(token: str) -> bool:
    if not enabled():
        return True
    if not token or len(token) > 2048:
        return False
    try:
        r = _verify(token)
        errors = [str(x) for x in r.get("error-codes") or []]
        if r.get("success") is True:
            return True
    except Exception as e:
        errors = [type(e).__name__]
    if not errors or set(errors) - _USER_ERRORS:
        print("[captcha] verify failed:", errors, flush=True)
        notices.add("captcha_error", None, ", ".join(errors)[:100])
    return False

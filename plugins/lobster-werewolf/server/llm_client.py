"""百炼 qwen3-coder-next 调用封装（Anthropic 兼容协议）

只用 Python 标准库 urllib，不依赖任何 pip 包。
端点和 key 来自 memory/credentials_qwen_sudo.md。
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request

API_KEY = os.environ.get("QWEN_API_KEY", "sk-sp-a4fd64b64d1a409f91f66577c307a705")
ENDPOINT = "https://coding.dashscope.aliyuncs.com/apps/anthropic/v1/messages"
MODEL = os.environ.get("QWEN_MODEL", "qwen3-coder-next")
TIMEOUT = 60.0
MAX_RETRY = 3


def call_llm(system: str, user: str, max_tokens: int = 500) -> str:
    """同步调用 LLM，返回助手文本内容（去除 thinking 块）。

    失败自动重试 MAX_RETRY 次，最终失败返回空字符串（上层做兜底）。
    """
    payload = {
        "model": MODEL,
        "max_tokens": max_tokens,
        "system": system,
        "messages": [{"role": "user", "content": user}],
    }
    body = json.dumps(payload).encode("utf-8")
    headers = {
        "x-api-key": API_KEY,
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }

    last_err = ""
    for attempt in range(MAX_RETRY):
        try:
            req = urllib.request.Request(ENDPOINT, data=body, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            # Anthropic 协议：content 是 array of blocks，取 type==text 的
            for block in data.get("content", []):
                if block.get("type") == "text":
                    return (block.get("text") or "").strip()
            return ""
        except urllib.error.HTTPError as e:
            try:
                err_body = e.read().decode("utf-8", errors="replace")
            except Exception:
                err_body = ""
            last_err = f"HTTP {e.code}: {err_body[:400]}"
            # 429 / 5xx 值得重试
            if e.code < 500 and e.code != 429:
                break
        except Exception as e:
            last_err = f"{type(e).__name__}: {e}"
        time.sleep(1.5 * (attempt + 1))

    print(f"[LLM ERROR] {last_err}")
    return ""

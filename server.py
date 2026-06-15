"""
arena2api - Arena.ai to OpenAI API Proxy
=========================================

极简设计：Chrome 扩展提供 reCAPTCHA token 和 cookies，
本服务器负责 OpenAI 格式转换和 arena.ai API 调用。

使用方式：
  1. pip install -r requirements.txt
  2. python server.py
  3. 安装 Chrome 扩展，打开 arena.ai
  4. 在 OpenAI 客户端中配置 http://localhost:9090/v1
"""

import asyncio
import json
import logging
import os
import re
import secrets
import time
import uuid
from pathlib import Path
from typing import Optional


import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from starlette.responses import StreamingResponse, JSONResponse

# ============================================================
# 日志
# ============================================================
logging.basicConfig(
    level=logging.DEBUG if os.environ.get("DEBUG") else logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger("arena2api")

# ============================================================
# 配置
# ============================================================
PORT = int(os.environ.get("PORT", "9090"))
ARENA_BASE = "https://arena.ai"
ARENA_CREATE_EVAL = f"{ARENA_BASE}/nextjs-api/stream/create-evaluation"
ARENA_POST_EVAL = f"{ARENA_BASE}/nextjs-api/stream/post-to-evaluation"  # + /{id}

# reCAPTCHA
RECAPTCHA_V3_SITEKEY = "6LeTGMcsAAAAALuIlkVwIxaAuZA8VledA6d3Nnb0"

# ============================================================
# API Key Manager (persisted to api_keys.json)
# ============================================================
API_KEYS_FILE = Path(__file__).parent / "api_keys.json"


class APIKeyManager:
    """Manages API keys for authenticating OpenAI-compatible requests.

    Keys are persisted to a JSON file next to server.py.
    Supports env-var keys (ARENA2API_API_KEY / API_KEY) as fallback.
    """

    def __init__(self, path: Path = API_KEYS_FILE):
        self.path = path
        self.keys: dict[str, dict] = {}  # key_string -> {name, created, ...}
        self._load()

    # -- persistence ------------------------------------------------
    def _load(self):
        if self.path.exists():
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                self.keys = {k: v for k, v in data.items() if isinstance(v, dict)}
            except (json.JSONDecodeError, IOError):
                self.keys = {}
        # Also honour env-var keys (read-only, non-deletable)
        for env in ("ARENA2API_API_KEY", "API_KEY"):
            val = (os.environ.get(env) or "").strip()
            if val and val not in self.keys:
                self.keys[val] = {
                    "name": f"env:{env}",
                    "created": int(time.time()),
                    "source": "env",
                }

    def _save(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(self.keys, f, indent=2)

    # -- public api -------------------------------------------------
    def generate_key(self, name: str = "") -> str:
        """Generate a new random API key and persist it."""
        raw = secrets.token_urlsafe(32)
        key = f"sk-arena-{raw}"
        self.keys[key] = {
            "name": name or "auto-generated",
            "created": int(time.time()),
            "source": "generated",
        }
        self._save()
        return key

    def add_key(self, key: str, name: str = "") -> bool:
        """Add a custom user-supplied key. Returns False if already exists."""
        if key in self.keys:
            return False
        self.keys[key] = {
            "name": name or "custom",
            "created": int(time.time()),
            "source": "custom",
        }
        self._save()
        return True

    def delete_key(self, key: str) -> bool:
        """Delete a key. Env-var keys cannot be deleted."""
        info = self.keys.get(key)
        if not info:
            return False
        if info.get("source") == "env":
            return False
        del self.keys[key]
        self._save()
        return True

    def validate(self, key: str) -> bool:
        """Check if a key is valid."""
        return key in self.keys

    def has_keys(self) -> bool:
        """Returns True if at least one key is configured."""
        return len(self.keys) > 0

    def list_keys(self) -> list[dict]:
        """Return key info (masked) for the management UI."""
        result = []
        for k, info in self.keys.items():
            masked = k[:10] + "..." + k[-4:] if len(k) > 16 else k[:4] + "..."
            result.append({
                "key": k,
                "key_masked": masked,
                "name": info.get("name", ""),
                "created": info.get("created", 0),
                "source": info.get("source", "unknown"),
            })
        return result

    def ensure_default(self) -> str:
        """Ensure at least one key exists. Returns the key."""
        if self.keys:
            return next(iter(self.keys))
        return self.generate_key("default")


key_manager = APIKeyManager()


# ============================================================
# UUIDv7
# ============================================================
def uuid7() -> str:
    ts = int(time.time() * 1000)
    ra = secrets.randbits(12)
    rb = secrets.randbits(62)
    u = ts << 80 | (0x7000 | ra) << 64 | (0x8000000000000000 | rb)
    h = f"{u:032x}"
    return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:]}"


# ============================================================
# Token / Cookie Store（从扩展接收）
# ============================================================
class Store:
    def __init__(self):
        self.cookies: dict = {}
        self.auth_token: str = ""
        self.cf_clearance: str = ""
        self.v3_tokens: list = []  # [{token, action, ts}]
        self.seen_v3_tokens: dict = {}  # token -> first-seen timestamp
        self.v2_token: Optional[dict] = None
        self.v2_requested: bool = False
        self.v2_event = asyncio.Event()
        self.last_push: float = 0
        self.models: list = []
        self.text_models: dict = {}  # publicName -> id
        self.image_models: dict = {}
        self.vision_models: list = []
        self.next_actions: dict = {}  # action name -> hash

    @property
    def active(self) -> bool:
        return self.last_push > 0 and (time.time() - self.last_push < 120)

    def push(self, data: dict):
        self.last_push = time.time()
        if data.get("cookies"):
            self.cookies = data["cookies"]
        if data.get("auth_token"):
            self.auth_token = data["auth_token"]
        if data.get("cf_clearance"):
            self.cf_clearance = data["cf_clearance"]
        # V3 tokens
        now = time.time()
        self.seen_v3_tokens = {
            token: ts
            for token, ts in self.seen_v3_tokens.items()
            if now - ts < 120
        }
        if data.get("v3_tokens"):
            for t in data["v3_tokens"]:
                tok = t.get("token", "")
                if not tok or len(tok) < 20:
                    continue
                age = t.get("age_ms", 0)
                if age > 120000:
                    continue
                if tok in self.seen_v3_tokens:
                    continue
                token_ts = now - age / 1000
                self.v3_tokens.append({
                    "token": tok,
                    "action": t.get("action", "chat_submit"),
                    "ts": token_ts,
                })
                self.seen_v3_tokens[tok] = token_ts
            while len(self.v3_tokens) > 10:
                self.v3_tokens.pop(0)
        # V2 token
        if data.get("v2_token"):
            v2 = data["v2_token"]
            if v2.get("token") and v2.get("age_ms", 0) < 120000:
                self.v2_token = {
                    "token": v2["token"],
                    "ts": time.time() - v2.get("age_ms", 0) / 1000,
                }
                self.v2_requested = False
                self.v2_event.set()
        # Models
        if data.get("models"):
            self._update_models(data["models"])
        # Next actions
        if data.get("next_actions"):
            self.next_actions.update(data["next_actions"])

    def _update_models(self, models: list):
        self.models = models
        self.text_models = {}
        self.image_models = {}
        self.vision_models = []
        for m in models:
            name = m.get("publicName", "")
            mid = m.get("id", "")
            caps = m.get("capabilities", {})
            out_caps = caps.get("outputCapabilities", [])
            in_caps = caps.get("inputCapabilities", [])
            if self._has_capability(out_caps, "text"):
                self.text_models[name] = mid
            if self._has_capability(out_caps, "image"):
                self.image_models[name] = mid
            if self._has_capability(in_caps, "image"):
                self.vision_models.append(name)

    @staticmethod
    def _has_capability(capabilities, name: str) -> bool:
        if isinstance(capabilities, dict):
            return bool(capabilities.get(name))
        if isinstance(capabilities, (list, tuple, set)):
            return name in capabilities
        return capabilities == name

    def pop_v3_token(self) -> Optional[str]:
        now = time.time()
        self.v3_tokens = [t for t in self.v3_tokens if now - t["ts"] < 120]
        if not self.v3_tokens:
            return None
        return self.v3_tokens.pop(0)["token"]

    def pop_v2_token(self) -> Optional[str]:
        if not self.v2_token:
            return None
        if time.time() - self.v2_token["ts"] > 120:
            self.v2_token = None
            return None
        tok = self.v2_token["token"]
        self.v2_token = None
        return tok

    def request_v2_token(self):
        self.v2_requested = True
        self.v2_event.clear()

    async def wait_for_v2_token(self, timeout: float = 90) -> Optional[str]:
        if self.v2_token:
            return self.pop_v2_token()
        try:
            await asyncio.wait_for(self.v2_event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            self.v2_requested = False
            return None
        return self.pop_v2_token()

    def build_cookie_header(self) -> str:
        parts = []
        for k, v in self.cookies.items():
            parts.append(f"{k}={v}")
        return "; ".join(parts)

    def status(self) -> dict:
        now = time.time()
        valid_v3 = [t for t in self.v3_tokens if now - t["ts"] < 120]
        return {
            "active": self.active,
            "last_push_ago": round(now - self.last_push, 1) if self.last_push else None,
            "v3_tokens": len(valid_v3),
            "has_v2": bool(self.v2_token and now - self.v2_token["ts"] < 120),
            "need_v2": self.v2_requested,
            "has_auth": bool(self.auth_token),
            "has_cf": bool(self.cf_clearance),
            "text_models": len(self.text_models),
            "image_models": len(self.image_models),
            "next_actions": list(self.next_actions.keys()),
            "cookies": list(self.cookies.keys()),
        }


store = Store()

# ============================================================
# FastAPI
# ============================================================
app = FastAPI(title="arena2api", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.exception_handler(HTTPException)
async def openai_http_exception_handler(request: Request, exc: HTTPException):
    message = exc.detail if isinstance(exc.detail, str) else json.dumps(exc.detail)
    if exc.status_code == 401:
        error_type = "authentication_error"
        code = "invalid_api_key"
    elif exc.status_code == 429:
        error_type = "rate_limit_error"
        code = "rate_limit_exceeded"
    elif exc.status_code >= 500:
        error_type = "server_error"
        code = "upstream_error"
    else:
        error_type = "invalid_request_error"
        code = None
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": {
                "message": message,
                "type": error_type,
                "param": None,
                "code": code,
            }
        },
        headers=exc.headers,
    )

def verify_api_key(request: Request):
    """API key auth for OpenAI endpoints.

    If keys exist, require: Authorization: Bearer <key>
    Extension endpoints (/v1/extension/*) are exempt.
    """
    if not key_manager.has_keys():
        return

    auth_header = request.headers.get("authorization", "")
    if not auth_header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing API key. Use: Authorization: Bearer <your-key>")

    token = auth_header[7:]  # strip "Bearer "
    if not key_manager.validate(token):
        raise HTTPException(status_code=401, detail="Invalid API key")



# ============================================================
# 扩展端点
# ============================================================
@app.post("/v1/extension/push")
async def extension_push(request: Request):
    """接收扩展推送的 token、cookies、models"""
    try:
        data = await request.json()
    except Exception:
        raise HTTPException(400, "Invalid JSON")
    store.push(data)
    need = len([t for t in store.v3_tokens if time.time() - t["ts"] < 120]) < 3
    return {
        "status": "ok",
        "need_tokens": need,
        "need_v2": store.v2_requested,
        "v3_count": len(store.v3_tokens),
    }


@app.get("/v1/extension/status")
async def extension_status():
    return store.status()


# ============================================================
# OpenAI 兼容端点
# ============================================================
@app.get("/v1/models")
async def list_models(request: Request):
    """列出可用模型"""
    verify_api_key(request)
    all_models = {}
    all_models.update(store.text_models)
    all_models.update(store.image_models)
    data = []
    for name in sorted(all_models.keys()):
        data.append({
            "id": name,
            "object": "model",
            "created": 0,
            "owned_by": "arena.ai",
        })
    if not data:
        # 返回一个占位模型
        data.append({
            "id": "waiting-for-extension",
            "object": "model",
            "created": 0,
            "owned_by": "arena.ai",
        })
    return {"object": "list", "data": data}


def detect_client(request: Request) -> str:
    """检测客户端类型"""
    ua = request.headers.get("user-agent", "").lower()
    if "claude" in ua or "anthropic" in ua:
        return "claude"
    if "gemini" in ua or "google" in ua:
        return "gemini"
    if "codex" in ua:
        return "codex"
    if "opencode" in ua:
        return "opencode"
    # NewAPI/OneAPI 通常使用标准 OpenAI 格式
    return "openai"


def parse_arena_error(body: bytes) -> str:
    try:
        data = json.loads(body)
        if isinstance(data, dict):
            return str(data.get("error") or data.get("message") or "")
    except (json.JSONDecodeError, UnicodeDecodeError, TypeError):
        pass
    return body.decode("utf-8", errors="replace")[:500]


def needs_v2_challenge(status_code: int, body: bytes) -> bool:
    error = parse_arena_error(body).lower()
    return status_code in (403, 429) and error in {
        "prompt failed",
        "recaptcha validation failed",
        "recaptcha v2 verification required",
    }


async def wait_for_v2_retry_payload(payload: dict) -> Optional[dict]:
    store.request_v2_token()
    log.warning(
        "Arena requested V2 verification. Complete the challenge in the Arena tab."
    )
    token = await store.wait_for_v2_token(timeout=90)
    if not token:
        return None
    retry_payload = dict(payload)
    retry_payload["recaptchaV2Token"] = token
    retry_payload.pop("recaptchaV3Token", None)
    return retry_payload


@app.post("/v1/chat/completions")
async def chat_completions(request: Request):
    """OpenAI 兼容的聊天补全"""
    verify_api_key(request)
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(400, "Invalid JSON")

    client_type = detect_client(request)
    model_name = body.get("model", "")
    messages = body.get("messages", [])
    stream = body.get("stream", False)

    if not messages:
        raise HTTPException(400, "messages is required")

    # 检查扩展是否连接
    if not store.active:
        raise HTTPException(503, "Extension not connected. Please open arena.ai in Chrome with the extension installed.")

    # 解析模型
    model_id = store.text_models.get(model_name) or store.image_models.get(model_name)
    if not model_id:
        # 尝试模糊匹配
        for name, mid in {**store.text_models, **store.image_models}.items():
            if model_name.lower() in name.lower() or name.lower() in model_name.lower():
                model_id = mid
                model_name = name
                break
    if not model_id:
        available = list(store.text_models.keys()) + list(store.image_models.keys())
        raise HTTPException(404, f"Model '{model_name}' not found. Available: {available[:20]}")

    # ── Build the full prompt from messages ──
    # Arena.ai is a single-prompt interface. We flatten the OpenAI
    # multi-message format into one coherent prompt that preserves:
    #   1. System instructions (critical for coding agents)
    #   2. Full conversation history
    #   3. Tool call/result messages

    def _extract_text(content):
        """Extract text from string or multimodal content array."""
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = []
            for p in content:
                if isinstance(p, dict) and p.get("type") == "text":
                    parts.append(p.get("text", ""))
                elif isinstance(p, str):
                    parts.append(p)
            return "\n".join(parts)
        return str(content) if content else ""

    prompt_parts = []

    # Collect system messages first (always at the top)
    sys_texts = []
    for msg in messages:
        if msg.get("role") == "system":
            text = _extract_text(msg.get("content", ""))
            if text.strip():
                sys_texts.append(text)

    if sys_texts:
        prompt_parts.append("[SYSTEM INSTRUCTIONS]\n" + "\n\n".join(sys_texts) + "\n[END SYSTEM INSTRUCTIONS]")

    # Build conversation history (skip system — already handled above)
    conversation_msgs = [m for m in messages if m.get("role") != "system"]

    if len(conversation_msgs) == 1:
        # Single message — just send it directly
        prompt_parts.append(_extract_text(conversation_msgs[0].get("content", "")))
    elif conversation_msgs:
        # Multi-turn: format each message with role tags
        for msg in conversation_msgs:
            role = msg.get("role", "user")
            content = msg.get("content", "")
            text = _extract_text(content)

            # Handle tool calls (assistant requesting tool execution)
            if role == "assistant" and msg.get("tool_calls"):
                tool_lines = []
                for tc in msg["tool_calls"]:
                    fn = tc.get("function", {})
                    tool_lines.append(f"[Tool Call: {fn.get('name', 'unknown')}]\n{fn.get('arguments', '')}")
                if text:
                    tool_lines.insert(0, text)
                text = "\n".join(tool_lines)

            # Handle tool results
            if role == "tool":
                tool_name = msg.get("name", "tool")
                text = f"[Tool Result: {tool_name}]\n{text}"
                role = "tool_result"

            if text.strip():
                prompt_parts.append(f"[{role.upper()}]\n{text}")

    prompt = "\n\n".join(prompt_parts)

    log.debug(f"Built prompt: {len(prompt)} chars, {len(messages)} messages, {len(sys_texts)} system msgs")

    # 获取 reCAPTCHA token
    v3_token = store.pop_v3_token()
    v2_token = store.pop_v2_token() if not v3_token else None

    # Models may advertise both text and image output. Default those to chat;
    # only image-only models should force Arena's image modality.
    is_image = (
        model_name in store.image_models
        and model_name not in store.text_models
    )
    modality = "image" if is_image else "chat"

    # 构建 arena.ai 请求
    eval_id = uuid7()
    user_msg_id = uuid7()
    model_a_msg_id = uuid7()

    arena_payload = {
        "id": eval_id,
        "mode": "direct",
        "modelAId": model_id,
        "userMessageId": user_msg_id,
        "modelAMessageId": model_a_msg_id,
        "userMessage": {
            "content": prompt,
            "experimental_attachments": [],
            "metadata": {},
        },
        "modality": modality,
    }

    if v2_token:
        arena_payload["recaptchaV2Token"] = v2_token
        arena_payload["recaptchaV3Token"] = None
    elif v3_token:
        arena_payload["recaptchaV3Token"] = v3_token
    else:
        log.warning("No reCAPTCHA token available, sending without token")

    # 构建 headers
    headers = {
        "accept": "*/*",
        "content-type": "application/json",
        "origin": ARENA_BASE,
        "referer": f"{ARENA_BASE}/?mode=direct",
        "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "cookie": store.build_cookie_header(),
    }

    # 添加认证 header
    if store.auth_token:
        headers["authorization"] = f"Bearer {store.auth_token}"

    url = ARENA_CREATE_EVAL
    log.info(f"Sending to arena.ai: model={model_name}, eval_id={eval_id}, has_v3={bool(v3_token)}, has_v2={bool(v2_token)}, prompt_len={len(prompt)}")

    if stream:
        return StreamingResponse(
            stream_response(url, arena_payload, headers, model_name, eval_id, client_type),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )
    else:
        return await non_stream_response(url, arena_payload, headers, model_name, eval_id, client_type)


async def stream_response(url, payload, headers, model_name, eval_id, client_type="openai"):
    """流式响应生成器"""
    chat_id = f"chatcmpl-{eval_id}"
    created = int(time.time())

    try:
        async with httpx.AsyncClient(timeout=300, follow_redirects=True) as client:
            request_payload = payload
            for attempt in range(2):
                request = client.build_request(
                    "POST", url, json=request_payload, headers=headers
                )
                resp = await client.send(request, stream=True)
                if resp.status_code != 200:
                    body = await resp.aread()
                    await resp.aclose()
                    log.error(f"Arena API error: {resp.status_code} {body[:500]}")
                    if attempt == 0 and needs_v2_challenge(resp.status_code, body):
                        retry_payload = await wait_for_v2_retry_payload(payload)
                        if retry_payload:
                            request_payload = retry_payload
                            log.info("Retrying Arena request with V2 verification")
                            continue
                    error_chunk = {
                        "id": chat_id,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": model_name,
                        "choices": [{
                            "index": 0,
                            "delta": {},
                            "finish_reason": "stop",
                        }],
                        "error": {
                            "message": (
                                "Arena verification timed out. Complete the "
                                "challenge in the Arena tab and retry."
                                if needs_v2_challenge(resp.status_code, body)
                                else parse_arena_error(body)
                            ),
                            "type": (
                                "rate_limit_error"
                                if resp.status_code == 429
                                else "upstream_error"
                            ),
                            "code": (
                                "rate_limit_exceeded"
                                if resp.status_code == 429
                                else "upstream_error"
                            ),
                        },
                    }
                    yield f"data: {json.dumps(error_chunk)}\n\n"
                    yield "data: [DONE]\n\n"
                    return

                try:
                    async for line in resp.aiter_lines():
                        if not line.strip():
                            continue

                        content = None
                        reasoning = None
                        finish = None

                        if line.startswith("a0:"):
                            # 文本内容
                            try:
                                content = json.loads(line[3:])
                                if content == "hasArenaError":
                                    content = "[Arena Error]"
                                    finish = "stop"
                            except json.JSONDecodeError:
                                continue
                        elif line.startswith("ag:"):
                            # 推理内容
                            try:
                                reasoning = json.loads(line[3:])
                            except json.JSONDecodeError:
                                continue
                        elif line.startswith("ad:"):
                            # 完成
                            finish = "stop"
                            try:
                                data = json.loads(line[3:])
                                if data.get("finishReason"):
                                    finish = data["finishReason"]
                            except json.JSONDecodeError:
                                pass
                        elif line.startswith("a2:"):
                            # heartbeat 或图片
                            if "heartbeat" in line:
                                continue
                            try:
                                data = json.loads(line[3:])
                                images = [img.get("image") for img in data if img.get("image")]
                                if images:
                                    content = "\n".join(f"![image]({url})" for url in images)
                            except json.JSONDecodeError:
                                continue
                        elif line.startswith("a3:"):
                            # 错误
                            try:
                                content = f"[Error: {json.loads(line[3:])}]"
                            except:
                                content = f"[Error: {line[3:]}]"
                                finish = "stop"
                        else:
                            continue

                        if content is not None:
                            chunk = {
                                "id": chat_id,
                                "object": "chat.completion.chunk",
                                "created": created,
                                "model": model_name,
                                "choices": [{
                                    "index": 0,
                                    "delta": {"content": content},
                                    "finish_reason": None,
                                }],
                            }
                            # Claude/Anthropic 格式兼容
                            if client_type == "claude":
                                chunk["type"] = "content_block_delta"
                            yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"

                        if reasoning is not None:
                            chunk = {
                                "id": chat_id,
                                "object": "chat.completion.chunk",
                                "created": created,
                                "model": model_name,
                                "choices": [{
                                    "index": 0,
                                    "delta": {"reasoning_content": reasoning},
                                    "finish_reason": None,
                                }],
                            }
                            yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"

                        if finish:
                            chunk = {
                                "id": chat_id,
                                "object": "chat.completion.chunk",
                                "created": created,
                                "model": model_name,
                                "choices": [{
                                    "index": 0,
                                    "delta": {},
                                    "finish_reason": finish if finish != "stop" else "stop",
                                }],
                            }
                            yield f"data: {json.dumps(chunk)}\n\n"
                            yield "data: [DONE]\n\n"
                            return
                finally:
                    await resp.aclose()
                return

    except Exception as e:
        log.error(f"Stream error: {e}")
        error_chunk = {
            "id": chat_id,
            "object": "chat.completion.chunk",
            "created": created,
            "model": model_name,
            "choices": [{
                "index": 0,
                "delta": {"content": f"[Stream Error: {e}]"},
                "finish_reason": "stop",
            }],
        }
        yield f"data: {json.dumps(error_chunk)}\n\n"
        yield "data: [DONE]\n\n"


async def non_stream_response(url, payload, headers, model_name, eval_id, client_type="openai"):
    """非流式响应"""
    content_parts = []
    reasoning_parts = []
    finish_reason = "stop"
    usage = {}

    try:
        async with httpx.AsyncClient(timeout=300, follow_redirects=True) as client:
            request_payload = payload
            resp = None
            for attempt in range(2):
                request = client.build_request(
                    "POST", url, json=request_payload, headers=headers
                )
                resp = await client.send(request, stream=True)
                if resp.status_code != 200:
                    body = await resp.aread()
                    await resp.aclose()
                    log.error(f"Arena API error: {resp.status_code} {body[:500]}")
                    if attempt == 0 and needs_v2_challenge(resp.status_code, body):
                        retry_payload = await wait_for_v2_retry_payload(payload)
                        if retry_payload:
                            request_payload = retry_payload
                            log.info("Retrying Arena request with V2 verification")
                            continue
                        raise HTTPException(
                            429,
                            "Arena verification timed out. Complete the "
                            "challenge in the Arena tab and retry.",
                        )
                    raise HTTPException(
                        resp.status_code,
                        f"Arena API error: {parse_arena_error(body)}",
                    )
                break

            try:
                async for line in resp.aiter_lines():
                    if not line.strip():
                        continue
                    if line.startswith("a0:"):
                        try:
                            text = json.loads(line[3:])
                            if isinstance(text, str) and text != "hasArenaError":
                                content_parts.append(text)
                        except json.JSONDecodeError:
                            pass
                    elif line.startswith("ag:"):
                        try:
                            text = json.loads(line[3:])
                            if isinstance(text, str):
                                reasoning_parts.append(text)
                        except json.JSONDecodeError:
                            pass
                    elif line.startswith("ad:"):
                        try:
                            data = json.loads(line[3:])
                            if data.get("finishReason"):
                                finish_reason = data["finishReason"]
                            if data.get("usage"):
                                usage = data["usage"]
                        except json.JSONDecodeError:
                            pass
                    elif line.startswith("a2:"):
                        if "heartbeat" in line:
                            continue
                        try:
                            data = json.loads(line[3:])
                            images = [img.get("image") for img in data if img.get("image")]
                            for img_url in images:
                                content_parts.append(f"![image]({img_url})")
                        except json.JSONDecodeError:
                            pass
                    elif line.startswith("a3:"):
                        try:
                            content_parts.append(f"[Error: {json.loads(line[3:])}]")
                        except:
                            content_parts.append(f"[Error: {line[3:]}]")
            finally:
                await resp.aclose()

    except HTTPException:
        raise
    except Exception as e:
        log.error(f"Non-stream error: {e}")
        raise HTTPException(500, str(e))

    full_content = "".join(content_parts)
    full_reasoning = "".join(reasoning_parts)

    message = {"role": "assistant", "content": full_content}
    if full_reasoning:
        message["reasoning_content"] = full_reasoning

    response = {
        "id": f"chatcmpl-{eval_id}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model_name,
        "choices": [{
            "index": 0,
            "message": message,
            "finish_reason": finish_reason,
        }],
        "usage": usage or {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        },
    }

    # Claude 格式兼容
    if client_type == "claude":
        response["type"] = "message"
        response["role"] = "assistant"
        response["content"] = [{"type": "text", "text": full_content}]

    return response


# ============================================================
# API Key Management Endpoints
# ============================================================
@app.get("/v1/api-keys")
async def list_api_keys():
    """List all configured API keys (masked)."""
    return {"keys": key_manager.list_keys()}


@app.post("/v1/api-keys/generate")
async def generate_api_key(request: Request):
    """Generate a new random API key."""
    try:
        body = await request.json()
    except Exception:
        body = {}
    name = body.get("name", "")
    key = key_manager.generate_key(name)
    return {"key": key, "message": "API key generated. Save it — it won't be shown again in full."}


@app.post("/v1/api-keys/add")
async def add_custom_api_key(request: Request):
    """Add a custom user-supplied API key."""
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(400, "Invalid JSON")
    key = body.get("key", "").strip()
    name = body.get("name", "custom")
    if not key:
        raise HTTPException(400, "'key' field is required")
    if len(key) < 8:
        raise HTTPException(400, "API key must be at least 8 characters")
    if key_manager.add_key(key, name):
        return {"message": "API key added successfully"}
    raise HTTPException(409, "API key already exists")


@app.delete("/v1/api-keys")
async def delete_api_key(request: Request):
    """Delete an API key."""
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(400, "Invalid JSON")
    key = body.get("key", "").strip()
    if not key:
        raise HTTPException(400, "'key' field is required")
    if key_manager.delete_key(key):
        return {"message": "API key deleted"}
    raise HTTPException(404, "Key not found or cannot be deleted (env-var keys are read-only)")


# ============================================================
# 健康检查
# ============================================================
@app.get("/health")
@app.get("/")
async def health():
    return {
        "status": "ok",
        "version": "1.1.0",
        "extension": store.status(),
        "api_key_required": key_manager.has_keys(),
    }


# ============================================================
# 启动
# ============================================================
if __name__ == "__main__":
    # Ensure a default API key exists
    default_key = key_manager.ensure_default()
    log.info(f"Starting arena2api on port {PORT}")
    log.info(f"OpenAI API: http://localhost:{PORT}/v1")
    log.info(f"")
    log.info(f"╔══════════════════════════════════════════════════════════╗")
    log.info(f"║  🔑  API Key: {default_key}")
    log.info(f"╚══════════════════════════════════════════════════════════╝")
    log.info(f"")
    log.info(f"Use this in your AI agent config:")
    log.info(f"  Base URL: http://localhost:{PORT}/v1")
    log.info(f"  API Key:  {default_key}")
    log.info(f"")
    log.info("Waiting for Chrome extension to connect...")
    uvicorn.run(app, host="0.0.0.0", port=PORT, log_level="info")

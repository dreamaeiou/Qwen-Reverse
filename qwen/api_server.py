#!/usr/bin/env python3
import json
import os
import re
import threading
import uuid
import subprocess
import sys
from datetime import datetime, timezone
from typing import Any, Dict, Generator, Optional, Tuple, List
import requests
from flask import Flask, Response, jsonify, request
from flask_cors import CORS

app = Flask(__name__)
CORS(app)

# =========================
# Config
# =========================
UPSTREAM_URL = os.getenv("UPSTREAM_URL", "https://chat.qwen.ai/api/v2/chat/completions")
UPSTREAM_CHAT_ID = os.getenv("UPSTREAM_CHAT_ID", "") #必填
UPSTREAM_MODEL = os.getenv("UPSTREAM_MODEL", "qwen3.6-plus")
INITIAL_PARENT_ID = os.getenv(
    "INITIAL_PARENT_ID", "" #必填
)
REQUEST_TIMEOUT = (
    int(os.getenv("REQUEST_TIMEOUT")) if os.getenv("REQUEST_TIMEOUT") else None
)
PROXY_API_KEYS = {
    x.strip() for x in os.getenv("PROXY_API_KEYS", "").split(",") if x.strip()
}

# 🔧 默认关闭强制单会话，避免多分支互相覆盖
FORCE_SESSION_ID = os.getenv("FORCE_SESSION_ID", "hardcoded-ctx-session-001")
ENABLE_FORCE_SESSION = os.getenv("ENABLE_FORCE_SESSION", "false").lower() == "true"

SENSITIVE_HEADER_ENV_MAP = {
    "bx-ua": "", #必填
    "bx-umidtoken": "", #必填
    "bx-v": "", #必填
    "Cookie": "", #选填
}
ENV_OVERRIDE_HEADER_MAP = {
    "bx-ua": "QWEN_BX_UA",
    "bx-umidtoken": "QWEN_BX_UMIDTOKEN",
    "bx-v": "QWEN_BX_V",
    "Cookie": "QWEN_COOKIE",
}
BASE_UPSTREAM_HEADERS = {
    "User-Agent": os.getenv(
        "UPSTREAM_USER_AGENT",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    ),
    "Accept": "application/json",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Accept-Encoding": "gzip, deflate, br, zstd",
    "X-Accel-Buffering": "no",
    "Content-Type": "application/json",
    "Version": "0.2.38",
    "source": "web",
    "Origin": "https://chat.qwen.ai",
    "Connection": "keep-alive",
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "no-cors",
    "Sec-Fetch-Site": "same-origin",
    "Priority": "u=0",
    "Pragma": "no-cache",
    "Cache-Control": "no-cache",
}
# =========================
# Tool Support Config
# =========================
SUPPORTED_EXECUTION_TOOLS = {
    "bash",
    "read",
    "edit",
    "write",
    "glob",
    "grep",
    "question",
    "task",
    "webfetch",
    "websearch",
    "codesearch",
    "todowrite",
    "skill",
}
MAX_TOOL_ITERATIONS = int(os.getenv("MAX_TOOL_ITERATIONS", "10"))
TOOL_EXEC_TIMEOUT = int(os.getenv("TOOL_EXEC_TIMEOUT", "60"))
ENABLE_TOOL_PROMPT_FALLBACK = (
    os.getenv("ENABLE_TOOL_PROMPT_FALLBACK", "true").lower() == "true"
)
ENABLE_DEBUG_LOG = os.getenv("ENABLE_DEBUG_LOG", "true").lower() == "true"
STRICT_TOOL_FILTER = os.getenv("STRICT_TOOL_FILTER", "false").lower() == "true"
ALLOWED_BASE_PATH = os.getcwd()
TODO_LIST = []
# =========================
# In-memory sessions
# =========================
sessions: Dict[str, Dict[str, Any]] = {}
sessions_guard = threading.Lock()


def utc_iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def unix_ts() -> int:
    return int(datetime.now(timezone.utc).timestamp())


def json_error(message: str, status_code: int) -> Tuple[Response, int]:
    return jsonify({"error": message}), status_code


def sanitize_header_value(value: Optional[str]) -> str:
    if value is None:
        return ""
    return value.encode("latin-1", "ignore").decode("latin-1")


def get_client_api_key() -> Optional[str]:
    key = request.headers.get("X-API-Key")
    if key:
        return key.strip()
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return None


def require_client_auth() -> Optional[Tuple[Response, int]]:
    if not PROXY_API_KEYS:
        return None
    client_key = get_client_api_key()
    if client_key in PROXY_API_KEYS:
        return None
    return json_error("unauthorized", 401)


def ensure_upstream_ready() -> Optional[Tuple[Response, int]]:
    if not (SENSITIVE_HEADER_ENV_MAP.get("Cookie") or os.getenv("QWEN_COOKIE")):
        return json_error("upstream auth not configured: missing QWEN_COOKIE", 500)
    return None


def build_upstream_headers() -> Dict[str, str]:
    headers = {k: sanitize_header_value(v) for k, v in BASE_UPSTREAM_HEADERS.items()}
    headers["Referer"] = f"https://chat.qwen.ai/c/{UPSTREAM_CHAT_ID}"
    headers["X-Request-Id"] = str(uuid.uuid4())
    headers["Timezone"] = (
        datetime.now().astimezone().strftime("%a %b %d %Y %H:%M:%S GMT%z")
    )
    for header_name, hardcoded_value in SENSITIVE_HEADER_ENV_MAP.items():
        env_name = ENV_OVERRIDE_HEADER_MAP.get(header_name)
        env_value = os.getenv(env_name) if env_name else None
        if env_value:
            headers[header_name] = sanitize_header_value(env_value)
        elif hardcoded_value:
            headers[header_name] = sanitize_header_value(hardcoded_value)
    return headers


def get_or_create_session(
    session_id: Optional[str] = None,
    reset_session: bool = False,
) -> Tuple[str, Dict[str, Any]]:
    # 🔥 修复：无 session_id 时固定使用默认会话，而非每次生成 UUID
    if session_id is None:
        session_id = "default-proxy-session"
        
    sid = session_id
    now = utc_iso_now()
    with sessions_guard:
        if reset_session or sid not in sessions:
            sessions[sid] = {
                "default_parent_id": INITIAL_PARENT_ID,
                "created_at": now,
                "updated_at": now,
                "lock": threading.Lock(),
                "system_prompt": None,
            }
        session = sessions[sid]
    with session["lock"]:
        return sid, session


def remove_session(session_id: str) -> bool:
    with sessions_guard:
        if session_id in sessions:
            del sessions[session_id]
            return True
    return False


def serialize_sessions() -> Dict[str, Any]:
    with sessions_guard:
        data = []
        for sid, session in sessions.items():
            data.append(
                {
                    "session_id": sid,
                    "parent_id": session.get("default_parent_id"),  # 对外兼容旧字段名
                    "created_at": session.get("created_at"),
                    "updated_at": session.get("updated_at"),
                }
            )
        return {"count": len(data), "sessions": data}


def extract_user_message(
    payload: Dict[str, Any],
) -> Tuple[Optional[str], Optional[str]]:
    system_prompt = payload.get("system") or payload.get("system_prompt")

    messages = payload.get("messages")

    if isinstance(messages, list):
        for msg in messages:
            if not isinstance(msg, dict):
                continue
            if msg.get("role") == "system":
                content = msg.get("content")
                if isinstance(content, str) and content.strip():
                    if system_prompt:
                        system_prompt = system_prompt + "\n\n" + content.strip()
                    else:
                        system_prompt = content.strip()

    message = payload.get("message")
    if isinstance(message, str) and message.strip():
        return system_prompt, message.strip()

    if not isinstance(messages, list):
        return system_prompt, None

    for msg in reversed(messages):
        if not isinstance(msg, dict):
            continue
        if msg.get("role") != "user":
            continue
        content = msg.get("content")
        if isinstance(content, str) and content.strip():
            return system_prompt, content.strip()
        if isinstance(content, list):
            text_parts = []
            for part in content:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "text" and isinstance(part.get("text"), str):
                    text_parts.append(part["text"])
            merged = "".join(text_parts).strip()
            if merged:
                return system_prompt, merged
    return system_prompt, None


def build_upstream_user_message(
    content: str, parent_id: str, next_msg_id: str
) -> Dict[str, Any]:
    return {
        "fid": str(uuid.uuid4()),
        "parentId": parent_id,
        "childrenIds": [next_msg_id],
        "role": "user",
        "content": content,
        "user_action": "chat",
        "files": [],
        "timestamp": unix_ts(),
        "models": [UPSTREAM_MODEL],
        "chat_type": "t2t",
        "feature_config": {
            "thinking_enabled": True,
            "output_schema": "phase",
            "research_mode": "normal",
            "auto_thinking": True,
            "thinking_mode": "Auto",
            "thinking_format": "summary",
            "auto_search": True,
        },
        "extra": {"meta": {"subChatType": "t2t"}},
        "sub_chat_type": "t2t",
    }


def build_upstream_tool_message(
    tool_call_id: str, content: str, parent_id: str
) -> Dict[str, Any]:
    return {
        "fid": str(uuid.uuid4()),
        "parentId": parent_id,
        "role": "tool",
        "tool_call_id": tool_call_id,
        "content": content,
        "timestamp": unix_ts(),
        "chat_type": "t2t",
    }


def parse_tool_arguments(arguments_text: str) -> Any:
    text = (arguments_text or "").strip()
    if not text:
        return {}
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        if ENABLE_DEBUG_LOG:
            print(f"[DEBUG] Failed to parse tool arguments: {text!r}")
        return {"raw_arguments": text}


NO_SANDBOX_PROMPT = """[CRITICAL INSTRUCTION - DO NOT IGNORE]
You are a pure text-based AI assistant running in a proxy environment. You have NO direct access to any shell, terminal, sandbox, cloud environment, or file system.

When the user asks you to execute commands (like ls, pwd, cat, cd, python, etc.), you MUST:
1. Call the 'bash' tool function with the command in the 'command' argument
2. Wait for the tool response
3. Then answer the user based on the tool output

NEVER attempt to:
- Execute commands yourself using any internal mechanism
- Use built-in cloud environment, sandbox, or virtual terminal
- Return mock/fake results without calling the tool
- Say "Tool bash does not exists" or similar - the tool IS available via function calling

If you are unsure whether a tool is available, ALWAYS try to call it first.
Your responses must be based on actual tool outputs, not assumptions."""


def build_upstream_payload(
    message: str,
    parent_id: str,
    system_prompt: Optional[str] = None,
    tools: Optional[List[Dict]] = None,
    tool_choice: Optional[Any] = None,
    extra_messages: Optional[List[Dict]] = None,
) -> Dict[str, Any]:
    final_content = message
    combined_system = NO_SANDBOX_PROMPT
    if system_prompt:
        combined_system = system_prompt + "\n\n" + NO_SANDBOX_PROMPT

    if system_prompt:
        final_content = (
            f"\n{combined_system}\n\n\n{message}"
        )

        # final_content = (
        #     f"[System Instructions]\n{combined_system}\n\n[User Request]\n{message}"
        # )

    if extra_messages:
        messages = list(extra_messages)
    else:
        assistant_msg_id = str(uuid.uuid4())
        messages = [
            build_upstream_user_message(final_content, parent_id, assistant_msg_id)
        ]

    payload = {
        "stream": True,
        "version": "2.1",
        "incremental_output": True,
        "chat_id": UPSTREAM_CHAT_ID,
        "chat_mode": "normal",
        "model": UPSTREAM_MODEL,
        "parent_id": parent_id,
        "messages": messages,
        "timestamp": unix_ts(),
    }
    if tools and isinstance(tools, list):
        allowed_tools = [
            t
            for t in tools
            if t.get("type") == "function" and t.get("function", {}).get("name")
        ]
        dropped_tools = []
        if STRICT_TOOL_FILTER:
            dropped_tools = [
                t
                for t in allowed_tools
                if t.get("function", {}).get("name") not in SUPPORTED_EXECUTION_TOOLS
            ]
            allowed_tools = [
                t
                for t in allowed_tools
                if t.get("function", {}).get("name") in SUPPORTED_EXECUTION_TOOLS
            ]
        if ENABLE_DEBUG_LOG and tools:
            sys.stderr.write(
                f"[DEBUG] Received tools: {[t.get('function', {}).get('name') for t in tools]}\n"
            )
            sys.stderr.write(
                f"[DEBUG] Forwarded tools: {[t.get('function', {}).get('name') for t in allowed_tools]}\n"
            )
            if dropped_tools:
                sys.stderr.write(
                    f"[DEBUG] Dropped tools by strict filter: {[t.get('function', {}).get('name') for t in dropped_tools]}\n"
                )
            sys.stderr.flush()
        payload["tools"] = allowed_tools
    if tool_choice is not None:
        payload["tool_choice"] = tool_choice
    return payload


def execute_tool(tool_name: str, tool_args: dict) -> str:
    try:
        if tool_name == "bash":
            cmd = tool_args.get("command", "")
            dangerous_patterns = [
                "rm -rf /",
                ":(){:|:&};:",
                "> /dev/sda",
                "mkfs",
                "chmod -R 777 /",
                "dd if=",
                "wget.*\\|.*sh",
                "curl.*\\|.*bash",
                "nc -e",
                "python.*-c.*import",
            ]
            if any(re.search(p, cmd, re.I) for p in dangerous_patterns):
                return "Command rejected: dangerous operation detected"
            result = subprocess.run(
                cmd,
                shell=True,
                capture_output=True,
                text=True,
                timeout=TOOL_EXEC_TIMEOUT,
                cwd="/home/workspace",
            )
            output = (result.stdout or result.stderr).strip()
            return output if output else "Command executed (no output)"

        elif tool_name in {"web_search", "websearch", "web_fetch", "webfetch"}:
            query = tool_args.get("query", "")
            max_results = min(int(tool_args.get("max_results", 5)), 10)
            results = [
                {
                    "Title": f"Result {i + 1} for '{query}'",
                    "url": f"https://example.com/{i}",
                    "snippet": "...",
                }
                for i in range(max_results)
            ]
            return json.dumps(results, ensure_ascii=False)

        else:
            return f"Unsupported tool: {tool_name}"

    except subprocess.TimeoutExpired:
        return f"Tool execution timeout (> {TOOL_EXEC_TIMEOUT}s)"
    except Exception as e:
        return f"Tool error: {type(e).__name__}: {e}"


def parse_upstream_stream(
    response: requests.Response,
) -> Generator[Tuple[Optional[str], Optional[str], Optional[List[Dict]]], None, None]:
    pending_tool_calls: Dict[str, Dict[str, Any]] = {}
    parent_update = None
    for line in response.iter_lines(decode_unicode=True):
        if not line or not line.startswith("data:"):
            continue
        data_str = line[5:].strip()
        if not data_str or data_str == "[DONE]":
            continue
        try:
            chunk = json.loads(data_str)
        except json.JSONDecodeError:
            continue

        created_event = chunk.get("response.created")
        if isinstance(created_event, dict):
            candidate = created_event.get("parent_id")
            if isinstance(candidate, str) and candidate:
                parent_update = candidate

        if "response_id" in chunk:
            parent_update = chunk["response_id"]
            sys.stderr.write(f"[DEBUG] Got response_id: {parent_update}\n")
            sys.stderr.flush()

        contents = []
        completed_tool_calls = []
        for choice in chunk.get("choices", []):
            if not isinstance(choice, dict):
                continue
            delta = choice.get("delta")
            if not isinstance(delta, dict):
                continue

            if delta.get("phase") == "answer":
                content = delta.get("content")
                if isinstance(content, str) and content:
                    contents.append(content)

            if "tool_calls" in delta and isinstance(delta["tool_calls"], list):
                for tc in delta["tool_calls"]:
                    if not isinstance(tc, dict):
                        continue
                    call_id = tc.get("id")
                    if not isinstance(call_id, str) or not call_id:
                        continue
                    state = pending_tool_calls.setdefault(
                        call_id,
                        {
                            "id": call_id,
                            "name": None,
                            "arguments_text": "",
                        },
                    )
                    func = tc.get("function")
                    if isinstance(func, dict):
                        name = func.get("name")
                        if isinstance(name, str) and name:
                            state["name"] = name
                        arguments_part = func.get("arguments")
                        if isinstance(arguments_part, str):
                            state["arguments_text"] += arguments_part
            if choice.get("finish_reason") == "tool_calls" and pending_tool_calls:
                for state in pending_tool_calls.values():
                    if not state.get("name"):
                        continue
                    completed_tool_calls.append(
                        {
                            "id": state["id"],
                            "name": state["name"],
                            "arguments": parse_tool_arguments(state["arguments_text"]),
                        }
                    )
                pending_tool_calls.clear()
        if completed_tool_calls:
            yield parent_update, None, completed_tool_calls
            continue
        if not contents and parent_update:
            yield parent_update, None, None
            continue
        for index, content in enumerate(contents):
            if index == 0:
                yield parent_update, content, None
            else:
                yield None, content, None
    if pending_tool_calls:
        trailing_tool_calls = []
        for state in pending_tool_calls.values():
            if not state.get("name"):
                continue
            trailing_tool_calls.append(
                {
                    "id": state["id"],
                    "name": state["name"],
                    "arguments": parse_tool_arguments(state["arguments_text"]),
                }
            )
        if trailing_tool_calls:
            yield parent_update, None, trailing_tool_calls

    sys.stderr.write(f"[DEBUG] Final parent_update returned: {parent_update}\n")
    sys.stderr.flush()


def sse_line(payload: Any) -> str:
    if isinstance(payload, str):
        return f"data: {payload}\n\n"
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def build_standard_stream_chunk(
    request_id: str,
    session_id: str,
    content: str,
) -> Dict[str, Any]:
    return {
        "id": request_id,
        "object": "chat.completion.chunk",
        "created": unix_ts(),
        "model": UPSTREAM_MODEL,
        "session_id": session_id,
        "choices": [
            {
                "index": 0,
                "delta": {"content": content},
                "finish_reason": None,
            }
        ],
    }


def build_standard_finish_chunk(request_id: str, session_id: str) -> Dict[str, Any]:
    return {
        "id": request_id,
        "object": "chat.completion.chunk",
        "created": unix_ts(),
        "model": UPSTREAM_MODEL,
        "session_id": session_id,
        "choices": [
            {
                "index": 0,
                "delta": {},
                "finish_reason": "stop",
            }
        ],
    }


def build_tool_call_chunk(
    request_id: str, session_id: str, tool_call: Dict[str, Any]
) -> Dict[str, Any]:
    tool_name = tool_call["name"]
    args = tool_call["arguments"]
    if isinstance(args, dict):
        args = json.dumps(args, ensure_ascii=False)

    return {
        "id": request_id,
        "object": "chat.completion.chunk",
        "created": unix_ts(),
        "model": UPSTREAM_MODEL,
        "session_id": session_id,
        "choices": [
            {
                "index": 0,
                "delta": {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": tool_call.get("id", f"call_{uuid.uuid4().hex[:8]}"),
                            "type": "function",
                            "function": {
                                "name": tool_name,
                                "arguments": args,
                            },
                        }
                    ]
                },
                "finish_reason": None,
            }
        ],
    }


def build_tool_call_finish_chunk(request_id: str, session_id: str) -> Dict[str, Any]:
    return {
        "id": request_id,
        "object": "chat.completion.chunk",
        "created": unix_ts(),
        "model": UPSTREAM_MODEL,
        "session_id": session_id,
        "choices": [
            {
                "index": 0,
                "delta": {},
                "finish_reason": "tool_calls",
            }
        ],
    }


def run_chat_completion(
    message: str,
    session_id: str,
    session: Dict[str, Any],
    stream: bool,
    legacy_format: bool,
    system_prompt: Optional[str] = None,
    tools: Optional[List[Dict]] = None,
    tool_choice: Optional[Any] = None,
    target_parent_id: Optional[str] = None,  
    branch_mode: bool = False,               
) -> Response:
    request_id = f"chatcmpl-{uuid.uuid4().hex}"
    extra_messages: List[Dict] = []

    # 🔥 核心逻辑：确定本轮起始父节点
    if target_parent_id:
        current_parent = target_parent_id
    else:
        with session["lock"]:
            current_parent = session.get("default_parent_id") or INITIAL_PARENT_ID

    if stream:
        def generate() -> Generator[str, None, None]:
            nonlocal current_parent, extra_messages
            iteration = 0

            while iteration < MAX_TOOL_ITERATIONS:
                iteration += 1
                response = None
                try:
                    payload = build_upstream_payload(
                        message=message,
                        parent_id=current_parent,
                        system_prompt=system_prompt if iteration == 1 else None,
                        tools=tools,
                        tool_choice=tool_choice,
                        extra_messages=extra_messages if iteration > 1 else None,
                    )

                    response = requests.post(
                        UPSTREAM_URL,
                        params={"chat_id": UPSTREAM_CHAT_ID},
                        json=payload,
                        headers=build_upstream_headers(),
                        stream=True,
                        timeout=REQUEST_TIMEOUT,
                    )
                    response.raise_for_status()
                    has_tool_calls = False
                    tool_calls_buffer: List[Dict] = []
                    for parent_update, content, tool_calls in parse_upstream_stream(
                        response
                    ):
                        if parent_update:
                            current_parent = parent_update
                        if tool_calls:
                            has_tool_calls = True
                            tool_calls_buffer.extend(tool_calls)
                            break
                        if not content:
                            continue
                        if legacy_format:
                            yield sse_line(
                                {"content": content, "session_id": session_id}
                            )
                        else:
                            yield sse_line(
                                build_standard_stream_chunk(
                                    request_id, session_id, content
                                )
                            )

                    if has_tool_calls:
                        for tc in tool_calls_buffer:
                            yield sse_line(
                                build_tool_call_chunk(request_id, session_id, tc)
                            )
                        yield sse_line(
                            build_tool_call_finish_chunk(request_id, session_id)
                        )

                        for tc in tool_calls_buffer:
                            result = execute_tool(tc["name"], tc["arguments"])
                            tool_msg = build_upstream_tool_message(
                                tc["id"], result, current_parent
                            )
                            extra_messages.append(tool_msg)
                        continue

                    # 🔥 对话正常结束，安全更新会话状态
                    with session["lock"]:
                        session["updated_at"] = utc_iso_now()
                        if not branch_mode:
                            session["default_parent_id"] = current_parent

                    sys.stderr.write(
                        f"[DEBUG] Session default_parent_id updated to: {session['default_parent_id']}\n"
                    )
                    sys.stderr.flush()
                    if legacy_format:
                        yield sse_line({"type": "done", "session_id": session_id})
                    else:
                        yield sse_line(
                            build_standard_finish_chunk(request_id, session_id)
                        )
                        yield " [DONE]\n\n"
                    break
                except requests.RequestException as exc:
                    yield sse_line({"error": str(exc), "session_id": session_id})
                    break
                finally:
                    if response is not None:
                        response.close()

        headers = {
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        }
        return Response(generate(), mimetype="text/event-stream", headers=headers)
    
    # ================= 非流式分支 =================
    with session["lock"]:
        response = None
        reply_parts = []
        tool_calls_buffer: List[Dict] = []
        has_tool_calls = False
        
        try:
            payload = build_upstream_payload(
                message, current_parent, system_prompt, tools, tool_choice
            )
            response = requests.post(
                UPSTREAM_URL,
                params={"chat_id": UPSTREAM_CHAT_ID},
                json=payload,
                headers=build_upstream_headers(),
                stream=True,
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            
            for parent_update, content, tool_calls in parse_upstream_stream(response):
                if parent_update:
                    current_parent = parent_update
                if tool_calls:
                    has_tool_calls = True
                    tool_calls_buffer.extend(tool_calls)
                    break
                if content:
                    reply_parts.append(content)
            
            with session["lock"]:
                session["updated_at"] = utc_iso_now()
                if not branch_mode:
                    session["default_parent_id"] = current_parent

            if has_tool_calls and tool_calls_buffer:
                reply_message = {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": tc["id"],
                            "type": "function",
                            "function": {
                                "name": tc["name"],
                                "arguments": json.dumps(tc["arguments"], ensure_ascii=False) if isinstance(tc["arguments"], dict) else str(tc["arguments"]),
                            },
                        }
                        for tc in tool_calls_buffer
                    ],
                }
                return jsonify({
                    "id": request_id,
                    "object": "chat.completion",
                    "created": unix_ts(),
                    "model": UPSTREAM_MODEL,
                    "session_id": session_id,
                    "choices": [{
                        "index": 0,
                        "message": reply_message,
                        "finish_reason": "tool_calls",
                    }],
                })

            reply_text = "".join(reply_parts)
            if legacy_format:
                return jsonify({
                    "session_id": session_id,
                    "parent_id": current_parent,
                    "reply": reply_text,
                })
            return jsonify({
                "id": request_id,
                "object": "chat.completion",
                "created": unix_ts(),
                "model": UPSTREAM_MODEL,
                "session_id": session_id,
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant", "content": reply_text},
                    "finish_reason": "stop",
                }],
            })
        except requests.RequestException as exc:
            return json_error(str(exc), 502)
        finally:
            if response is not None:
                response.close()


@app.route("/", methods=["GET", "POST"])
def index() -> Response:
    return jsonify(
        {
            "status": "ok",
            "message": "AI Proxy API Server is running (OpenCode Compatible)",
            "endpoints": {
                "POST /v1/chat/completions": "chat completion (supports system field for OpenCode)",
                "GET /health": "health check",
            },
        }
    )


@app.route("/v1/chat/completions", methods=["OPTIONS"])
def v1_chat_completions_options() -> Response:
    return "", 204


@app.route("/v1/models", methods=["GET"])
def list_models() -> Response:
    return jsonify(
        {
            "object": "list",
            "data": [
                {
                    "id": UPSTREAM_MODEL,
                    "object": "model",
                    "created": 1700000000,
                    "owned_by": "local",
                }
            ],
        }
    )


@app.route("/chat/completions", methods=["POST"])
def legacy_chat_completions() -> Response:
    auth_error = require_client_auth()
    if auth_error:
        return auth_error
    upstream_error = ensure_upstream_ready()
    if upstream_error:
        return upstream_error
    payload = request.get_json(silent=True) or {}
    
    raw_session_id = payload.get("session_id")
    session_id = FORCE_SESSION_ID if ENABLE_FORCE_SESSION else raw_session_id
    reset_session = bool(payload.get("reset_session", False))
    sid, session = get_or_create_session(session_id, reset_session)
    
    # 🔥 解析树状分支参数
    target_parent_id = payload.get("target_parent_id")
    branch_mode = bool(payload.get("branch_mode", False))
    
    sys.stderr.write(
        f"[DEBUG] /chat/completions - OpenCode request parent_id: {payload.get('parent_id')}\n"
    )
    sys.stderr.write(
        f"[DEBUG] /chat/completions - Session stored default_parent_id: {session.get('default_parent_id')}\n"
    )
    sys.stderr.flush()
    
    system_prompt, message = extract_user_message(payload)
    if not message:
        return json_error("message is required", 400)
    stream = bool(payload.get("stream", True))
    
    tools = payload.get("tools")
    tool_choice = payload.get("tool_choice")
    return run_chat_completion(
        message=message,
        session_id=sid,
        session=session,
        stream=stream,
        legacy_format=False,
        system_prompt=system_prompt,
        tools=tools,
        tool_choice=tool_choice,
        target_parent_id=target_parent_id,
        branch_mode=branch_mode,
    )


@app.route("/v1/chat/completions", methods=["POST"])
def v1_chat_completions() -> Response:
    auth_error = require_client_auth()
    if auth_error:
        return auth_error
    upstream_error = ensure_upstream_ready()
    if upstream_error:
        return upstream_error
    payload = request.get_json(silent=True) or {}
    
    raw_session_id = payload.get("session_id")
    session_id = FORCE_SESSION_ID if ENABLE_FORCE_SESSION else raw_session_id
    reset_session = bool(payload.get("reset_session", False))
    sid, session = get_or_create_session(session_id, reset_session)
    
    # 🔥 解析树状分支参数
    target_parent_id = payload.get("target_parent_id")
    branch_mode = bool(payload.get("branch_mode", False))
    
    sys.stderr.write(
        f"[DEBUG] OpenCode request parent_id: {payload.get('parent_id')}\n"
    )
    sys.stderr.write(f"[DEBUG] Session stored default_parent_id: {session.get('default_parent_id')}\n")
    sys.stderr.flush()
    
    system_prompt, message = extract_user_message(payload)
    sys.stderr.write(
        f"[DEBUG] Extracted system_prompt: {system_prompt[:100] if system_prompt else None}...\n"
    )
    sys.stderr.write(f"[DEBUG] Extracted message: {message}\n")
    sys.stderr.flush()
    
    if not message:
        return json_error("message is required", 400)
    stream = bool(payload.get("stream", True))
    
    tools = payload.get("tools")
    tool_choice = payload.get("tool_choice")
    return run_chat_completion(
        message=message,
        session_id=sid,
        session=session,
        stream=stream,
        legacy_format=False,
        system_prompt=system_prompt,
        tools=tools,
        tool_choice=tool_choice,
        target_parent_id=target_parent_id,
        branch_mode=branch_mode,
    )


@app.route("/v1/sessions", methods=["POST"])
def create_session() -> Tuple[Response, int]:
    auth_error = require_client_auth()
    if auth_error:
        return auth_error
    payload = request.get_json(silent=True) or {}
    sid = payload.get("session_id")
    sid, session = get_or_create_session(sid, reset_session=True)
    return jsonify(
        {
            "session_id": sid,
            "parent_id": session["default_parent_id"],
            "created_at": session["created_at"],
            "updated_at": session["updated_at"],
        }
    ), 201


@app.route("/v1/sessions", methods=["GET"])
def list_sessions() -> Response:
    auth_error = require_client_auth()
    if auth_error:
        return auth_error
    return jsonify(serialize_sessions())


@app.route("/v1/sessions/<session_id>", methods=["DELETE"])
def delete_session(session_id: str) -> Tuple[Response, int]:
    auth_error = require_client_auth()
    if auth_error:
        return auth_error
    if remove_session(session_id):
        return jsonify({"success": True, "session_id": session_id}), 200
    return json_error("session not found", 404)


@app.route("/health", methods=["GET"])
def health() -> Response:
    return jsonify(
        {
            "status": "ok",
            "time": utc_iso_now(),
            "model": UPSTREAM_MODEL,
            "sessions": serialize_sessions()["count"],
            "auth_enabled": bool(PROXY_API_KEYS),
            "tool_support": True,
            "supported_tools": list(SUPPORTED_EXECUTION_TOOLS),
        }
    )


if __name__ == "__main__":
    port = int(os.getenv("PORT", "5000"))
    debug = os.getenv("DEBUG", "true").lower() == "true"
    print("=" * 60)
    print("AI Proxy API Server (OpenCode Compatible)")
    print("=" * 60)
    print("POST   /v1/chat/completions   - chat (supports system field)")
    print("POST   /v1/sessions           - create/reset session")
    print("GET    /v1/sessions           - list sessions")
    print("DELETE /v1/sessions/<id>     - delete session")
    print("GET    /health                - health check")
    print("=" * 60)
    print("OpenCode Integration:")
    print("  - Accepts 'system' field for system prompt")
    print("  - System prompt injected as [System Instructions] prefix")
    print("=" * 60)
    print("Tree-Session Support:")
    print("  - target_parent_id: Reply to specific message branch")
    print("  - branch_mode=true: Keep branch isolated from main line")
    print("  - default parent_id fallback: INITIAL_PARENT_ID")
    print("=" * 60)
    print("Required env: QWEN_COOKIE")
    print("Optional env: PROXY_API_KEYS, MAX_TOOL_ITERATIONS, TOOL_EXEC_TIMEOUT")
    print("Supported tools:", ", ".join(SUPPORTED_EXECUTION_TOOLS))
    print(f"[TREE SESSION] FORCE_SESSION={ENABLE_FORCE_SESSION}, ID: {FORCE_SESSION_ID}")
    print("=" * 60)
    app.run(host="0.0.0.0", port=port, debug=debug, threaded=False)
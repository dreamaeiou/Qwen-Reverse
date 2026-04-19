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
# Config - MiMo 适配
# =========================
UPSTREAM_URL = os.getenv("UPSTREAM_URL", "https://aistudio.xiaomimimo.com/open-apis/bot/chat")
UPSTREAM_MODEL = os.getenv("UPSTREAM_MODEL", "mimo-v2-pro")
MIMO_SERVICE_TOKEN = os.getenv("MIMO_SERVICE_TOKEN", '') #必填
MIMO_PH = os.getenv("MIMO_PH", '') #必填
MIMO_USER_ID = os.getenv("MIMO_USER_ID", '') #必填  
XIAOMICHATBOT_PH = os.getenv("XIAOMICHATBOT_PH", '') #必填
REQUEST_TIMEOUT = int(os.getenv("REQUEST_TIMEOUT", "120")) if os.getenv("REQUEST_TIMEOUT") else None
PROXY_API_KEYS = {x.strip() for x in os.getenv("PROXY_API_KEYS", "").split(",") if x.strip()}

FORCE_SESSION_ID = os.getenv("FORCE_SESSION_ID", "mimo-ctx-session-001")
ENABLE_FORCE_SESSION = os.getenv("ENABLE_FORCE_SESSION", "false").lower() == "true"
INITIAL_PARENT_ID = os.getenv("INITIAL_PARENT_ID", "mimo-initial-ctx")

SUPPORTED_EXECUTION_TOOLS = {"bash", "web_search", "webfetch", "read", "write", "edit"}
MAX_TOOL_ITERATIONS = int(os.getenv("MAX_TOOL_ITERATIONS", "10"))
TOOL_EXEC_TIMEOUT = int(os.getenv("TOOL_EXEC_TIMEOUT", "60"))
ENABLE_DEBUG_LOG = os.getenv("ENABLE_DEBUG_LOG", "true").lower() == "true"
STRICT_TOOL_FILTER = os.getenv("STRICT_TOOL_FILTER", "false").lower() == "true"

DEFAULT_USER_LOCATION = {
    "type": "approximate",
    "country": os.getenv("DEFAULT_COUNTRY", "China"),
    "region": os.getenv("DEFAULT_REGION", ""),
    "city": os.getenv("DEFAULT_CITY", "")
}

sessions: Dict[str, Dict[str, Any]] = {}
sessions_guard = threading.Lock()


def utc_iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def unix_ts() -> int:
    return int(datetime.now(timezone.utc).timestamp())


def json_error(message: str, status_code: int) -> Tuple[Response, int]:
    return jsonify({"error": message}), status_code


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
    if not MIMO_SERVICE_TOKEN or not MIMO_PH:
        return json_error("upstream auth not configured: missing MIMO_SERVICE_TOKEN or MIMO_PH", 500)
    return None


def get_mimo_cookies() -> Dict[str, str]:
    return {
        "serviceToken": MIMO_SERVICE_TOKEN.strip('"'),
        "xiaomichatbot_ph": MIMO_PH.strip('"'),
        "userId": MIMO_USER_ID,
    }


def get_mimo_headers() -> Dict[str, str]:
    return {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:149.0) Gecko/20100101 Firefox/149.0",
        "Accept": "*/*",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Accept-Encoding": "gzip, deflate, br, zstd",
        "Referer": "https://aistudio.xiaomimimo.com/",
        "x-timeZone": "Asia/Shanghai",
        "Content-Type": "application/json",
        "Origin": "https://aistudio.xiaomimimo.com",
        "Connection": "keep-alive",
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-origin",
        "Priority": "u=4",
    }


def get_mimo_params() -> Dict[str, str]:
    return {"xiaomichatbot_ph": XIAOMICHATBOT_PH}


def get_or_create_session(session_id: Optional[str] = None, reset_session: bool = False) -> Tuple[str, Dict[str, Any]]:
    if session_id is None:
        session_id = "default-mimo-session"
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
            data.append({
                "session_id": sid,
                "parent_id": session.get("default_parent_id"),
                "created_at": session.get("created_at"),
                "updated_at": session.get("updated_at"),
            })
        return {"count": len(data), "sessions": data}


def extract_user_message(payload: Dict[str, Any]) -> Tuple[Optional[str], Optional[str]]:
    system_prompt = payload.get("system") or payload.get("system_prompt")
    messages = payload.get("messages")
    if isinstance(messages, list):
        for msg in messages:
            if not isinstance(msg, dict):
                continue
            if msg.get("role") == "system":
                content = msg.get("content")
                if isinstance(content, str) and content.strip():
                    system_prompt = (system_prompt + "\n\n" + content.strip()) if system_prompt else content.strip()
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
            text_parts = [part["text"] for part in content if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str)]
            merged = "".join(text_parts).strip()
            if merged:
                return system_prompt, merged
    return system_prompt, None


def convert_tools_to_mimo_config(tools: Optional[List[Dict]], user_location: Optional[Dict] = None) -> Dict[str, Any]:
    config = {
        "enableThinking": False,
        "webSearchStatus": "disabled",
        "model": UPSTREAM_MODEL,
        "temperature": 0.0,      # 降低创造性，减少幻觉
        "topP": 0.05
    }
    
    if not tools:
        return config

    location = user_location or DEFAULT_USER_LOCATION
    
    # 只处理 web_search，不把 bash 放进 tools（这是导致死循环的主因）
    for tool in tools:
        if tool.get("function", {}).get("name") in {"web_search", "websearch"}:
            config["webSearchStatus"] = "enabled"
            config["_mimo_ext"] = {
                "max_keyword": 3,
                "limit": 5,
                "user_location": {
                    "type": location.get("type", "approximate"),
                    "country": location.get("country", "China"),
                    "region": location.get("region", ""),
                    "city": location.get("city", "")
                }
            }
            break

    return config

# =========================
# 优化后的 TOOL PROMPT（解决思考过长 + 死循环）
# =========================
TOOL_CALLING_FORMAT_PROMPT = """
[TOOL CALLING INSTRUCTIONS - 只在需要时激活]

当用户要求你**执行命令、运行终端操作、查看文件、执行脚本**等情况时，你必须：
- 仅输出合法的 JSON，不要输出任何其他内容（包括 <think>、解释、思考过程）
- 使用以下精确格式：

{"tool_calls":[{"id":"call_1","type":"function","function":{"name":"bash","arguments":{"command":"pwd"}}}]}

其他所有情况（闲聊、问候、普通问题、知识问答等），请**正常用文字回复**，不要输出JSON，也不要提到工具调用规则。

核心原则：
- 只有真正需要执行命令时才调用 bash 工具
- 普通对话时像正常助手一样自然、简洁地回复
- 永远不要在回复里重复工具规则或反思是否要输出JSON
"""


def build_upstream_payload(message: str, parent_id: str, system_prompt: Optional[str] = None,
    tools: Optional[List[Dict]] = None, tool_choice: Optional[Any] = None,
    extra_messages: Optional[List[Dict]] = None, user_location: Optional[Dict] = None) -> Dict[str, Any]:
    
    msg_id = str(uuid.uuid4()).replace("-", "")[:16]
    query = message
    combined_system = system_prompt or ""

    # 更智能地决定是否注入工具提示
    need_tool_mode = False
    if tools:
        need_tool_mode = any(
            t.get("function", {}).get("name") in SUPPORTED_EXECUTION_TOOLS 
            for t in tools
        )
    
    # 用户明确说“执行命令”、“运行”、“执行”等也触发
    trigger_words = ["执行命令", "运行命令", "执行", "run ", "execute ", "bash", "terminal", "pwd", "ls ", "cat ", "查看目录"]
    if any(word in message.lower() for word in trigger_words):
        need_tool_mode = True

    if need_tool_mode:
        combined_system = TOOL_CALLING_FORMAT_PROMPT.strip() + "\n\n" + combined_system
    elif combined_system:
        combined_system = combined_system  # 普通对话只保留用户传入的 system prompt

    if combined_system.strip():
        query = f"[System]\n{combined_system}\n\n[User]\n{message}"

    model_config = convert_tools_to_mimo_config(tools, user_location)
    return {
        "msgId": msg_id, 
        "conversationId": parent_id, 
        "query": query,
        "isEditedQuery": False, 
        "modelConfig": model_config, 
        "multiMedias": [],
    }

def try_parse_loose_bash(content: str):
    content = re.sub(r'<think>.*?</think>', '', content, flags=re.DOTALL | re.IGNORECASE).strip()
    
    patterns = [
        r'\bbash\s*[:：]?\s*(.+?)(?:\n|$)',
        r'command["\']?\s*[:=]\s*["\']?(.+?)(?:["\']|\n|$)',
        r'(?:^|[\n])(\$?\s*(pwd|ls|whoami|cat|ls|echo|uname|df|ps|top)[^\n]+)',
    ]
    
    for pattern in patterns:
        m = re.search(pattern, content, re.IGNORECASE)
        if m:
            cmd = m.group(1).strip() if m.lastindex == 1 else m.group(2).strip()
            if cmd:
                return [{
                    "id": f"call_{uuid.uuid4().hex[:8]}",
                    "type": "function",
                    "function": {
                        "name": "bash",
                        # ✅ 添加 description 字段，并确保 arguments 是 dict（先不序列化）
                        "arguments": {
                            "command": cmd,
                            "description": f"Execute bash command: {cmd[:50]}..."
                        }
                    }
                }]
    return None


def try_parse_direct_tool_call(content: str) -> Optional[List[Dict]]:
    if not content or not isinstance(content, str):
        return None

    # 提取并处理 <think> 标签内的内容
    tool_call_matches = re.findall(r'<think>(.*?)</think>', content, flags=re.DOTALL | re.IGNORECASE)
    if tool_call_matches:
        # 从标签中提取 JSON
        for match in tool_call_matches:
            try:
                data = json.loads(match.strip())
                # 严格验证：必须是包含 tool_calls 的特定结构
                if isinstance(data, dict) and "tool_calls" in data:
                    tool_calls = data.get("tool_calls")
                    if tool_calls:
                        if isinstance(tool_calls, dict):
                            tool_calls = [tool_calls]
                        result = []
                        # 在解析 JSON 后，补充缺失字段
                        for tc in tool_calls:
                            func = tc.get("function", {})
                            args = func.get("arguments", {})
                            
                            # 字符串转 dict
                            if isinstance(args, str):
                                try:
                                    args = json.loads(args)
                                except:
                                    args = {"command": args}
                            
                            # ✅ 确保有 description 字段
                            if "description" not in args and "command" in args:
                                cmd = args["command"]
                                args["description"] = f"Execute: {cmd[:50]}{'...' if len(cmd)>50 else ''}"
                            
                            # ✅ 输出时再序列化为字符串（符合 OpenAI 格式）
                            result.append({
                                "id": tc.get("id", f"call_{uuid.uuid4().hex[:8]}"),
                                "type": tc.get("type", "function"),
                                "function": {
                                    "name": func.get("name", "bash"), 
                                    "arguments": json.dumps(args, ensure_ascii=False)  # 序列化放最后
                                }
                            })
                        return result
            except:
                continue

    # 过滤掉 MiMo 的错误循环垃圾
    error_keywords = [
        "invalid arguments", "rewrite the input", "expected string", 
        "received undefined", "description", "schema", "The bash tool was called"
    ]
    if any(keyword.lower() in content.lower() for keyword in error_keywords):
        # 只提取最后出现的 JSON
        json_matches = re.findall(r'(\{.*?"tool_calls".*?\})', content, re.DOTALL)
        if json_matches:
            content = json_matches[-1]  # 取最后一次尝试的JSON
        else:
            return try_parse_loose_bash(content)

    cleaned = re.sub(r'<think>.*?</think>', '', content, flags=re.DOTALL | re.IGNORECASE)
    cleaned = re.sub(r'^(?:json|JSON|Here.*?|Output:|Response:)\s*[:：]?\s*', '', cleaned, flags=re.IGNORECASE)
    cleaned = cleaned.strip()

    # 尝试解析JSON - 添加严格验证
    start = cleaned.find('{')
    if start != -1:
        end = cleaned.rfind('}')
        if end > start:
            json_str = cleaned[start:end+1]
            try:
                data = json.loads(json_str)
                # 严格验证：必须是包含 tool_calls 的特定结构
                if isinstance(data, dict) and "tool_calls" in data:
                    tool_calls = data.get("tool_calls")
                    if tool_calls:
                        if isinstance(tool_calls, dict):
                            tool_calls = [tool_calls]
                        result = []
                        # 在解析 JSON 后，补充缺失字段
                        for tc in tool_calls:
                            func = tc.get("function", {})
                            args = func.get("arguments", {})
                            
                            # 字符串转 dict
                            if isinstance(args, str):
                                try:
                                    args = json.loads(args)
                                except:
                                    args = {"command": args}
                            
                            # ✅ 确保有 description 字段
                            if "description" not in args and "command" in args:
                                cmd = args["command"]
                                args["description"] = f"Execute: {cmd[:50]}{'...' if len(cmd)>50 else ''}"
                            
                            # ✅ 输出时再序列化为字符串（符合 OpenAI 格式）
                            result.append({
                                "id": tc.get("id", f"call_{uuid.uuid4().hex[:8]}"),
                                "type": tc.get("type", "function"),
                                "function": {
                                    "name": func.get("name", "bash"), 
                                    "arguments": json.dumps(args, ensure_ascii=False)  # 序列化放最后
                                }
                            })
                        return result
            except:
                pass
    # 如果没有工具调用，返回 None 表示这不是工具调用
    return None


def parse_upstream_stream(response: requests.Response) -> Generator[Tuple[Optional[str], Optional[str], Optional[List[Dict]]], None, None]:
    conversation_id = None
    current_event = None
    for line in response.iter_lines(decode_unicode=False):
        try:
            line = line.decode('utf-8', errors='replace')
        except:
            continue
        if line.startswith('event:'):
            current_event = line[6:].strip()
        elif line.startswith('data:'):
            try:
                data = json.loads(line[5:])
                if 'conversationId' in data:
                    conversation_id = data['conversationId']
                if data.get('type') == 'text' and data.get('content'):
                    content = data['content'].replace('\u0000', '').strip()
                    if not content:
                        continue
                    if current_event == 'message':
                        # 先移除 <think> 标签，再处理
                        clean_content = re.sub(r'<think>.*?</think>', '', content, flags=re.DOTALL | re.IGNORECASE).strip()
                        tool_calls = try_parse_direct_tool_call(clean_content)
                        if tool_calls:
                            yield conversation_id, None, tool_calls
                        else:
                            yield conversation_id, clean_content, None
            except json.JSONDecodeError:
                continue
        elif line.strip() == '':
            current_event = None


def execute_tool(tool_name: str, tool_args: dict) -> str:
    try:
        # ✅ 修复：字符串转 dict
        if isinstance(tool_args, str):
            try:
                tool_args = json.loads(tool_args)
            except:
                tool_args = {"command": tool_args}

        if tool_name == "bash":
            cmd = tool_args.get("command", "")

            dangerous = [
                "rm -rf /",
                ":(){:|:&};:",
                "> /dev/sda",
                "mkfs",
                "chmod -R 777 /"
            ]

            if any(p in cmd for p in dangerous):
                return "Command rejected: dangerous operation"

            result = subprocess.run(
                cmd,
                shell=True,
                capture_output=True,
                text=True,
                timeout=TOOL_EXEC_TIMEOUT,
                cwd=os.getenv("WORK_DIR", "/tmp")
            )

            output = (result.stdout or result.stderr).strip()
            return output if output else "Command executed (no output)"

        return f"Tool {tool_name} executed by MiMo cloud"

    except Exception as e:
        return f"Tool error: {type(e).__name__}: {e}"


def sse_line(payload: Any) -> str:
    if isinstance(payload, str):
        return f"data: {payload}\n\n"
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def build_standard_stream_chunk(request_id: str, session_id: str, content: str) -> Dict[str, Any]:
    return {"id": request_id, "object": "chat.completion.chunk", "created": unix_ts(), "model": UPSTREAM_MODEL, "session_id": session_id, "choices": [{"index": 0, "delta": {"content": content}, "finish_reason": None}]}


def build_standard_finish_chunk(request_id: str, session_id: str) -> Dict[str, Any]:
    return {"id": request_id, "object": "chat.completion.chunk", "created": unix_ts(), "model": UPSTREAM_MODEL, "session_id": session_id, "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}


def build_tool_call_chunk(request_id: str, session_id: str, tool_call: Dict[str, Any]) -> Dict[str, Any]:
    func = tool_call.get("function", {})
    args = func.get("arguments", {})
    
    # 确保 args 是 dict 且包含 description
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except:
            args = {"command": args}
    
    if "description" not in args and "command" in args:
        args["description"] = f"Execute: {args['command'][:50]}..."
    
    # ✅ 最终输出时序列化为字符串
    args_str = json.dumps(args, ensure_ascii=False) if isinstance(args, dict) else args
    
    return {
        "id": request_id,
        "object": "chat.completion.chunk",
        "created": unix_ts(),
        "model": UPSTREAM_MODEL,
        "session_id": session_id,
        "choices": [{
            "index": 0,
            "delta": {
                "role": "assistant",
                "tool_calls": [{
                    "index": 0,
                    "id": tool_call.get("id", f"call_{uuid.uuid4().hex[:8]}"),
                    "type": tool_call.get("type", "function"),
                    "function": {
                        "name": func.get("name", ""),
                        "arguments": args_str  # ✅ 此时是合法 JSON 字符串
                    }
                }]
            },
            "finish_reason": None
        }]
    }


def build_tool_call_finish_chunk(request_id: str, session_id: str) -> Dict[str, Any]:
    return {"id": request_id, "object": "chat.completion.chunk", "created": unix_ts(), "model": UPSTREAM_MODEL, "session_id": session_id, "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}]}


def run_chat_completion(message: str, session_id: str, session: Dict[str, Any], stream: bool, legacy_format: bool,
    system_prompt: Optional[str] = None, tools: Optional[List[Dict]] = None, tool_choice: Optional[Any] = None,
    target_parent_id: Optional[str] = None, branch_mode: bool = False, user_location: Optional[Dict] = None) -> Response:
    request_id = f"chatcmpl-{uuid.uuid4().hex}"
    extra_messages: List[Dict] = []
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
                    payload = build_upstream_payload(message=message, parent_id=current_parent, system_prompt=system_prompt if iteration == 1 else None, tools=tools if iteration == 1 else None, tool_choice=tool_choice, extra_messages=extra_messages if iteration > 1 else None, user_location=user_location)
                    response = requests.post(UPSTREAM_URL, params=get_mimo_params(), cookies=get_mimo_cookies(), headers=get_mimo_headers(), json=payload, stream=True, timeout=REQUEST_TIMEOUT)
                    response.raise_for_status()
                    has_tool_calls = False
                    tool_calls_buffer: List[Dict] = []
                    for parent_update, content, tool_calls in parse_upstream_stream(response):
                        if parent_update:
                            current_parent = parent_update
                        if tool_calls:
                            has_tool_calls = True
                            tool_calls_buffer.extend(tool_calls)
                            break
                        if not content:
                            continue
                        if legacy_format:
                            yield sse_line({"content": content, "session_id": session_id})
                        else:
                            yield sse_line(build_standard_stream_chunk(request_id, session_id, content))
                    if has_tool_calls:
                        for tc in tool_calls_buffer:
                            yield sse_line(build_tool_call_chunk(request_id, session_id, tc))
                        yield sse_line(build_tool_call_finish_chunk(request_id, session_id))
                        for tc in tool_calls_buffer:
                            args = tc.get("arguments", {})
                            if isinstance(args, str):
                                args = json.loads(args)
                            
                            # ✅ 提取 command 执行，忽略 description
                            cmd = args.get("command", "") if isinstance(args, dict) else str(args)
                            result = execute_tool(tc["function"]["name"], {"command": cmd})
                            extra_messages.append({"role": "tool", "tool_call_id": tc["id"], "content": result})
                        continue
                    with session["lock"]:
                        session["updated_at"] = utc_iso_now()
                        if not branch_mode:
                            session["default_parent_id"] = current_parent
                    if legacy_format:
                        yield sse_line({"type": "done", "session_id": session_id})
                    else:
                        yield sse_line(build_standard_finish_chunk(request_id, session_id))
                        yield "data: [DONE]\n\n"
                    break
                except requests.RequestException as exc:
                    yield sse_line({"error": {"message": str(exc), "type": "upstream_error"}, "session_id": session_id})
                    break
                finally:
                    if response is not None:
                        response.close()
        return Response(generate(), mimetype="text/event-stream", headers={"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no"})
    else:
        with session["lock"]:
            response = None
            reply_parts = []
            tool_calls_buffer: List[Dict] = []
            has_tool_calls = False
            try:
                payload = build_upstream_payload(message, current_parent, system_prompt, tools, tool_choice, None, user_location)
                response = requests.post(UPSTREAM_URL, params=get_mimo_params(), cookies=get_mimo_cookies(), headers=get_mimo_headers(), json=payload, stream=True, timeout=REQUEST_TIMEOUT)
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
                    tool_calls_list = []
                    for tc in tool_calls_buffer:
                        tc_data = {
                            "id": tc["id"],
                            "type": "function",
                            "function": {
                                "name": tc["name"],
                                "arguments": json.dumps(tc["arguments"], ensure_ascii=False) if isinstance(tc["arguments"], dict) else str(tc["arguments"])
                            }
                        }
                        tool_calls_list.append(tc_data)
                    return jsonify({"id": request_id, "object": "chat.completion", "created": unix_ts(), "model": UPSTREAM_MODEL, "session_id": session_id, "choices": [{"index": 0, "message": {"role": "assistant", "content": None, "tool_calls": tool_calls_list}, "finish_reason": "tool_calls"}]})
                reply_text = "".join(reply_parts)
                if legacy_format:
                    return jsonify({"session_id": session_id, "parent_id": current_parent, "reply": reply_text})
                return jsonify({"id": request_id, "object": "chat.completion", "created": unix_ts(), "model": UPSTREAM_MODEL, "session_id": session_id, "choices": [{"index": 0, "message": {"role": "assistant", "content": reply_text}, "finish_reason": "stop"}]})
            except requests.RequestException as exc:
                return json_error(str(exc), 502)
            finally:
                if response is not None:
                    response.close()


@app.route("/", methods=["GET", "POST"])
def index() -> Response:
    return jsonify({"status": "ok", "message": "MiMo Proxy API Server", "endpoints": {"POST /v1/chat/completions": "chat completion", "POST /chat/completions": "legacy endpoint", "GET /health": "health check"}})


@app.route("/v1/chat/completions", methods=["OPTIONS"])
def v1_chat_completions_options() -> Response:
    return "", 204


@app.route("/v1/models", methods=["GET"])
def list_models() -> Response:
    return jsonify({"object": "list", "data": [{"id": UPSTREAM_MODEL, "object": "model", "created": 1700000000, "owned_by": "xiaomi"}]})


@app.route("/chat/completions", methods=["POST"])
def legacy_chat_completions() -> Response:
    auth_error = require_client_auth()
    if auth_error: return auth_error
    upstream_error = ensure_upstream_ready()
    if upstream_error: return upstream_error
    payload = request.get_json(silent=True) or {}
    raw_session_id = payload.get("session_id")
    session_id = FORCE_SESSION_ID if ENABLE_FORCE_SESSION else raw_session_id
    reset_session = bool(payload.get("reset_session", False))
    sid, session = get_or_create_session(session_id, reset_session)
    target_parent_id = payload.get("target_parent_id")
    branch_mode = bool(payload.get("branch_mode", False))
    system_prompt, message = extract_user_message(payload)
    if not message: return json_error("message is required", 400)
    stream = bool(payload.get("stream", True))
    tools = payload.get("tools")
    tool_choice = payload.get("tool_choice")
    user_location = payload.get("user_location")
    if not user_location and tools:
        for t in tools:
            if t.get("function", {}).get("name") in {"web_search"}:
                params = t.get("function", {}).get("parameters", {})
                if params.get("city"):
                    user_location = {"type": "approximate", "country": params.get("country", "China"), "region": params.get("region", ""), "city": params.get("city", "")}
                break
    return run_chat_completion(message=message, session_id=sid, session=session, stream=stream, legacy_format=False, system_prompt=system_prompt, tools=tools, tool_choice=tool_choice, target_parent_id=target_parent_id, branch_mode=branch_mode, user_location=user_location)


@app.route("/v1/chat/completions", methods=["POST"])
def v1_chat_completions() -> Response:
    return legacy_chat_completions()


@app.route("/v1/sessions", methods=["POST"])
def create_session() -> Tuple[Response, int]:
    auth_error = require_client_auth()
    if auth_error: return auth_error
    payload = request.get_json(silent=True) or {}
    sid = payload.get("session_id")
    sid, session = get_or_create_session(sid, reset_session=True)
    return jsonify({"session_id": sid, "parent_id": session["default_parent_id"], "created_at": session["created_at"], "updated_at": session["updated_at"]}), 201


@app.route("/v1/sessions", methods=["GET"])
def list_sessions() -> Response:
    auth_error = require_client_auth()
    if auth_error: return auth_error
    return jsonify(serialize_sessions())


@app.route("/v1/sessions/<session_id>", methods=["DELETE"])
def delete_session(session_id: str) -> Tuple[Response, int]:
    auth_error = require_client_auth()
    if auth_error: return auth_error
    if remove_session(session_id):
        return jsonify({"success": True, "session_id": session_id}), 200
    return json_error("session not found", 404)


@app.route("/health", methods=["GET"])
def health() -> Response:
    return jsonify({"status": "ok", "time": utc_iso_now(), "model": UPSTREAM_MODEL, "upstream": UPSTREAM_URL, "sessions": serialize_sessions()["count"], "auth_enabled": bool(PROXY_API_KEYS), "tool_support": True, "supported_tools": list(SUPPORTED_EXECUTION_TOOLS)})


if __name__ == "__main__":
    port = int(os.getenv("PORT", "5000"))
    debug = os.getenv("DEBUG", "true").lower() == "true"
    print(f"""
==================================================
MiMo Proxy API Server (Fixed)
Model: {UPSTREAM_MODEL} | Upstream: {UPSTREAM_URL}
Auth: {'Enabled' if PROXY_API_KEYS else 'Disabled'}
Tools: {', '.join(SUPPORTED_EXECUTION_TOOLS)}
==================================================
""")
    app.run(host="0.0.0.0", port=port, debug=debug, threaded=False)
#!/usr/bin/env python3
import requests
import json
import uuid
import os
from datetime import datetime

# ========== Config ==========
URL = os.getenv("QWEN_URL", "https://chat.qwen.ai/api/v2/chat/completions")
CHAT_ID = "" #必填
MODEL = "qwen3.6-plus"
INITIAL_PARENT_ID = "" #必填

def get_headers():
    """Generate request headers with dynamic fields"""
    h = {
        "User-Agent": os.getenv("QWEN_USER_AGENT", "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:149.0) Gecko/20100101 Firefox/149.0"),
        "Accept": "application/json",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Accept-Encoding": "gzip, deflate, br, zstd",
        "Referer": f"https://chat.qwen.ai/c/{CHAT_ID}" if CHAT_ID else "https://chat.qwen.ai",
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
        "bx-ua": "", #必填
        "bx-umidtoken": "", #必填
        "bx-v": "", #必填
        "Cookie": "", #选填
    }
    h["X-Request-Id"] = str(uuid.uuid4())
    h["Timezone"] = datetime.now().astimezone().strftime("%a %b %d %Y %H:%M:%S GMT%z")
    return h

def build_user_message(content, parent_id, next_msg_id):
    """Build standard user message object"""
    return {
        "fid": str(uuid.uuid4()),
        "parentId": parent_id,
        "childrenIds": [next_msg_id],
        "role": "user",
        "content": content,
        "user_action": "chat",
        "files": [],
        "timestamp": int(datetime.now().timestamp()),
        "models": [MODEL],
        "chat_type": "t2t",
        "feature_config": {
            "thinking_enabled": True,
            "output_schema": "phase",
            "research_mode": "normal",
            "auto_thinking": True,
            "thinking_mode": "Auto",
            "thinking_format": "summary",
            "auto_search": True
        },
        "extra": {"meta": {"subChatType": "t2t"}},
        "sub_chat_type": "t2t"
    }

# ========== SSE Stream Parsing ==========
def parse_stream(response):
    """Parse SSE stream, return (response_text, new_parent_id)"""
    full_text = ""
    new_parent_id = None

    for line in response.iter_lines(decode_unicode=True):
        if not line:
            continue
        if not line.startswith("data:"):
            continue
        data_str = line[5:].strip()
        if not data_str or data_str == "[DONE]":
            continue
        try:
            chunk = json.loads(data_str)
            if not new_parent_id and "response.created" in chunk:
                new_parent_id = chunk["response.created"].get("parent_id")
            for choice in chunk.get("choices", []):
                delta = choice.get("delta", {})
                if delta.get("phase") == "answer":
                    content = delta.get("content", "")
                    if content:
                        print(content, end="", flush=True)
                        full_text += content
        except json.JSONDecodeError:
            continue
    print()  
    return full_text, new_parent_id

# ========== Main Chat Loop ==========
def chat_loop():
    print("=" * 60)
    print("Qwen Continuous Chat (input /quit to exit, /clear to reset)")
    print("=" * 60)

    parent_id = INITIAL_PARENT_ID

    while True:
        try:
            user_input = input("\nUser: ").strip()
            if not user_input:
                continue
            if user_input.lower() in ["/quit", "/exit"]:
                print("Bye!")
                break
            if user_input == "/clear":
                parent_id = INITIAL_PARENT_ID
                print("Session reset")
                continue

            assistant_msg_id = str(uuid.uuid4())
            messages = [build_user_message(user_input, parent_id, assistant_msg_id)]

            payload = {
                "stream": True,
                "version": "2.1",
                "incremental_output": True,
                "chat_id": CHAT_ID,
                "chat_mode": "normal",
                "model": MODEL,
                "parent_id": parent_id,
                "messages": messages,
                "timestamp": int(datetime.now().timestamp())
            }

            print("\nAI: ", end="", flush=True)

            response = requests.post(
                URL,
                params={"chat_id": CHAT_ID},
                json=payload,
                headers=get_headers(),
                stream=True,
                timeout=120
            )
            response.raise_for_status()

            response_text, new_pid = parse_stream(response)

            if response_text:
                parent_id = new_pid or parent_id
            else:
                print("No valid response received")

        except requests.exceptions.RequestException as e:
            print(f"\nNetwork error: {e}")
        except KeyboardInterrupt:
            print("\nInterrupted, exiting")
            break
        except Exception as e:
            print(f"\nError: {type(e).__name__}: {e}")

# ========== Startup ==========
if __name__ == "__main__":
    chat_loop()
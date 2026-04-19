#!/usr/bin/env python3
import requests
import json
import uuid
import sys
import os
import re
from datetime import datetime

# ========== Config ==========
URL = "https://aistudio.xiaomimimo.com/open-apis/bot/chat"
MODEL = "mimo-v2-pro"

def get_cookies():
    """Get authentication cookies"""
    return {
        'serviceToken': os.getenv("MIMO_SERVICE_TOKEN", ''), #必填
        'xiaomichatbot_ph': os.getenv("MIMO_PH", ''), #必填
        'userId': os.getenv("MIMO_USER_ID", ''), #必填  
    }

def get_headers():
    """Generate request headers"""
    return {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:149.0) Gecko/20100101 Firefox/149.0',
        'Accept': '*/*',
        'Accept-Language': 'system',
        'Accept-Encoding': 'gzip, deflate, br, zstd',
        'Referer': 'https://aistudio.xiaomimimo.com/',
        'x-timeZone': 'Asia/Shanghai',
        'Content-Type': 'application/json',
        'Origin': 'https://aistudio.xiaomimimo.com',
        'Connection': 'keep-alive',
        'Sec-Fetch-Dest': 'empty',
        'Sec-Fetch-Mode': 'cors',
        'Sec-Fetch-Site': 'same-origin',
        'Priority': 'u=4',
    }

def get_params():
    """Get query parameters"""
    return {
        'xiaomichatbot_ph': '', #必填
    }

def build_payload(query, conversation_id, msg_id):
    """Build request payload"""
    return {
        'msgId': msg_id,
        'conversationId': conversation_id,
        'query': query,
        'isEditedQuery': False,
        'modelConfig': {
            'enableThinking': False,
            'webSearchStatus': 'disabled',
            'model': MODEL,
        },
        'multiMedias': [],
    }

def parse_stream(response):
    """Parse SSE stream, return (response_text, conversation_id)"""
    full_text = ""
    conversation_id = None
    current_event = None

    for line in response.iter_lines(decode_unicode=False):
        try:
            line = line.decode('utf-8', errors='replace')
        except:
            continue

        if line.startswith('id:'):
            pass
        elif line.startswith('event:'):
            current_event = line[6:].strip()
        elif line.startswith('data:'):
            try:
                data = json.loads(line[5:])
                if 'conversationId' in data:
                    conversation_id = data['conversationId']
                if data.get('type') == 'text':
                    content = data.get('content', '')
                    content = content.replace('\u0000', '').strip()
                    content = re.sub(r'<!--[\s\S]*?-->', '', content)
                    content = re.sub(r'【[\s\S]*?】', '', content)
                    content = content.strip()
                    if content and current_event == 'message':
                        print(content, end='', flush=True)
                        full_text += content
            except:
                pass

    print()
    return full_text, conversation_id

def chat_loop():
    print("=" * 60)
    print("Mimo Continuous Chat (input /quit to exit, /clear to reset)")
    print("=" * 60)

    conversation_id = str(uuid.uuid4())

    while True:
        try:
            user_input = input("\nUser: ").strip()
            if not user_input:
                continue
            if user_input.lower() in ["/quit", "/exit"]:
                print("Bye!")
                break
            if user_input == "/clear":
                conversation_id = str(uuid.uuid4())
                print("Session reset")
                continue

            msg_id = str(uuid.uuid4())
            payload = build_payload(user_input, conversation_id, msg_id)

            print("\nAI: ", end="", flush=True)

            response = requests.post(
                URL,
                params=get_params(),
                cookies=get_cookies(),
                headers=get_headers(),
                json=payload,
                stream=True,
                timeout=120
            )
            response.raise_for_status()

            response_text, new_conv_id = parse_stream(response)

            if response_text:
                if new_conv_id:
                    conversation_id = new_conv_id
            else:
                print("No valid response received")

        except requests.exceptions.RequestException as e:
            print(f"\nNetwork error: {e}")
        except KeyboardInterrupt:
            print("\nInterrupted, exiting")
            break
        except Exception as e:
            print(f"\nError: {type(e).__name__}: {e}")

if __name__ == "__main__":
    chat_loop()

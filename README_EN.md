# Qwen Reverse

[English](README_EN.md) | [中文](README.md)

Wrap `chat.qwen.ai` and `aistudio.xiaomimimo.com` into OpenAI-compatible APIs. Defaults to supporting Qwen3.6 Plus and Mimo-v2-pro.

> ⚠️ For technical learning only. Comply with platform rules and applicable laws.

Besides, if you find this project helpful, please give it a star ⭐—it'll fuel my motivation to keep iterating!

## Project Structure

```
├── qwen/         
│   ├── api_server.py
│   └── chat_terminal.py  # Terminal basic chat test
├── mimo/          
│   ├── api_server.py
│   ├── chat_terminal.py  # Terminal basic chat test
│   └── test.py  # Packet capture test script
```

## Features

- OpenAI-compatible endpoint: `POST /v1/chat/completions`
- SSE streaming output
- Built-in session management

## ⚠️ About Tool Calls (tool_calls)

**The author has made the best effort to implement tool call functionality, and the relevant implementation logic is preserved in the code.**

However, due to upstream model limitations, tool call capabilities are constrained by the upstream model's own behavior, and stability and completeness cannot be fully guaranteed at this reverse engineering level. All required parameters are clearly marked in the scripts, and developers can adjust them as needed.

The tool call implementation (such as `tool_calls` parsing, multi-round iteration logic, etc.) is fully preserved for developers who need it for reference, reuse, or secondary creation. If you have the ability to break through upstream limitations, contributions are welcome.

## Quick Start


```bash
cd mimo
pip install flask flask-cors requests
python api_server.py
```

## Endpoints

- `POST /v1/chat/completions` - chat completion (main endpoint)
- `GET /v1/models` - list models
- `POST /v1/sessions` - create session
- `GET /v1/sessions` - list sessions
- `DELETE /v1/sessions/<id>` - delete session
- `GET /health` - health check



## OpenCode Integration

### Qwen

```json
{
  "$schema": "https://opencode.ai/config.json",
  "provider": {
    "local-qwen": {
      "npm": "@ai-sdk/openai-compatible",
      "name": "Local Qwen",
      "options": {
        "baseURL": "http://127.0.0.1:5000"
      },
      "models": {
        "qwen3.6-plus": {
          "name": "Qwen 3.6 Plus (local)"
        }
      }
    }
  },
  "model": "local-qwen/qwen3.6-plus"
}
```

### MiMo

```json
{
  "$schema": "https://opencode.ai/config.json",
  "provider": {
    "local-mimo": {
      "npm": "@ai-sdk/openai-compatible",
      "name": "Local MiMo",
      "options": {
        "baseURL": "http://127.0.0.1:5001"
      },
      "models": {
        "mimo-v2-pro": {
          "name": "MiMo v2 Pro (local)"
        }
      }
    }
  },
  "model": "local-mimo/mimo-v2-pro"
}
```

## Example

### Qwen

```bash
curl -X POST "http://127.0.0.1:5000/v1/chat/completions" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer your_proxy_key" \
  -d '{"model":"qwen3.6-plus","stream":false,"messages":[{"role":"user","content":"Hi"}]}'
```

### MiMo

```bash
curl -X POST "http://127.0.0.1:5001/v1/chat/completions" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer your_proxy_key" \
  -d '{"model":"mimo-v2-pro","stream":false,"messages":[{"role":"user","content":"Hi"}]}'
```

## Notes

- Use environment variables for production, don't commit real cookies
- Add TLS, rate limiting, and auth in reverse proxy layer
- Qwen and MiMo can run simultaneously, make sure to use different ports

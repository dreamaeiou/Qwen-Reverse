# Qwen Reverse

把 `chat.qwen.ai` 和 `aistudio.xiaomimimo.com` 封装成 OpenAI 兼容接口。默认支持 Qwen3.6 Plus 和 Mimo-v2-pro。

> ⚠️ 仅供技术交流，请遵守相关法律法规。

除此之外，如果你觉得这个项目对你有帮助，请给我一个星星，这将成为我继续迭代的动力

## 项目结构

```
├── qwen/         
│   ├── api_server.py
│   └── chat_terminal.py  #终端基础会话测试
├── mimo/          
│   ├── api_server.py
│   ├── chat_terminal.py  #终端基础会话测试
│   └── test.py  # 抓包测试脚本
```

## 特性

- OpenAI 兼容接口：`POST /v1/chat/completions`
- SSE 流式输出
- 内置会话管理

## ⚠️ 关于工具调用（tool_calls）

**作者已经尽了最大的努力尝试实现工具调用功能，代码中保留了相关的实现逻辑。**

但由于上游模型的限制，工具调用能力受限于上游模型本身的行为，无法在本逆向层面完全保证稳定性和完整性。所有必填参数已在脚本种写明，开发者可根据需要进行调整。

代码中有关工具调用的实现（如 `tool_calls` 解析、多轮迭代逻辑等）已完整保留，可供有需要的开发者参考、复用或二次创作。如果你有能力突破上游限制，欢迎贡献代码。

## 快速开始


```bash
cd mimo
pip install flask flask-cors requests
python api_server.py
```

## 接口

- `POST /v1/chat/completions` - 聊天完成（主端点）
- `GET /v1/models` - 模型列表
- `POST /v1/sessions` - 创建会话
- `GET /v1/sessions` - 列出会话
- `DELETE /v1/sessions/<id>` - 删除会话
- `GET /health` - 健康检查



## OpenCode 对接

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

## 调用示例

### Qwen

```bash
curl -X POST "http://127.0.0.1:5000/v1/chat/completions" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer your_proxy_key" \
  -d '{"model":"qwen3.6-plus","stream":false,"messages":[{"role":"user","content":"你好"}]}'
```

### MiMo

```bash
curl -X POST "http://127.0.0.1:5001/v1/chat/completions" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer your_proxy_key" \
  -d '{"model":"mimo-v2-pro","stream":false,"messages":[{"role":"user","content":"你好"}]}'
```

## 注意

- 生产部署请用环境变量，不要把真实 Cookie 提交到仓库
- 建议在反向代理层加 TLS、限流、鉴权
- Qwen 和 MiMo 可以同时运行，注意使用不同的端口

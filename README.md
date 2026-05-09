# 旅行规划自治 Agent 主干（非 workflow）

该目录实现一个可运行的 Agent 主干，满足：

- 不是固定 workflow，而是每一轮由模型自主决策下一步（反思 / 调用工具 / 结束）。
- 具备短期记忆（当前会话事件流）和长期记忆（JSONL 落盘检索）。
- 工具不落地实现，只输出结构化“工具调用请求”。
- 在 `.env` 中预留 `BASE_URL`、`API_KEY`、`MODEL_NAME` 等配置。

## 目录

- `cli.py`：CLI 入口（支持 `/status`、`/quit`）
- `agent_core.py`：自治 Agent 循环
- `memory.py`：短期/长期记忆模块
- `toolspecs.py`：来自工具需求文档的工具契约
- `config.py`：环境配置加载
- `.env.example`：配置模板
- `healthcheck.py`：模型接口连通性测试

## 在 venv 中运行

1. 创建并激活虚拟环境（Windows PowerShell）：

```powershell
cd e:\se3\iteration2\agent
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

2. 安装依赖：

```powershell
pip install -r requirements.txt
```

3. 复制配置模板并填写：

```powershell
copy .env.example .env
```

请编辑 `.env`：

- `BASE_URL`: 例如 `https://api.deepseek.com`
- `API_KEY`: 你的密钥
- `MODEL_NAME`: 例如 `deepseek-chat`

4. 启动：

```powershell
python cli.py
```

可先进行连通性测试：

```powershell
python healthcheck.py
```

## 调用文档直连

如果 `.env` 未填写完整，`config.py` 会自动尝试读取以下文件中的配置：

- `./调用文档.txt`
- `../调用文档.txt`

文件格式示例：

```txt
base_url: https://xxx/v1
api_key: sk-xxxx
model: gemini-3-flash-preview
```

## 说明

- 当前版本的 `tool_call` 事件会输出调用意图和参数，并标记 `source_spec` 为 `e:/se3/iteration2/agent工具调用需求文档.md`。
- 为了符合“暂不实现工具”的要求，Agent不会请求外部工具 API，也不会伪造真实工具结果。

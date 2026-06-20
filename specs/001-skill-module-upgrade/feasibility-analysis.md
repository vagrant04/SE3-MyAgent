# Skill 模块技术升级可行性分析

**分析日期**: 2026-06-17
**分析范围**: `skill_manager.py`、`skills/`、`tools/base.py`、`tools/__init__.py`、`cli.py`、`agent_core.py`
**基线版本**: iteration3_upgrade 分支 (commit cc20ff7)

---

## 一、当前架构深度分析

### 1.1 架构概览

```
┌─────────────────────────────────────────────────────────────────┐
│                          CLI (cli.py)                            │
│  /skill → SkillManager CRUD 操作                                 │
├─────────────────────────────────────────────────────────────────┤
│                     Tools Layer (tools/__init__.py)              │
│  get_all_tools() = 内置工具 + get_skill_manager().get_dynamic() │
├──────────────────────────────────────────────────┬──────────────┤
│              内置工具 (5个)                        │  技能层       │
│  AttractionSearchTool                             │              │
│  WeatherQueryTool                                 │  SkillManager│
│  TransportDistanceTool                            │  ┌──────────┐│
│  BudgetCurrencyTool                               │  │discovery ││
│  ExchangeRateTool                                 │  │validate  ││
│                                                   │  │load      ││
│                                                   │  │register  ││
│                                                   │  │reload    ││
│                                                   │  │create    ││
│                                                   │  └──────────┘│
│                                                   │  skills/     │
│                                                   │  ├── __init__│
│                                                   │  ├── template│
│                                                   │  ├── *.py    │
│                                                   │  └── registry│
├──────────────────────────────────────────────────┴──────────────┤
│                    Agent Core (agent_core.py)                    │
│  AutonomousTravelAgent                                          │
│  - tools = get_all_tools()  # 启动时一次性加载                    │
│  - enabled_tools: Set[str]  # 运行时开关                          │
│  - _decide_next_action() → 构建 tool_docs → 注入 system prompt   │
│  - to_openai_function() → tools 参数传给 LLM API                 │
└─────────────────────────────────────────────────────────────────┘
```

### 1.2 数据流分析

```
用户上传 .py → SkillManager.register_skill()
  → 1. validate_skill_file() → 动态 import → 检查 BaseTool 子类
  → 2. shutil.copy2() → 复制到 skills/
  → 3. 写入 registry.json {"skills": {"name": {"filename", "status", "installed_at"}}}
  → 4. load_skill() 预加载验证 → 成功则缓存

Agent 获取工具:
  agent_core.__init__() → self.tools = get_all_tools()
    → tools/__init__.get_all_tools()
      → _get_builtin_tools() + get_skill_manager().get_dynamic_tools()
        → 遍历 registry["skills"] → status=="enabled" → load_skill()

LLM 调用:
  agent_core._request_chat_completion()
    → tools = [t.to_openai_function() for t in self.tools]
    → payload = {"tools": tools}  → POST /chat/completions
```

### 1.3 核心类分析

#### BaseTool (tools/base.py — 103行)

| 属性/方法 | 类型 | 说明 |
|-----------|------|------|
| `name` | `@property abstract` | 工具名称 |
| `description` | `@property abstract` | 工具描述 |
| `parameters` | `@property abstract` | JSON Schema 参数 |
| `_execute(**kwargs)` | `@abstractmethod` | 核心执行逻辑 |
| `execute(**kwargs)` | 公共方法 | 包装 _execute，注入 execution_metadata |
| `to_openai_function()` | 公共方法 | 转为 OpenAI function calling 格式 |
| `_provider_name()` | 可覆盖 | 返回 "mock" |

**关键限制**: BaseTool 设计为纯函数调用接口，没有系统指令、激活条件、元数据等概念。

#### SkillManager (skill_manager.py — 718行)

| 方法 | 功能 | 复杂度 |
|------|------|--------|
| `discover_skill_files()` | 扫描目录 | 低 |
| `_find_tool_class()` | 查找 BaseTool 子类(要求有且仅有一个) | 中 |
| `validate_skill_file()` | 7步验证(语法→导入→子类→实例化→name→重名→description→params→to_openai) | 高 |
| `load_skill()` | 动态 import + 实例化 + 缓存 | 中 |
| `get_dynamic_tools()` | 遍历 registry 返回启用的工具 | 低 |
| `reload_skills()` | 清除缓存重新加载 | 中 |
| `register_skill()` | 复制→验证→注册→预加载(含回滚) | 高 |
| `unregister_skill()` | 注销+清除缓存+可选删文件 | 中 |
| `create_skill_interactive()` | questionary 交互式向导 | 高 |
| `_generate_skill_template()` | 代码生成 | 中 |

**关键限制**:
- `registry.json` 只存储 `{filename, status, installed_at}` 三个字段
- 技能发现依赖 `.py` 文件后缀和 `BaseTool` 子类继承
- 没有文件监听的机制
- 交互式创建硬编码了 `questionary` 依赖

### 1.4 集成点分析

| 集成点 | 文件 | 行号 | 耦合方式 |
|--------|------|------|----------|
| 工具注册入口 | `tools/__init__.py:27-33` | 调用 `get_skill_manager().get_dynamic_tools()` | 松耦合 |
| Agent 工具加载 | `agent_core.py:101` | `self.tools = get_all_tools()` | 松耦合 |
| Agent 工具重载 | `agent_core.py:125-132` | `reload_tools()` 调用 `get_all_tools()` | 松耦合 |
| LLM 工具注入 | `agent_core.py:535` | `"tools": [t.to_openai_function() for t in self.tools]` | **紧耦合** |
| CLI 命令 | `cli.py:94-169` | 直接调用 SkillManager 方法 | 松耦合 |
| 系统提示构建 | `agent_core.py:439-448` | 硬编码 system_prompt | **紧耦合** |

### 1.5 测试覆盖分析

现有 15 个测试用例覆盖:
- 目录/注册表初始化 (1)
- 文件发现与过滤 (1)
- 验证: 合法、语法错误、无子类、多子类、文件不存在、实例化失败 (6)
- 注册/注销/重载 (3)
- 重名检测 (1)
- 空目录 (1)
- 启用/禁用 (1)
- 集成 (1)

**覆盖缺口**: 无并发测试、无文件监听测试、无大文件测试、无 CLI 集成测试

---

## 二、技术痛点识别

### 痛点 1: 「工具」与「技能」概念混淆 ⭐⭐⭐ (最高优先级)

**现状**: 技能只是一个 `BaseTool` 子类，本质是 function calling 工具。没有技能应当具备的"系统指令"能力。
**影响**: 技能无法引导 Agent 行为，完全依赖 LLM 自行判断何时调用，缺乏智能性。
**根因**: BaseTool 设计时只考虑了 function calling 范式，没有预留指令扩展点。

### 痛点 2: 缺少系统指令注入机制 ⭐⭐⭐

**现状**: `agent_core.py:_decide_next_action()` 的 system_prompt 是硬编码的（第 439-448 行），技能无法向其中注入指令。
**影响**: FR-001 无法实现——技能不能告诉 Agent "在什么场景下使用我"。
**根因**: Agent 核心没有预留"动态系统指令"的概念，system prompt 在方法内部硬编码。

### 痛点 3: 扁平的技能存储结构 ⭐⭐

**现状**: `skills/` 目录下所有 `.py` 文件平铺，`SKIP_FILES = {"__init__.py", "template.py"}` 硬编码跳过列表。
**影响**: 技能数量增多后管理混乱，无法按领域分组。
**根因**: 设计时假设技能数量少（<10个），未考虑扩展性。

### 痛点 4: 无文件热加载机制 ⭐⭐

**现状**: `reload_skills()` 需要手动触发（CLI `/skill reload`），无文件系统监听。
**影响**: 用户修改技能后必须手动 reload，打断工作流。
**根因**: 未引入文件监听库（如 watchdog），项目依赖列表中未包含。

### 痛点 5: 注册表元数据不足 ⭐⭐

**现状**: `registry.json` 仅记录 `{filename, status, installed_at}`。
```json
{"skills": {"search_local_events": {"filename": "local_events.py", "status": "enabled", "installed_at": "2026-..."}}}
```
**影响**: FR-008 要求版本、作者、激活条件、所属目录等元数据，当前结构无法支撑。
**根因**: 注册表在设计之初仅作为"文件索引"，未考虑扩展元数据需求。

### 痛点 6: 技能格式单一 ⭐⭐

**现状**: 技能必须是 `.py` 文件 + `BaseTool` 子类。模板中仅有 `template.py` 一个参考。
**影响**: 非 Python 用户难以创建技能；声明式配置(FR-003)无法实现。
**根因**: 技能系统基于 Python 动态导入设计，未设计声明式格式。

### 痛点 7: 无激活条件/场景匹配 ⭐

**现状**: 所有 enabled 技能在任何对话中都会被注入到 LLM tools 列表中。
**影响**: 技能数量增多后，tools 列表膨胀，增加 LLM token 消耗和选择难度。
**根因**: 缺少激活条件（关键词、意图、对话类型）的概念。

### 痛点 8: Agent 系统提示与技能指令无协作 ⭐

**现状**: `agent_core.py` 的系统提示是硬编码字符串（第 439-448 行），技能无法参与构建。
**影响**: 技能指令（FR-001）无法注入，升级的核心目标受阻。
**根因**: Agent 核心与技能管理器之间只有"工具列表"这一个集成接口。

---

## 三、升级方案可行性评估

### 3.1 方案概览: 渐进式三层架构升级

```
┌──────────────────────────────────────────────────────────────┐
│                    Layer 3: Skill Agent Bridge                 │
│  系统提示构建器 → 合并核心提示 + 技能指令 + 激活条件判断        │
├──────────────────────────────────────────────────────────────┤
│                    Layer 2: Skill Manager V2                   │
│  SkillDef (新)  ←  声明式技能定义 (JSON/YAML + Python)         │
│  SkillRegistry  ←  增强注册表 (版本/作者/标签/目录/激活条件)    │
│  SkillLoader    ←  支持 .py / .skill.json / .skill.yaml       │
│  SkillWatcher   ←  watchdog 文件监听 + debounce               │
│  TemplateEngine ←  模板库 + 模板渲染                           │
├──────────────────────────────────────────────────────────────┤
│                    Layer 1: BaseTool (保持兼容)                 │
│  BaseTool         ←  不变，纯函数调用工具                        │
│  BaseToolAdapter  ←  新增，将旧 BaseTool 包装为新 SkillDef     │
└──────────────────────────────────────────────────────────────┘
```

### 3.2 逐项可行性分析

#### FR-001: 系统指令支持 ✅ 高可行

**改造点**:
1. 新增 `SkillDef` 数据类，包含 `system_instruction: str` 字段
2. 修改 `agent_core.py:_decide_next_action()` → 在 system_prompt 构建时动态合并已激活技能的 system_instruction
3. 向后兼容：`BaseTool` 技能无 system_instruction → 使用 description 作为默认指令

**关键代码变更**:
- `skill_manager.py`: 新增 `SkillDef` 数据类，新增 `get_active_instructions()` 方法
- `agent_core.py:439`: 将硬编码 system_prompt 改为模板 + 动态指令注入
- `tools/base.py`: 可选新增 `system_instruction` 属性（默认返回空字符串）

**风险评估**: 🟢 低风险。主要是扩展现有结构，不破坏现有 API。

#### FR-002: 激活条件配置 ✅ 高可行

**改造点**:
1. `SkillDef` 新增 `activation: ActivationRule` 字段
2. `ActivationRule` 支持:
   - `mode: "always" | "keyword" | "intent"`
   - `keywords: list[str]`（关键词匹配）
   - `intent_pattern: str`（LLM 意图分类 prompt）
3. `SkillManager.get_active_skills(context)` 根据当前对话上下文过滤
4. Agent 在每轮决策前传入上下文，获取匹配的技能

**关键代码变更**:
- 新增 `activation.py`: `ActivationRule`, `ActivationMatcher`
- `skill_manager.py`: `get_dynamic_tools(context)` → 改为接收上下文参数
- `agent_core.py:101`: 每轮调用时传入当前 user_input

**风险评估**: 🟢 低风险。叠加在 FR-001 之上，不改变核心调用链。

#### FR-003: 声明式技能配置 ✅ 高可行

**改造点**:
1. 支持 `.skill.json` / `.skill.yaml` 格式的技能定义文件
2. 声明式技能可以引用一个 Python `_execute` 函数，也可以指定 HTTP endpoint
3. 新增 `SkillLoader` 抽象: `PythonLoader | JsonLoader | YamlLoader`
4. 注册表记录技能类型: `"type": "python" | "json" | "yaml"`

**示例声明式技能** (`weather.skill.json`):
```json
{
  "name": "weather_query",
  "version": "1.0.0",
  "author": "ZhangTX",
  "description": "查询城市天气",
  "system_instruction": "当用户询问旅行目的地的天气时，主动使用此技能获取天气信息。",
  "activation": {
    "mode": "keyword",
    "keywords": ["天气", "气温", "下雨", "晴", "温度"]
  },
  "tool": {
    "parameters": {
      "type": "object",
      "properties": {
        "city": {"type": "string", "description": "城市名称"}
      },
      "required": ["city"]
    },
    "execute": {
      "type": "http",
      "url": "https://api.example.com/weather",
      "method": "GET"
    }
  }
}
```

**风险评估**: 🟡 中风险。需要增加 JSON Schema 校验和 HTTP 调用能力。

#### FR-004: 目录级层级结构 ✅ 高可行

**改造点**:
1. `SkillManager.discover_skill_files()` → 递归扫描子目录
2. `registry.json` → 增加 `directory` 字段
3. `list_skills()` → 支持按目录分组
4. 子目录可放置 `.skillrc.json` 作为目录级默认配置

**目录结构示例**:
```
skills/
├── registry.json
├── travel/
│   ├── .skillrc.json          # 目录级配置
│   ├── weather.py
│   ├── local_events.py
│   └── flight_search.skill.json
├── coding/
│   ├── code_review.py
│   └── format_converter.skill.yaml
└── templates/
    ├── api_caller.skill.json
    └── data_query.skill.json
```

**风险评估**: 🟢 低风险。现有 `discover_skill_files` 只需改为 `rglob("*.py")` 并额外扫描 `.skill.json`。

#### FR-005: 文件热加载 ✅ 中可行

**改造点**:
1. 引入 `watchdog` 库（pip install watchdog）
2. 新增 `SkillWatcher` 类，监听 `skills/` 目录的 `Created | Modified | Deleted` 事件
3. 实现 debounce（500ms），避免快速连续修改触发多次重载
4. 加载失败时保留旧版本，记录错误日志

**关键代码**:
```python
from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler

class SkillWatcher(FileSystemEventHandler):
    def on_modified(self, event):
        if event.src_path.endswith(('.py', '.skill.json', '.skill.yaml')):
            self._debounced_reload(event.src_path)
```

**风险评估**: 🟡 中风险。
- watchdog 是成熟库，稳定性好
- 需要处理竞态条件（文件正在写入时触发读取）
- 需要与 CLI 模式下的主循环集成（后台线程）
- **建议**: 作为可选功能，通过配置开关控制

#### FR-006/007: 模板库 + 增强创建向导 ✅ 高可行

**改造点**:
1. 创建 `skills/templates/` 目录，存放 JSON/YAML 格式的模板定义
2. 每个模板包含: 预置参数、推荐激活条件、示例 _execute 骨架
3. 内置 5 个模板:
   - **API 调用模板**: HTTP GET/POST with JSON response
   - **数据查询模板**: 本地 JSON/CSV 数据查询
   - **文件处理模板**: 读写文件
   - **内容生成模板**: 基于模板字符串生成内容
   - **格式转换模板**: 输入 A 格式 → 输出 B 格式
4. 增强 `create_skill_interactive()`: 第一步展示模板列表，第二步定制

**风险评估**: 🟢 低风险。在现有 `create_skill_interactive()` 基础上扩展。

#### FR-008: 增强注册表 ✅ 高可行

**新的 registry.json 结构**:
```json
{
  "schema_version": "2.0",
  "skills": {
    "search_local_events": {
      "type": "python",
      "filename": "travel/local_events.py",
      "directory": "travel",
      "status": "enabled",
      "version": "1.0.0",
      "author": "ZhangTX",
      "tags": ["旅行", "活动", "节庆"],
      "activation": {"mode": "always"},
      "installed_at": "2026-06-14T07:42:07Z",
      "updated_at": "2026-06-17T10:00:00Z",
      "load_count": 15,
      "last_error": null
    }
  }
}
```

**风险评估**: 🟢 低风险。新增字段向后兼容。

#### FR-009: 优雅降级 ✅ 已基本实现

**现状**: `tools/__init__.py:30-32` 已有 try/except，`get_dynamic_tools()` 中已有 skip 逻辑。
**需要增强**: 添加日志记录（使用 logging 模块），记录每次加载失败的技能和原因。

#### FR-010: 向后兼容 ✅ 已规划

**策略**:
1. `BaseTool` 类不变
2. 新增 `BaseToolAdapter`：将旧 `BaseTool` 实例包装为 `SkillDef`
3. `SkillManager` 同时支持新旧格式

#### FR-011: CLI 增强 ✅ 高可行

**改造点**:
- `/skill list --group` → 按目录分组
- `/skill list --tag travel` → 按标签筛选
- `/skill search <keyword>` → 模糊搜索
- `/skill info <name>` → 查看详情

#### FR-012: Python API ✅ 高可行

**新增 API**:
```python
mgr.get_skill_by_name(name: str) -> SkillDef | None
mgr.list_skills_by_dir(directory: str) -> list[SkillDef]
mgr.query_skills(tag: str = None, status: str = None) -> list[SkillDef]
mgr.get_active_instructions(context: dict) -> list[str]
```

---

## 四、实施路线图

### Phase 1: 核心架构升级（奠基） — 预估 4-6 小时

```
Week 1: SkillDef + 系统指令
├── 1.1 新增 SkillDef 数据类 (skills/skill_def.py)
├── 1.2 新增 ActivationRule (skills/activation.py)
├── 1.3 重构 SkillManager → SkillManagerV2
│   ├── 支持 SkillDef 加载
│   ├── 支持 BaseToolAdapter 向后兼容
│   └── 增强 registry.json schema
├── 1.4 修改 agent_core.py 系统提示构建
│   └── system_prompt += get_skill_instructions()
└── 1.5 测试: 15+ 新增测试 + 原有 15 测试回归
```

### Phase 2: 声明式技能 + 目录结构 — 预估 3-4 小时

```
Week 1-2:
├── 2.1 新增声明式技能解析器 (skills/loader.py)
│   ├── JsonSkillLoader
│   └── YamlSkillLoader
├── 2.2 实现目录递归扫描
├── 2.3 增强注册表（目录、版本、作者、标签字段）
├── 2.4 CLI 按目录分组展示
└── 2.5 测试: 声明式技能加载 + 目录扫描
```

### Phase 3: 热加载 + 模板库 — 预估 3-4 小时

```
Week 2:
├── 3.1 引入 watchdog，实现 SkillWatcher
├── 3.2 debounce 机制 + 错误恢复
├── 3.3 创建 5+ 模板文件
├── 3.4 增强交互式创建向导（模板选择）
└── 3.5 集成测试: 文件变更自动生效
```

### Phase 4: 激活条件 + CLI 增强 + 文档 — 预估 2-3 小时

```
Week 2-3:
├── 4.1 ActivationMatcher 实现（关键词 + 意图模式）
├── 4.2 上下文感知技能过滤
├── 4.3 CLI 增强（search, info, --group, --tag）
├── 4.4 技能迁移工具（旧格式 → 新格式）
└── 4.5 全量回归测试 + 性能测试
```

**总预估**: 12-17 小时

---

## 五、风险与缓解

| 风险 | 等级 | 概率 | 缓解措施 |
|------|------|------|----------|
| 声明式技能的 HTTP 执行引入网络依赖 | 🟡 中 | 30% | HTTP 执行作为可选功能，默认超时 10s |
| watchdog 在部分环境不可用 | 🟡 中 | 20% | 热加载作为可选功能，开关控制，降级为手动 reload |
| 系统指令注入导致 prompt 过长 | 🟡 中 | 40% | 限制每个技能指令 500 字符，总计不超过 3000 字符 |
| 注册表 schema 迁移导致旧数据丢失 | 🟡 中 | 10% | 自动迁移 + 备份，保留 `schema_version` 字段 |
| 多技能激活条件冲突 | 🟢 低 | 15% | 优先级排序 + 去重 |
| 现有 15 个测试回归失败 | 🟢 低 | 5% | 渐进式重构，每步运行全量测试 |

---

## 六、技术选型建议

| 用途 | 推荐方案 | 备选方案 | 理由 |
|------|----------|----------|------|
| 文件监听 | `watchdog>=3.0` | `inotify` (Linux only) | 跨平台、成熟稳定 |
| 声明式配置 | JSON + YAML | TOML | JSON 零依赖，YAML 需 `pyyaml` |
| 数据校验 | `pydantic>=2.0` | dataclasses + 手动校验 | SkillDef 字段多，pydantic 减少模板代码 |
| HTTP 执行 | `httpx` (已有) | `requests` | 复用现有依赖 |
| 日志 | `logging` (标准库) | `loguru` | 零额外依赖 |

**依赖增量**: `watchdog`, `pyyaml`, `pydantic` 三个新依赖，均在 100KB 以内。

---

## 七、结论

**总体可行性: ✅ 高**

所有 12 个功能需求（FR-001 ~ FR-012）在当前架构基础上均可实现，且不需要推倒重来。核心策略为**渐进式升级**：

1. **不改动 BaseTool 接口**，保证向后兼容
2. **新增 SkillDef 层**，在 BaseTool 之上提供智能能力
3. **修改 Agent 核心的系统提示构建**，从硬编码改为动态合并
4. **分 4 个 Phase 实施**，每个 Phase 独立可交付、可测试

关键成功因素:
- Agent 核心与技能系统之间的**接口设计**（system prompt 合并策略）是最关键的决策点
- 向后兼容性是底线——现有 15 个测试必须在每个 Phase 后全部通过
- 热加载是最"锦上添花"的功能，可以作为最后一个优先级实施

**建议**: 优先实施 Phase 1（SkillDef + 系统指令），因为这是整个升级的价值核心。Phase 1 完成后即可演示"技能引导 Agent 行为"的核心能力。

# Agent优化汇总文档

---

## 一、RAG知识增强

### 1.1 问题发现

| 问题 | 描述 | 影响 |
|------|------|------|
| 缺乏外部知识支撑 | Agent完全依赖LLM内部知识和工具API，缺乏结构化外部知识库 | 可能产生幻觉，给出不准确的旅行建议 |
| 回答无可信性标注 | 输出没有标注信息出处，用户无法区分信息来源 | 回答缺乏可信性 |
| 知识无法积累和更新 | 工具调用结果仅用于当前会话，无法沉淀复用 | 重复查询浪费API额度 |

### 1.2 优化实现

**新增文件**：`knowledge_base.py`

- **存储格式**：JSONL，每行一条知识条目（id, content, source, category, tags, created_at, updated_at）
- **检索算法**：TF-IDF余弦相似度（中文bigram + 英文单词分词，纯Python实现，无额外依赖）
- **出处标注**：检索结果带 `[来源: xxx | 分类: xxx | 相关度: xxx]` 标签，prompt强制要求Agent标注 `[来源: xxx]`
- **动态更新**：工具调用结果自动入库，支持 `add_entry/update_entry/delete_entry` CRUD操作

**修改文件**：
- `agent_core.py`：集成RAG检索、出处标注、动态知识入库
- `config.py`：添加 `knowledge_base_file` 配置项

**初始知识库**：`data/knowledge_base.jsonl`，18条预置知识，覆盖9个分类

### 1.3 优化效果

| 查询 | Top-1相关度 | Top-1来源 | 匹配度 |
|------|------------|-----------|--------|
| "杭州两天旅行预算三千" | 0.743 | 旅行预算指南 | 精确匹配 |
| "经济型住宿省钱" | 0.742 | 住宿攻略 | 精确匹配 |

| 功能 | 优化前 | 优化后 |
|------|--------|--------|
| 外部知识支撑 | 无 | 18条预置 + 工具结果动态积累 |
| 信息出处标注 | 无 | 每条检索结果标注来源、分类、相关度 |
| 知识积累 | 用完即弃 | 自动入库，后续可检索复用 |
| 知识更新 | 不支持 | 支持增删改，索引自动重建 |

**评估数据集**：`data/eval_dataset.json` 中 eval_001 ~ eval_005（RAG检索）、eval_011（出处标注）、eval_012（动态更新）

---

## 二、混合推理框架

### 2.1 问题发现

| 问题 | 描述 | 影响 |
|------|------|------|
| 单一ReAct模式 | 原架构只有ReAct自治循环，所有任务走同一套逻辑 | 简单查询过度推理，浪费token；复杂规划缺乏结构化引导 |
| 无模式切换 | 无法根据任务复杂度选择不同执行策略 | 效率低下，简单问题也要跑满步数 |
| 缺乏审核机制 | Agent输出直接返回，无质量把关 | 可能输出不完整或不一致的行程 |

### 2.2 优化实现

**新增文件**：`multi_agent.py`

**三种执行模式**：

| 模式 | 适用场景 | 执行流程 |
|------|----------|----------|
| Workflow | 简单查询（单城市、单需求） | Plan → Tool → Review → Output |
| Autonomous | 开放探索（模糊需求） | Plan → ReAct循环 → Output |
| Hybrid | 复杂规划（多城市、多约束） | Plan → ReAct循环 → Review → Output |

**模式自动选择策略**（`ExecutionMode.select_mode`）：
- 检测复杂度指标（"多城市"、"串联"、"对比"等）→ Hybrid
- 检测简单指标（"天气"、"门票"、"距离"等）→ Workflow
- 默认 → Hybrid

**修改文件**：
- `agent_core.py`：
  - `run()` 方法增加模式选择和分发逻辑
  - 新增 `_run_workflow()`、`_run_autonomous()`、`_run_hybrid()` 三种执行入口
  - 新增 `_react_loop()` 复用的ReAct循环（被三种模式共享）
  - 新增 `_generate_draft_response()` 生成草稿回答
  - 新增 `_finalize_run()` 统一的运行结束处理

### 2.3 优化效果

| 输入 | 选择模式 | 理由 |
|------|----------|------|
| "明天杭州天气怎么样" | workflow | 简单查询，单城市单需求 |
| "华东多城市串联路线" | hybrid | 多城市复杂规划 |
| "两天三人预算三千" | hybrid | 多约束复杂规划 |
| "上海到杭州高铁多少钱" | workflow | 简单交通查询 |

**评估数据集**：`data/eval_dataset.json` 中 eval_006 ~ eval_009（执行模式选择）

---

## 三、Multi-Agent协作

### 3.1 问题发现

| 问题 | 描述 | 影响 |
|------|------|------|
| 单Agent承担所有职责 | 规划、工具调用、审核全由一个Agent完成 | 角色混淆，规划质量和审核深度不足 |
| 无专业分工 | 工具选择和参数构造由通用推理完成 | 工具调用可能不够精准 |
| 缺乏结果审核 | 无独立审核环节 | 行程可能存在遗漏、冲突、不可行的问题 |

### 3.2 优化实现

**三个子Agent**（定义在 `multi_agent.py`）：

| Agent | 职责 | 关键方法 |
|-------|------|----------|
| PlannerAgent | 分析需求、制定计划、分配任务 | `analyze_and_plan()` → 输出结构化任务分配 |
| ToolAgent | 执行工具调用、收集信息 | `decide_tool_call()` + `execute_tool()` |
| ReviewerAgent | 审核结果、校验一致性、补充遗漏 | `review_result()` → pass/needs_revision |

**协作流程**：

```
用户输入
  ↓
PlannerAgent.analyze_and_plan()  →  结构化任务分配 + 执行模式建议
  ↓
执行模式分发
  ├── Workflow: Planner分配任务 → ToolAgent执行 → 生成草稿 → ReviewerAgent审核
  ├── Autonomous: ReAct自治循环（原有逻辑）
  └── Hybrid: Plan → ReAct循环 → ReviewerAgent审核
  ↓
输出（带出处标注）
```

**ReviewerAgent审核维度**：
1. 完整性：是否覆盖用户所有需求
2. 一致性：行程安排是否自洽（时间不冲突、预算不超支）
3. 可行性：交通时间是否合理、景点是否开放
4. 出处标注：是否标注了信息来源

### 3.3 优化效果

| 功能 | 优化前 | 优化后 |
|------|--------|--------|
| 角色分工 | 单Agent全包 | Planner + ToolAgent + Reviewer 三角色协作 |
| 工具调用 | 通用推理选择工具 | ToolAgent专门决策工具和参数 |
| 结果审核 | 无 | ReviewerAgent独立审核4个维度 |
| 审核修正 | 无 | 审核不通过时自动修正输出 |

**评估数据集**：`data/eval_dataset.json` 中 eval_010（Multi-Agent协作）

---

## 四、关键Bug修复

### 4.1 PlannerAgent编造工具名

**问题发现**：PlannerAgent在分配任务时输出了不存在的工具名（如"weather_tool"、"attraction_tool"），导致所有工具调用返回"未找到名为xxx的工具"，Workflow模式完全失效。

**根因**：PlannerAgent的prompt中没有列出真实工具名，LLM自行编造了看似合理但实际不存在的名称。

**修复**：
- `multi_agent.py`：PlannerAgent初始化时加载真实工具列表，prompt中注入所有工具名和描述
- `agent_core.py`：Workflow执行时增加工具名过滤和模糊匹配兜底，过滤掉不存在的工具名

**优化效果**：

| 场景 | 修复前 | 修复后 |
|------|--------|--------|
| Planner分配"weather_tool" | 报错"未找到工具" | 过滤后匹配到"query_weather" |
| Planner分配完全不匹配的名字 | 全部报错 | 模糊匹配兜底，尽量找到正确工具 |

### 4.2 LLM返回list而非dict导致崩溃

**问题发现**：`AttributeError: 'list' object has no attribute 'get'`，LLM偶尔返回JSON数组而非对象，`_safe_json_loads`解析后为list，调用`.get()`崩溃。

**修复**：在三个子Agent（PlannerAgent、ToolAgent、ReviewerAgent）的返回处以及`agent_core.py`的调用处增加防御性类型检查，list自动取第一个元素或回退为空dict。

### 4.3 模型反复输出非JSON文本浪费步数

**问题发现**：ReAct循环中，模型多次输出纯对话文本（如"好的，用户信息已全部收集完毕！现在我需要并行获取景点数据..."）而非合法JSON，JSON解析失败后fallback到reflect动作，reflect不做任何事，白白消耗步数，最终步数耗尽输出无意义内容。

**根因**：模型没有严格遵循"仅输出JSON"的指令，而代码的fallback策略（reflect）无法推进任务进展。

**修复**（三层递进策略）：

1. **重试机制**：JSON解析失败时，将模型的错误输出回传给它，要求重新格式化为JSON（temperature=0.0）。模型已经"想好了"要做什么，只是格式不对，重试成功率较高
2. **意图提取**：重试也失败时，尝试从文本中提取工具调用意图（`"tool_name": "xxx"`）或规划内容（含"行程"、"景点"等关键词），构造为有效的action
3. **有意义的收敛**：步数有限时，将`core_objective`中的用户需求信息带入summary，而非输出"已有信息可能不完整"

**优化效果**：

| 场景 | 修复前 | 修复后 |
|------|--------|--------|
| 模型输出"好的，我需要查询天气..." | reflect，浪费1步 | 重试后模型输出合法JSON |
| 重试仍失败 | reflect，再浪费1步 | 提取文本中的规划内容作为final_answer |
| 步数耗尽 | "已有信息可能不完整" | "用户核心需求: 厦门四天四人..." |

### 4.4 "继续"时丢失上下文

**问题发现**：用户说"继续"时，Workflow模式重新开始，`collected_info`为空，没有继承上一轮的工具查询结果。ReviewerAgent也因缺少上下文而说"用户未明确指定目的地"，即使第一轮用户已说了"我要去厦门"。

**根因**：
1. `_run_workflow`的`collected_info`从空列表开始，未继承`all_turn_records`中的历史工具结果
2. PlannerAgent和ReviewerAgent只看到当前轮的`user_input`，看不到之前的对话历史

**修复**：
- `agent_core.py`：`_run_workflow`启动时从`all_turn_records`中提取上一轮的observation结果，填充到`collected_info`
- `agent_core.py`：新增`_build_conversation_history()`方法，从`core_objective`和`all_turn_records`构建对话历史摘要
- `agent_core.py`：给PlannerAgent传入历史对话摘要（`history_context`参数）
- `multi_agent.py`：`analyze_and_plan()`新增`history_context`参数
- `multi_agent.py`：`review_result()`新增`conversation_history`参数，审核维度增加"上下文一致性"
- `agent_core.py`：`_generate_draft_response()`传入`core_objective`和历史轮次摘要

**优化效果**：

| 场景 | 修复前 | 修复后 |
|------|--------|--------|
| 用户说"继续" | collected_info为空，重新提问 | 继承上一轮工具结果，继续规划 |
| ReviewerAgent审核 | "用户未明确指定目的地" | 看到完整对话历史，正确审核 |
| PlannerAgent分配任务 | 不知道之前做了什么 | 看到历史摘要，避免重复分配 |

---

## 五、上下文工程

### 5.1 问题发现

| 问题 | 描述 | 影响 |
|------|------|------|
| 短期记忆无滑动窗口 | `recent(limit=None)` 返回全部事件，事件越多token越多 | 长会话token暴增，API费用飙升 |
| 无摘要压缩 | 旧事件原样保留，无压缩机制 | 关键信息被淹没在冗余事件中 |
| 无工作记忆 | `persistent_core_objective` 只增不减，越积越长 | 上下文膨胀，模型难以聚焦 |
| 长期记忆未使用 | 代码注释"不再检索长期记忆"，`long_memories = []` | 历史经验无法复用 |
| `all_turn_records` 全量注入 | 每轮的完整trace都被JSON序列化后注入prompt | 多轮后token消耗指数级增长 |

### 5.2 优化实现

**改造文件**：`memory.py`（从2层记忆扩展为3层记忆架构）

#### 5.2.1 短期记忆：滑动窗口 + 溢出摘要压缩

| 特性 | 实现 |
|------|------|
| 滑动窗口 | `window_size=20`，`recent()` 默认只返回最近20条 |
| 溢出检测 | 事件数超过 `window_size * 2` 时触发压缩 |
| 摘要压缩 | 溢出事件通过LLM生成1-2句精炼摘要（fallback到简单拼接） |
| 摘要合并 | 新摘要与已有 `overflow_summary` 合并，超过500字符截断 |
| 上下文输出 | `get_context_with_summary()` 返回 `[早期对话摘要] + 最近事件` |

#### 5.2.2 工作记忆：跨轮持久的关键信息

| 字段 | 用途 | 压缩策略 |
|------|------|----------|
| `objective` | 用户核心目标 | 超400字符截断 |
| `constraints` | 已确认的约束（目的地、预算等） | 保留最近5条 |
| `confirmed_facts` | 已确认的事实（工具查询结果等） | 保留最近3条 |
| `pending_questions` | 待确认的问题 | 不压缩 |

- `max_chars=800`：总字符数超限时自动压缩
- `render()`：渲染为结构化文本注入prompt，替代原来的 `persistent_core_objective`
- `add_constraint/add_fact/add_pending_question`：去重添加

#### 5.2.3 长期记忆：相关性检索注入

| 方法 | 用途 |
|------|------|
| `search(query, top_k)` | 按Jaccard相似度检索相关记录 |
| `search_by_tags(tags, top_k)` | 按标签检索 |
| `get_recent(limit)` | 获取最近记录 |
| `render_for_context(query, top_k, max_chars)` | 检索并渲染为可注入prompt的文本，限制总字符数 |

- 修复了原来"不再检索长期记忆"的问题
- 每轮 `run()` 时检索与用户输入相关的长期记忆，注入上下文
- 限制 `max_chars=500`，避免注入过多历史

#### 5.2.4 移除 `all_turn_records` 全量注入

- 原来：`json.dumps(self.all_turn_records)` 全量注入prompt
- 现在：用工作记忆的 `render()` 替代，只注入精炼的结构化信息
- `all_turn_records` 仍保留在内存中用于内部逻辑，但不再注入prompt

### 5.3 优化效果

| 维度 | 优化前 | 优化后 |
|------|--------|--------|
| 短期记忆 | 无限增长，全部注入prompt | 滑动窗口20条 + 溢出摘要 |
| 核心上下文 | `persistent_core_objective` 只增不减 | 工作记忆自动压缩，上限800字符 |
| 长期记忆 | 不检索，`long_memories = []` | 按相关性检索，限制500字符 |
| 跨轮记录 | `all_turn_records` 全量JSON注入 | 移除，用工作记忆替代 |
| 预估token节省 | — | 多轮对话后节省50-70%上下文token |

**评估数据集**：`data/eval_dataset.json` 中新增 eval_013 ~ eval_015（上下文工程）

---

## 六、文件变更清单

| 文件 | 变更类型 | 说明 |
|------|----------|------|
| `knowledge_base.py` | 新增 | RAG知识库模块（TF-IDF检索、存储、动态更新、出处标注） |
| `multi_agent.py` | 新增 | Multi-Agent协作框架（Planner/Tool/Reviewer + 执行模式选择 + 历史上下文传递） |
| `data/knowledge_base.jsonl` | 新增 | 初始知识库数据（18条，9个分类） |
| `data/eval_dataset.json` | 新增 | 评估数据集（15条测试用例） |
| `memory.py` | 重构 | 三层记忆架构（短期滑动窗口+溢出摘要、工作记忆自动压缩、长期记忆相关性检索） |
| `agent_core.py` | 修改 | 集成RAG检索、Multi-Agent协作、混合推理框架、出处标注、非JSON重试机制、上下文继承、工作记忆、长期记忆检索 |
| `config.py` | 修改 | 添加knowledge_base_file配置项 |
| `docs/RAG知识增强优化文档.md` | 删除 | 内容已合并至本文档 |

---

## 七、评估数据集说明

评估数据集存储在 `data/eval_dataset.json`，共15条测试用例：

| ID | 分类 | 测试内容 |
|----|------|----------|
| eval_001 ~ eval_005 | RAG检索 | 验证知识库检索准确性和空结果处理 |
| eval_006 ~ eval_009 | 执行模式选择 | 验证自动模式选择策略 |
| eval_010 | Multi-Agent协作 | 验证三Agent协作流程 |
| eval_011 | 出处标注 | 验证回答中标注来源 |
| eval_012 | 动态知识更新 | 验证工具结果自动入库 |
| eval_013 | 上下文工程-滑动窗口 | 验证短期记忆滑动窗口和溢出摘要 |
| eval_014 | 上下文工程-工作记忆 | 验证工作记忆自动压缩 |
| eval_015 | 上下文工程-长期记忆检索 | 验证长期记忆相关性检索 |

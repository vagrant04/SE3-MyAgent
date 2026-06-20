# 演示脚本：旅行规划自治 Agent

## 启动
python cli.py

---

## 场景 1：基础旅行规划（展示 ReAct 决策过程）
你> 我想去杭州玩两天，预算1500元以内

# 展示: LLM 自动决策 → 调用 query_weather → search_attractions → calculate_budget
# 强调: [思考] → [工具调用] → [观察] → [最终输出] 完整链路

---

## 场景 2：Skill 自动激活（展示领域知识注入）
你> 帮我规划杭州西湖一日游

# 展示: [Skill激活] 已自动激活技能: hangzhou_travel
# 强调: LLM 获得了西湖十景、灵隐寺门票价格等精准知识，不需要搜索

---

## 场景 3：管理 Skill
你> /skills

# 展示: 选择「列出所有技能包」→ 显示 5 个已安装的 Skill
# 再选择「查看技能包详情」→ 选中 hangzhou_travel → 展示领域知识内容

---

## 场景 4：联网搜索（零配置）
你> 帮我联网搜索一下成都最近有什么新的火锅店推荐

# 展示: LLM 调用 web_search → 返回搜索结果 → web_fetch 抓取详情
# 强调: 零注册、零 Key、国内直连的 bing_web 方案

---

## 场景 5：对话式创建 Skill（一句话搞定）
你> /newskill 东京旅游攻略，包含浅草寺、秋叶原、寿司、涩谷、地铁交通

# 展示: LLM 自动生成完整的 Skill 包（领域知识 + 规划指导）
# 强调: 不需要写任何代码，一句话就够了

---

## 场景 6：跨城市对比（展示记忆系统）
你> 那如果去上海呢？也是两天

# 展示: Skill 自动切换（hangzhou → shanghai_citywalk）
# 强调: 预算约束保留在 WorkingMemory 中，不需要重复说

---

## 收尾
你> /skills → 列出所有Skill → 展示刚才创建的 tokyo_travel
你> /status → 展示 Agent 内部状态
你> /quit

from __future__ import annotations

import json
import sys

import questionary
from prompt_toolkit.shortcuts import prompt as pt_prompt

from agent_core import AutonomousTravelAgent
from config import load_settings
from conversation import ConversationManager
from knowledge import SharedKnowledgeBase


def _clear_screen() -> None:
    """跨平台清屏。

    Windows cmd 用 `cls`、Unix 用 `clear` 的旧做法不够稳：
    cmd 之外的 Windows 终端（如 Git Bash）会找不到 cls。
    这里改用 ANSI 转义序列，零依赖、跨平台、不开 shell。
    Windows 10+ 的现代终端、PowerShell、cmd 都已支持 ANSI。
    """
    # \033[2J 清整个屏幕，\033[H 把光标移到左上角
    sys.stdout.write("\033[2J\033[H")
    sys.stdout.flush()


def _truncate(text: str, max_lines: int = 2, max_width: int = 100) -> str:
    """截断长文本：超过 max_lines 行时只显示前两行 + 省略提示"""
    lines = text.split("\n")
    if len(lines) <= max_lines:
        return text
    shown = "\n".join(lines[:max_lines])
    # 对每行也做宽度截断
    truncated_lines = []
    for line in shown.split("\n"):
        if len(line) > max_width:
            truncated_lines.append(line[:max_width] + "…")
        else:
            truncated_lines.append(line)
    extra = len(lines) - max_lines
    return "\n".join(truncated_lines) + f"\n  ... 省略 {extra} 行"


def _print_event(event: dict) -> None:
    et = event.get("event_type")
    data = event.get("data", {})

    # 颜色定义
    DIM = "\033[2m"       # 暗色（思考）
    YEL = "\033[33m"      # 黄色（工具）
    RED = "\033[31m"      # 红色（错误）
    CYN = "\033[36m"      # 青色（最终输出标题）
    RST = "\033[0m"       # 重置

    if et == "thought":
        content = data.get("content", "")
        truncated = _truncate(content, max_lines=2)
        print(f"{DIM}  ⚡ {truncated}{RST}")

    elif et == "tool_call":
        tool_name = data.get("tool_name", "?")
        params = data.get("params", {})
        params_str = json.dumps(params, ensure_ascii=False)
        if len(params_str) > 120:
            params_str = params_str[:120] + "…"
        print(f"{YEL}  🔧 {tool_name}{RST} {DIM}{params_str}{RST}")

    elif et == "observation":
        summary = data.get("result_summary", "")
        # 工具结果截断为两行
        truncated = _truncate(summary, max_lines=2, max_width=120)
        print(f"{DIM}  └─ {truncated}{RST}")

    elif et == "correction":
        content = json.dumps(data, ensure_ascii=False)
        truncated = _truncate(content, max_lines=2)
        print(f"{YEL}  ✎ 修正{RST} {DIM}{truncated}{RST}")

    elif et == "final":
        print(f"\n{CYN}┌{'─'*50}┐{RST}")
        print(f"{CYN}│{RST}  {data.get('final_response', '')}")
        print(f"{CYN}└{'─'*50}┘{RST}\n")

    elif et == "error":
        content = json.dumps(data, ensure_ascii=False)
        truncated = _truncate(content, max_lines=3)
        print(f"{RED}  ✖ {truncated}{RST}")


def _create_agent(settings, conv_mgr, knowledge_base):
    return AutonomousTravelAgent(
        settings=settings,
        event_callback=_print_event,
        conversation_manager=conv_mgr,
        knowledge_base=knowledge_base,
    )


def _print_banner() -> None:
    """打印启动 banner —— 小蓝鲸（Braille 点阵风格）"""
    B = "\033[34m"
    R = "\033[0m"

    # Braille 点阵鲸鱼图案
    whale = f"""                       {B}⣀⣤⣤⣄⣀{R}
                    {B}⢀⣼⣿⣿⣿⣿⣿⣷⣦⣄{R}
                    {B}⣼⣿⣿⣿⣿⣿⣿⣿⣿⣿⣷⣄{R}     {B}⢤⣀{R}     {B}⢀⣼{R}
                    {B}⣿⣿⣿⣿⣿⣹⣿⣿⣿⣿⣿⣿⣷⣄{R}   {B}⠻⣿⣦⣶⣿⠏{R}
                    {B}⢿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣿⣷⣄{R} {B}⠈⠛⡟⠁{R}
                     {B}⠈⠉⠛⠛⠿⠿⢿⢿⣿⣷⣿⣿⣿⣿⣿⣷⣦⣤⡇{R}
                          {B}⠈⠻⣿{R} {B}⠉⠛⠋⠉⠉⠉⠉⠁{R}
"""

    # 项目名称
    print(whale)
    print(f"           {B}蓝鲸旅行 · Travel Agent{R}")
    print()


def main() -> None:
    _clear_screen()
    _print_banner()
    settings = load_settings()
    conv_mgr = ConversationManager()
    knowledge_base = SharedKnowledgeBase()

    # 自动恢复或创建对话
    active_id = conv_mgr.get_active_id()
    if active_id:
        print(f"已恢复对话: {conv_mgr.get_active_title()}")
        records = conv_mgr.get_records(active_id)
        for r in records:
            role = r.get("role", "?")
            content = r.get("content", "")
            prefix = "你" if role == "user" else "Agent"
            print(f"[{prefix}] {content[:200]}")
        print("--- 输入内容继续对话 ---")
    else:
        active_id = conv_mgr.create_conversation()
        print("已创建新对话")

    agent = _create_agent(settings, conv_mgr, knowledge_base)

    while True:
        try:
            user_text = pt_prompt([("class:prompt", "\n你> ")], multiline=False).strip()
        except (KeyboardInterrupt, EOFError):
            print("\n已退出。")
            break

        if not user_text:
            continue

        if user_text.startswith("/newskill"):
            desc = user_text[len("/newskill"):].strip()
            if not desc:
                print("用法: /newskill <描述>")
                print("例如: /newskill 东京旅游攻略，包含浅草寺、秋叶原、寿司推荐等")
                continue

            print(f"正在让 LLM 根据描述生成 Skill 包...\n  描述: {desc}\n")
            # 调用 LLM 生成 skill 内容
            import httpx, json as _json
            settings = load_settings()
            prompt = _json.dumps({
                "task": "根据用户描述，生成一个组合式Skill包的全部内容",
                "description": desc,
                "output_format": {
                    "skill_dir": "英文目录名，如 tokyo_travel",
                    "skill_name": "英文技能名，用于注册表",
                    "description": "中文简短描述",
                    "triggers": ["触发关键词列表，含中英文"],
                    "priority": 5,
                    "domain_knowledge": "详细的领域知识（Markdown），包含景点、美食、交通、贴士等",
                    "system_prompt": "规划指导原则（Markdown），告诉LLM该怎么规划这个目的地",
                },
                "note": "请生成丰富详细的内容。domain_knowledge 至少要500字。system_prompt 要给出具体可执行的规划原则。只输出JSON，不要markdown包裹。",
            }, ensure_ascii=False)

            try:
                resp = httpx.post(
                    f"{settings.base_url}/chat/completions",
                    headers={"Authorization": f"Bearer {settings.api_key}", "Content-Type": "application/json"},
                    json={
                        "model": settings.model_name,
                        "messages": [
                            {"role": "system", "content": "你是一个专业的旅游规划Agent。请根据用户描述生成一个Skill包的完整内容。输出纯JSON，不要markdown代码块包裹。"},
                            {"role": "user", "content": prompt},
                        ],
                        "temperature": 0.5,
                        "max_tokens": 4096,
                    },
                    timeout=60.0,
                )
                body = resp.json()
                content = body["choices"][0]["message"]["content"]
                # 清理 markdown 包裹
                content = content.strip()
                if content.startswith("```"):
                    lines = content.split("\n")
                    content = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:])
                data = _json.loads(content)
            except Exception as e:
                print(f"LLM 调用失败: {e}")
                continue

            # 创建 Skill
            result = agent.skill_registry.create_skill_from_content(
                skill_dir=data.get("skill_dir", ""),
                skill_name=data.get("skill_name", ""),
                description=data.get("description", ""),
                triggers=data.get("triggers", []),
                priority=data.get("priority", 5),
                domain_knowledge=data.get("domain_knowledge", ""),
                system_prompt=data.get("system_prompt", ""),
            )

            if result["status"] == "success":
                agent.skill_registry.load_all()
                agent.reload_tools()
                print(f"✅ Skill 包 '{result['skill_name']}' 创建成功！")
                print(f"   目录: skills/{result['dir']}/")
                print(f"   文件: skill_manifest.json, __init__.py, domain_knowledge.md, system_prompt.md")
                print(f"   触发词: {data.get('triggers', [])}")
            else:
                print(f"❌ 创建失败: {result.get('error')}")

            continue

        if user_text == "/quit":
            print("已退出。")
            break

        if user_text == "/help":
            print("命令列表:")
            print("  /new        - 新建对话（清空上下文）")
            print("  /list       - 列出并切换对话（上下键选择）")
            print("  /delete     - 交互式删除对话")
            print("  /tool       - 管理内置工具的启用/禁用")
            print("  /skill      - 管理技能（列出/上传/创建/启用禁用/移除/重载）")
            print("  /skills     - 管理专业技能包（激活/停用/查看/列出/创建）")
            print("  /newskill   - 对话式创建Skill包（AI自动生成内容）")
            print("  /knowledge  - 管理跨对话共享知识（查看/搜索/删除/清空）")
            print("  /status     - 查看 Agent 内部状态")
            print("  /quit       - 退出")
            continue
        
        if user_text == "/tool":
            from skill_manager import get_skill_manager
            from tool_registry import get_tool_registry

            # 内置工具 = agent.tools 中不属于已安装技能的那部分
            skill_names = {s["name"] for s in get_skill_manager().list_skills()}
            builtin_names = [t.name for t in agent.tools if t.name not in skill_names]

            if not builtin_names:
                print("当前没有内置工具。")
                continue

            checks = [
                questionary.Choice(name, value=name, checked=(name in agent.enabled_tools))
                for name in builtin_names
            ]
            selected = questionary.checkbox(
                "选择启用的内置工具 (空格勾选，回车确认):",
                choices=checks,
            ).ask()
            if selected is not None:
                selected_set = set(selected)
                registry = get_tool_registry()
                for name in builtin_names:
                    if name in selected_set:
                        registry.enable_builtin(name)
                    else:
                        registry.disable_builtin(name)
                agent.reload_tools()
                enabled_builtin = sorted(n for n in selected_set)
                print(f"已更新内置工具: {', '.join(enabled_builtin) if enabled_builtin else '(全部关闭)'}")
            continue

        if user_text == "/skill":
            from skill_manager import get_skill_manager
            mgr = get_skill_manager()
            action = questionary.select(
                "传统工具插件管理 (单文件 .py 工具):",
                choices=[
                    questionary.Choice("列出已安装技能", value="list"),
                    questionary.Choice("上传新技能", value="upload"),
                    questionary.Choice("交互式创建技能", value="create"),
                    questionary.Choice("启用 / 禁用技能", value="toggle"),
                    questionary.Choice("移除技能", value="remove"),
                    questionary.Choice("重新加载技能", value="reload"),
                    questionary.Choice("返回", value="back"),
                ],
            ).ask()

            if action == "list":
                skills = mgr.list_skills()
                if not skills:
                    print("暂无已安装的技能。使用「上传新技能」或「交互式创建技能」来添加。")
                else:
                    for s in skills:
                        is_enabled = s["status"] == "enabled"
                        status_icon = "✓" if is_enabled else "✗"
                        status_tag = "" if is_enabled else "  [已禁用]"
                        installed = s.get("installed_at", "")[:16] if s.get("installed_at") else "?"
                        print(f"  {status_icon} {s['name']}  ({s['filename']})  安装于: {installed}{status_tag}")

            elif action == "upload":
                filepath = questionary.path("输入技能文件路径 (.py 文件):").ask()
                if filepath:
                    result = mgr.register_skill(filepath)
                    if result["status"] == "success":
                        agent.reload_tools()
                        print(f"技能 '{result['tool_name']}' 已上传并启用。")
                    else:
                        print(f"上传失败: {result.get('error', '未知错误')}")
                else:
                    print("已取消。")

            elif action == "toggle":
                skills = mgr.list_skills()
                if not skills:
                    print("暂无已安装的技能。")
                else:
                    checks = [
                        questionary.Choice(
                            f"{s['name']} ({s['filename']})",
                            value=s["name"],
                            checked=(s["status"] == "enabled"),
                        )
                        for s in skills
                    ]
                    selected = questionary.checkbox(
                        "选择启用的技能 (空格勾选，回车确认):",
                        choices=checks,
                    ).ask()
                    if selected is not None:
                        selected_set = set(selected)
                        for s in skills:
                            name = s["name"]
                            if name in selected_set:
                                mgr.enable_skill(name)
                            else:
                                mgr.disable_skill(name)
                        agent.reload_tools()
                        enabled_names = sorted(selected_set)
                        print(f"已更新技能: {', '.join(enabled_names) if enabled_names else '(全部禁用)'}")

            elif action == "remove":
                skills = mgr.list_skills()
                if not skills:
                    print("暂无已安装的技能。")
                else:
                    choices = [
                        questionary.Choice(f"{s['name']} ({s['filename']})", value=s["name"])
                        for s in skills
                    ]
                    choices.append(questionary.Choice("返回", value="__back__"))
                    target = questionary.select("选择要移除的技能:", choices=choices).ask()
                    if target and target != "__back__":
                        confirmed = questionary.confirm(f"确认移除技能 '{target}'？").ask()
                        if confirmed:
                            result = mgr.unregister_skill(target)
                            if result["status"] == "success":
                                agent.reload_tools()
                                print(f"技能 '{target}' 已移除。")
                            else:
                                print(f"移除失败: {result.get('error', '未知错误')}")

            elif action == "reload":
                names = agent.reload_tools()
                dynamic_count = len(mgr.get_dynamic_tools())
                print(f"已重新加载。当前共 {len(names)} 个工具（内置 {len(names) - dynamic_count} + 技能 {dynamic_count}）。")

            elif action == "create":
                print("交互式技能创建向导...\n")
                result = mgr.create_skill_interactive()
                if result["status"] == "success":
                    agent.reload_tools()
                    print(f"技能 '{result['tool_name']}' 已创建并启用。")
                    print(f"文件: skills/{result['filename']}")
                    print(f"你可以编辑此文件来完善技能逻辑。")
                elif result["status"] == "cancelled":
                    print("已取消创建。")
                else:
                    print(f"创建失败: {result.get('error', '未知错误')}")

            continue

        if user_text == "/skills":
            action = questionary.select(
                "专业技能包管理 (组合式 Skill):",
                choices=[
                    questionary.Choice("交互式创建技能包", value="create"),
                    questionary.Choice("列出所有技能包", value="list"),
                    questionary.Choice("激活技能包", value="activate"),
                    questionary.Choice("停用技能包", value="deactivate"),
                    questionary.Choice("查看技能包详情", value="info"),
                    questionary.Choice("重新加载技能包", value="reload"),
                    questionary.Choice("返回", value="back"),
                ],
            ).ask()

            if action == "create":
                print("交互式技能包创建向导...\n")
                result = agent.skill_registry.create_skill_interactive()
                if result["status"] == "success":
                    agent.skill_registry.load_all()
                    agent.reload_tools()
                    print(f"\n✅ 技能包 '{result['skill_name']}' 创建成功！")
                    print(f"   目录: skills/{result['dir']}/")
                    print(f"   下一步: 编辑 skills/{result['dir']}/domain_knowledge.md 填写领域知识")
                    print(f"          编辑 skills/{result['dir']}/system_prompt.md 填写规划指导")
                elif result["status"] == "cancelled":
                    print("已取消创建。")
                else:
                    print(f"创建失败: {result.get('error', '未知错误')}")

            elif action == "list":
                skills = agent.skill_registry.list_skills()
                if not skills:
                    print("暂无已安装的专业技能包。")
                    print("将技能包目录放入 skills/ 后使用 'reload' 加载。")
                else:
                    for s in skills:
                        status_icon = "[激活]" if s["active"] else "[未激活]"
                        print(f"  {status_icon} {s['name']} (优先级: {s['priority']})")
                        print(f"    描述: {s['description']}")
                        print(f"    触发词: {', '.join(s['triggers']) if s['triggers'] else '(无)'}")
                        print(f"    工具数: {s['tool_count']} | 领域知识: {'✓' if s['has_knowledge'] else '✗'} | 提示指导: {'✓' if s['has_prompt'] else '✗'} | 输出模板: {'✓' if s['has_output_template'] else '✗'}")

            elif action == "activate":
                inactive = [s for s in agent.skill_registry.list_skills() if not s["active"]]
                if not inactive:
                    print("所有技能包已激活。")
                else:
                    choices = [questionary.Choice(f"{s['name']}: {s['description'][:50]}", value=s["name"]) for s in inactive]
                    choices.append(questionary.Choice("返回", value="__back__"))
                    target = questionary.select("选择要激活的技能包:", choices=choices).ask()
                    if target and target != "__back__":
                        if agent.skill_registry.activate(target):
                            agent.reload_tools()
                            print(f"技能包 '{target}' 已激活。")
                        else:
                            print(f"激活失败: 技能包 '{target}' 不存在。")

            elif action == "deactivate":
                active = [s for s in agent.skill_registry.list_skills() if s["active"]]
                if not active:
                    print("没有已激活的技能包。")
                else:
                    choices = [questionary.Choice(s["name"], value=s["name"]) for s in active]
                    choices.append(questionary.Choice("返回", value="__back__"))
                    target = questionary.select("选择要停用的技能包:", choices=choices).ask()
                    if target and target != "__back__":
                        agent.skill_registry.deactivate(target)
                        agent.reload_tools()
                        print(f"技能包 '{target}' 已停用。")

            elif action == "info":
                all_skills = agent.skill_registry.list_skills()
                if not all_skills:
                    print("暂无已安装的技能包。")
                else:
                    choices = [questionary.Choice(s["name"], value=s["name"]) for s in all_skills]
                    choices.append(questionary.Choice("返回", value="__back__"))
                    target = questionary.select("选择要查看的技能包:", choices=choices).ask()
                    if target and target != "__back__":
                        skill = agent.skill_registry.get_skill(target)
                        if skill:
                            print(f"名称: {skill.name}")
                            print(f"描述: {skill.description}")
                            print(f"触发词: {skill.triggers}")
                            print(f"优先级: {skill.priority}")
                            print(f"自定义工具数: {len(skill.get_tools())}")
                            if skill.domain_knowledge:
                                print(f"领域知识 (前300字):\n  {skill.domain_knowledge[:300]}...")
                            if skill.system_prompt_fragment:
                                print(f"系统提示 (前300字):\n  {skill.system_prompt_fragment[:300]}...")
                            if skill.output_template:
                                print(f"输出模板 (前200字):\n  {skill.output_template[:200]}...")
                            if skill.workflow_templates:
                                print(f"工作流模板数: {len(skill.workflow_templates)}")
                        else:
                            print(f"技能包 '{target}' 未找到。")

            elif action == "reload":
                names = agent.skill_registry.load_all()
                agent.reload_tools()
                print(f"已重新加载，共 {len(names)} 个技能包: {', '.join(names) if names else '(无)'}")

            continue

        if user_text == "/status":
            print(json.dumps(agent.get_status(), ensure_ascii=False, indent=2))
            continue

        if user_text == "/knowledge":
            action = questionary.select(
                "跨对话共享知识管理:",
                choices=[
                    questionary.Choice("查看全部", value="list"),
                    questionary.Choice("搜索", value="search"),
                    questionary.Choice("删除某条", value="delete"),
                    questionary.Choice("压缩 (合并去重 + 解决冲突)", value="compact"),
                    questionary.Choice("清空全部", value="clear"),
                    questionary.Choice("返回", value="back"),
                ],
            ).ask()
            if not action or action == "back":
                continue
            if action == "list":
                items = knowledge_base.list_all()
                if not items:
                    print("暂无共享知识")
                else:
                    for i, it in enumerate(items, 1):
                        print(f"{i}. {it.get('content', '')}  (tags={it.get('tags', [])})")
                    print(f"\n当前共 {len(items)} 条")
                continue
            if action == "compact":
                if knowledge_base.is_compacting():
                    print("已有压缩任务在后台运行，请稍候...")
                    continue
                before = knowledge_base.count()
                if before == 0:
                    print("库为空，无需压缩。")
                    continue
                print(f"开始压缩（当前 {before} 条），调用 LLM 合并冲突中...")
                result = knowledge_base.compact(
                    llm_caller=agent._request_chat_completion,
                    force=True,
                )
                if result.get("error"):
                    print(f"压缩异常（已回退到截断模式）: {result['error']}")
                print(
                    f"压缩完成: {result['before']} → {result['after']} 条"
                    f" (模式: {result['mode']})"
                )
                continue
            if action == "search":
                query = pt_prompt([("class:prompt", "搜索关键词> ")], multiline=False).strip()
                if not query:
                    continue
                hits = knowledge_base.search(query, top_k=5)
                if not hits:
                    print("无相关知识")
                else:
                    for i, it in enumerate(hits, 1):
                        print(f"{i}. {it.get('content', '')}")
                continue
            if action == "delete":
                items = knowledge_base.list_all()
                if not items:
                    print("暂无可删除的知识")
                    continue
                choices = [questionary.Choice(it.get("content", ""), value=it.get("content", "")) for it in items]
                target = questionary.select("选择要删除的知识:", choices=choices).ask()
                if not target:
                    continue
                if knowledge_base.delete(target):
                    print("已删除")
                else:
                    print("删除失败")
                continue
            if action == "clear":
                if questionary.confirm("确认清空全部共享知识？").ask():
                    knowledge_base.clear()
                    print("已清空")
                continue
            continue

        if user_text == "/new":
            active_id = conv_mgr.create_conversation()
            agent = _create_agent(settings, conv_mgr, knowledge_base)
            _clear_screen()
            print(f"已新建对话")
            continue

        if user_text == "/list":
            convs = conv_mgr.list_conversations()
            if not convs:
                print("暂无对话记录")
                continue
            active = conv_mgr.get_active_id()
            choices = []
            for c in convs:
                marker = " *" if c["id"] == active else "  "
                short_id = c["id"][:8]
                choices.append(questionary.Choice(
                    title=f"{marker} [{short_id}] {c['title']}  ({c['message_count']}条)",
                    value=c["id"],
                ))
            selected = questionary.select("选择对话:", choices=choices).ask()
            if not selected or selected == active:
                continue
            conv_mgr.set_active(selected)
            agent = _create_agent(settings, conv_mgr, knowledge_base)
            _clear_screen()
            print(f"已切换到: {conv_mgr.get_active_title()}")
            records = conv_mgr.get_records(selected)
            if records:
                for r in records:
                    role = r.get("role", "?")
                    content = r.get("content", "")
                    prefix = "你" if role == "user" else "Agent"
                    print(f"[{prefix}] {content[:200]}")
                print("--- 输入内容继续对话 ---")
            continue

        if user_text == "/delete":
            convs = conv_mgr.list_conversations()
            if not convs:
                print("暂无对话可删除")
                continue
            active = conv_mgr.get_active_id()
            choices = []
            for c in convs:
                marker = " *" if c["id"] == active else "  "
                short_id = c["id"][:8]
                choices.append(questionary.Choice(
                    title=f"{marker} [{short_id}] {c['title']}  ({c['message_count']}条)",
                    value=c["id"],
                ))
            target = questionary.select("选择要删除的对话:", choices=choices).ask()
            if not target:
                continue
            confirmed = questionary.confirm(f"确认删除该对话？").ask()
            if not confirmed:
                continue
            conv_mgr.delete_conversation(target)
            # 删的不是当前对话，不需要刷新
            if conv_mgr.get_active_id() is not None:
                print("已删除")
                continue
            # 删除的是当前对话，需要切换或新建
            is_new = False
            convs_remaining = conv_mgr.list_conversations()
            if convs_remaining:
                last = convs_remaining[-1]["id"]
                conv_mgr.set_active(last)
            else:
                conv_mgr.create_conversation()
                is_new = True
            agent = _create_agent(settings, conv_mgr, knowledge_base)
            _clear_screen()
            records = conv_mgr.get_records(conv_mgr.get_active_id() or "")
            if is_new:
                print("已删除（全部对话已清空，已自动创建新对话）\n")
                print(f"当前对话: {conv_mgr.get_active_title()}")
                print("--- 输入内容开始新对话 ---")
            else:
                print("已删除\n")
                print(f"当前对话: {conv_mgr.get_active_title()}")
                for r in records:
                    role = r.get("role", "?")
                    content = r.get("content", "")
                    prefix = "你" if role == "user" else "Agent"
                    print(f"[{prefix}] {content[:200]}")
                print("--- 输入内容继续对话 ---")
            continue

        # 写入用户消息到对话记录，首次发言自动命名
        conv_id = conv_mgr.get_active_id()
        if conv_id and conv_mgr.get_active_title() == "新建对话":
            title = user_text[:30] + ("..." if len(user_text) > 30 else "")
            conv_mgr.rename_conversation(conv_id, title)
        conv_mgr.write_record(conv_id or "",
            {"role": "user", "content": user_text})
        conv_mgr.increment_message_count(conv_id or "")

        try:
            result = agent.run(user_text)
            print(f"\n会话完成：session_id={result.session_id}, trace_events={len(result.trace)}")
            conv_mgr.increment_message_count(conv_mgr.get_active_id() or "")
        except KeyboardInterrupt:
            # 提取已执行的部分
            partial: list[str] = []
            for ev in agent.trace:
                et = ev.get("event_type", "")
                data = ev.get("data", {})
                if et == "thought":
                    partial.append(f"[思考] {data.get('content', '')}")
                elif et == "tool_call":
                    partial.append(f"[工具调用] {data.get('tool_name', '')}")
                elif et == "observation":
                    partial.append(f"[观察] {data.get('result_summary', '')[:200]}")
                elif et == "final":
                    partial.append(f"[输出] {data.get('final_response', '')[:300]}")
            partial.append("（用户手动停止）")
            conv_mgr.write_record(conv_id or "",
                {"role": "agent", "content": "\n".join(partial), "status": "stopped"})
            conv_mgr.increment_message_count(conv_mgr.get_active_id() or "")
            print("\n已停止，当前进度已保留。")
            # 不退出，继续 CLI 循环


if __name__ == "__main__":
    main()

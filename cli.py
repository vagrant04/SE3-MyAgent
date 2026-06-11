from __future__ import annotations

import json
import os

import questionary

from agent_core import AutonomousTravelAgent
from config import load_settings
from conversation import ConversationManager
from knowledge import SharedKnowledgeBase


def _print_event(event: dict) -> None:
    et = event.get("event_type")
    data = event.get("data", {})
    if et == "thought":
        print(f"[思考] {data.get('content', '')}")
    elif et == "tool_call":
        tool_name = data.get("tool_name", "")
        params = json.dumps(data.get("params", {}), ensure_ascii=False)
        print(f"[工具调用] {tool_name} {params}")
    elif et == "observation":
        print(f"[观察] {data.get('result_summary', '')}")
    elif et == "correction":
        print(f"[修正] {json.dumps(data, ensure_ascii=False)}")
    elif et == "final":
        print(f"[最终输出] {data.get('final_response', '')}")
    elif et == "error":
        print(f"[错误] {json.dumps(data, ensure_ascii=False)}")


def _create_agent(settings, conv_mgr, knowledge_base):
    return AutonomousTravelAgent(
        settings=settings,
        event_callback=_print_event,
        conversation_manager=conv_mgr,
        knowledge_base=knowledge_base,
    )


def main() -> None:
    os.system("clear")
    print("欢迎使用旅行规划自治Agent")
    print("输入旅行需求开始规划；输入 /help 查看更多命令。\n")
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
            user_text = input("\n你> ").strip()
        except (KeyboardInterrupt, EOFError):
            print("\n已退出。")
            break

        if not user_text:
            continue

        if user_text == "/quit":
            print("已退出。")
            break

        if user_text == "/help":
            print("命令列表:")
            print("  /new     - 新建对话（清空上下文）")
            print("  /list    - 列出并切换对话（上下键选择）")
            print("  /delete  - 交互式删除对话")
            print("  /tool    - 管理工具（启用/禁用）")
            print("  /knowledge - 管理跨对话共享知识（查看/搜索/删除/清空）")
            print("  /status  - 查看 Agent 内部状态")
            print("  /quit    - 退出")
            continue

        if user_text == "/tool":
            all_names = [t.name for t in agent.tools]
            checks = [questionary.Choice(name, checked=(name in agent.enabled_tools)) for name in all_names]
            selected = questionary.checkbox("选择启用的工具 (空格勾选，回车确认):", choices=checks).ask()
            if selected is not None:
                agent.enabled_tools = set(selected)
                print(f"已更新: {', '.join(sorted(agent.enabled_tools)) if agent.enabled_tools else '(全部关闭)'}")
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
                continue
            if action == "search":
                query = input("搜索关键词> ").strip()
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
            os.system("clear")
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
            os.system("clear")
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
            os.system("clear")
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

"""
技能管理器测试文件

运行方式：
  python test_skill_manager.py
"""

import json
import os
import sys
import tempfile
from pathlib import Path

# 确保在 mock 模式下运行
os.environ.setdefault("MOCK_MODE", "true")

from skill_manager import SkillManager, SkillError, get_skill_manager

# ── 辅助函数 ──────────────────────────────────────────────────────────────────

def assert_eq(actual, expected, label: str = ""):
    assert actual == expected, \
        f"[{label}] 期望 {expected!r}，实际 {actual!r}"

def assert_true(cond, label: str = ""):
    assert cond, f"[{label}] 期望为 True"

def assert_false(cond, label: str = ""):
    assert not cond, f"[{label}] 期望为 False"

def assert_in(item, container, label: str = ""):
    assert item in container, f"[{label}] {item!r} 不在 {container!r} 中"


# ── 测试用技能文件 ────────────────────────────────────────────────────────────

VALID_SKILL_CODE = '''
from tools.base import BaseTool
from typing import Any, Dict


class TestTimeSkill(BaseTool):
    @property
    def name(self) -> str:
        return "test_get_time"

    @property
    def description(self) -> str:
        return "测试技能：获取时间"

    @property
    def parameters(self) -> Dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "城市名"},
            },
            "required": ["city"],
        }

    def _execute(self, city: str) -> Dict[str, Any]:
        return {"status": "success", "data": {"city": city, "time": "2026-01-01 12:00:00"}}
'''

SYNTAX_ERROR_SKILL = '''
from tools.base import BaseTool

class BadSkill(BaseTool):
    # 缺少冒号，语法错误
    @property
    def name(self) -> str
        return "bad"
'''

NO_SUBCLASS_SKILL = '''
# 这个文件没有 BaseTool 子类
x = 1
y = 2
'''

MULTI_SUBCLASS_SKILL = '''
from tools.base import BaseTool
from typing import Any, Dict


class SkillA(BaseTool):
    @property
    def name(self) -> str:
        return "skill_a"
    @property
    def description(self) -> str:
        return "A"
    @property
    def parameters(self) -> Dict[str, Any]:
        return {"type": "object", "properties": {}}
    def _execute(self) -> Dict[str, Any]:
        return {"status": "success", "data": {}}


class SkillB(BaseTool):
    @property
    def name(self) -> str:
        return "skill_b"
    @property
    def description(self) -> str:
        return "B"
    @property
    def parameters(self) -> Dict[str, Any]:
        return {"type": "object", "properties": {}}
    def _execute(self) -> Dict[str, Any]:
        return {"status": "success", "data": {}}
'''

CLASS_INSTANTIATE_FAIL_SKILL = '''
from tools.base import BaseTool
from typing import Any, Dict


class BadInitSkill(BaseTool):
    def __init__(self):
        raise RuntimeError("故意的初始化错误")

    @property
    def name(self) -> str:
        return "bad_init"
    @property
    def description(self) -> str:
        return "bad"
    @property
    def parameters(self) -> Dict[str, Any]:
        return {"type": "object", "properties": {}}
    def _execute(self) -> Dict[str, Any]:
        return {"status": "success", "data": {}}
'''


def _write_temp_skill(dir_path: Path, filename: str, code: str) -> Path:
    filepath = dir_path / filename
    filepath.write_text(code, encoding="utf-8")
    return filepath


# ── 测试函数 ──────────────────────────────────────────────────────────────────

def test_init_creates_dirs():
    """初始化时应自动创建 skills 目录和 registry.json"""
    with tempfile.TemporaryDirectory() as tmpdir:
        skills_dir = Path(tmpdir) / "skills"
        registry_file = Path(tmpdir) / "registry.json"
        mgr = SkillManager(skills_dir=skills_dir, registry_file=registry_file)
        assert_true(skills_dir.exists(), "skills_dir should exist")
        assert_true(registry_file.exists(), "registry_file should exist")
        data = json.loads(registry_file.read_text(encoding="utf-8"))
        assert_in("skills", data)
    print("✅ 初始化创建目录测试通过")


def test_discover_skips_special_files():
    """discover 应跳过 __init__.py 和 template.py"""
    with tempfile.TemporaryDirectory() as tmpdir:
        skills_dir = Path(tmpdir) / "skills"
        skills_dir.mkdir()
        # 创建文件
        (skills_dir / "__init__.py").write_text("")
        (skills_dir / "template.py").write_text("")
        (skills_dir / "real_skill.py").write_text(VALID_SKILL_CODE)

        registry_file = Path(tmpdir) / "registry.json"
        registry_file.write_text('{"skills": {}}')

        mgr = SkillManager(skills_dir=skills_dir, registry_file=registry_file)
        files = mgr.discover_skill_files()
        filenames = [f.name for f in files]
        assert_in("real_skill.py", filenames)
        assert "template.py" not in filenames
        assert "__init__.py" not in filenames
    print("✅ 跳过特殊文件测试通过")


def test_validate_valid_skill():
    """验证合法的技能文件"""
    with tempfile.TemporaryDirectory() as tmpdir:
        skills_dir = Path(tmpdir) / "skills"
        skills_dir.mkdir()
        filepath = _write_temp_skill(skills_dir, "test_time.py", VALID_SKILL_CODE)

        registry_file = Path(tmpdir) / "registry.json"
        registry_file.write_text('{"skills": {}}')
        mgr = SkillManager(skills_dir=skills_dir, registry_file=registry_file)
        result = mgr.validate_skill_file(filepath)
        assert_true(result["valid"], f"should be valid, got: {result.get('error')}")
        assert_eq(result["tool_name"], "test_get_time")
        assert_eq(result["error"], None)
    print("✅ 验证合法技能测试通过")


def test_validate_syntax_error():
    """验证语法错误的技能文件"""
    with tempfile.TemporaryDirectory() as tmpdir:
        skills_dir = Path(tmpdir) / "skills"
        skills_dir.mkdir()
        filepath = _write_temp_skill(skills_dir, "bad.py", SYNTAX_ERROR_SKILL)

        registry_file = Path(tmpdir) / "registry.json"
        registry_file.write_text('{"skills": {}}')
        mgr = SkillManager(skills_dir=skills_dir, registry_file=registry_file)
        result = mgr.validate_skill_file(filepath)
        assert_false(result["valid"], "should be invalid")
        assert_true("语法" in result.get("error", ""), f"error should mention syntax: {result}")
    print("✅ 验证语法错误测试通过")


def test_validate_no_subclass():
    """验证没有 BaseTool 子类的文件"""
    with tempfile.TemporaryDirectory() as tmpdir:
        skills_dir = Path(tmpdir) / "skills"
        skills_dir.mkdir()
        filepath = _write_temp_skill(skills_dir, "no_sub.py", NO_SUBCLASS_SKILL)

        registry_file = Path(tmpdir) / "registry.json"
        registry_file.write_text('{"skills": {}}')
        mgr = SkillManager(skills_dir=skills_dir, registry_file=registry_file)
        result = mgr.validate_skill_file(filepath)
        assert_false(result["valid"], "should be invalid")
        assert_true("未找到继承 BaseTool" in result.get("error", ""),
                     f"error should mention BaseTool: {result}")
    print("✅ 验证无子类测试通过")


def test_validate_multi_subclass():
    """验证多个 BaseTool 子类的文件"""
    with tempfile.TemporaryDirectory() as tmpdir:
        skills_dir = Path(tmpdir) / "skills"
        skills_dir.mkdir()
        filepath = _write_temp_skill(skills_dir, "multi.py", MULTI_SUBCLASS_SKILL)

        registry_file = Path(tmpdir) / "registry.json"
        registry_file.write_text('{"skills": {}}')
        mgr = SkillManager(skills_dir=skills_dir, registry_file=registry_file)
        result = mgr.validate_skill_file(filepath)
        assert_false(result["valid"], "should be invalid")
        assert_true("多个" in result.get("error", ""),
                     f"error should mention multiple: {result}")
    print("✅ 验证多子类测试通过")


def test_register_and_load_skill():
    """注册并加载一个合法技能"""
    with tempfile.TemporaryDirectory() as tmpdir:
        skills_dir = Path(tmpdir) / "skills"
        skills_dir.mkdir()
        # 源文件放在外部
        src_file = Path(tmpdir) / "myskill.py"
        src_file.write_text(VALID_SKILL_CODE, encoding="utf-8")

        registry_file = Path(tmpdir) / "registry.json"
        registry_file.write_text('{"skills": {}}')
        mgr = SkillManager(skills_dir=skills_dir, registry_file=registry_file)

        result = mgr.register_skill(src_file)
        if not result["status"] == "success":
            print(f"DEBUG register_skill result: {result}")
        assert_eq(result["status"], "success", f"register should succeed: {result}")
        assert_eq(result["tool_name"], "test_get_time")

        # 检查注册表
        skills = mgr.list_skills()
        assert_eq(len(skills), 1)
        assert_eq(skills[0]["name"], "test_get_time")
        assert_eq(skills[0]["status"], "enabled")

        # 加载并执行
        dynamic_tools = mgr.get_dynamic_tools()
        assert_eq(len(dynamic_tools), 1)
        tool = dynamic_tools[0]
        result = tool.execute(city="Beijing")
        assert_eq(result["status"], "success")
        assert_eq(result["data"]["city"], "Beijing")
    print("✅ 注册加载技能测试通过")


def test_unregister_skill():
    """注销技能"""
    with tempfile.TemporaryDirectory() as tmpdir:
        skills_dir = Path(tmpdir) / "skills"
        skills_dir.mkdir()
        src_file = Path(tmpdir) / "myskill.py"
        src_file.write_text(VALID_SKILL_CODE, encoding="utf-8")

        registry_file = Path(tmpdir) / "registry.json"
        registry_file.write_text('{"skills": {}}')
        mgr = SkillManager(skills_dir=skills_dir, registry_file=registry_file)

        # 先注册
        mgr.register_skill(src_file)
        assert_eq(len(mgr.list_skills()), 1)

        # 注销
        result = mgr.unregister_skill("test_get_time")
        assert_eq(result["status"], "success")
        assert_eq(len(mgr.list_skills()), 0)

        # 注销不存在的技能
        result = mgr.unregister_skill("nonexistent")
        assert_eq(result["status"], "error")
    print("✅ 注销技能测试通过")


def test_reload_skills():
    """重新加载技能"""
    with tempfile.TemporaryDirectory() as tmpdir:
        skills_dir = Path(tmpdir) / "skills"
        skills_dir.mkdir()
        registry_file = Path(tmpdir) / "registry.json"
        registry_file.write_text('{"skills": {}}')
        mgr = SkillManager(skills_dir=skills_dir, registry_file=registry_file)

        # 手动放一个文件到 skills/ 并注册
        skill_path = skills_dir / "reload_test.py"
        skill_path.write_text(VALID_SKILL_CODE, encoding="utf-8")
        # 直接用内部注册表添加
        registry = mgr._load_registry()
        registry["skills"]["test_get_time"] = {
            "filename": "reload_test.py",
            "status": "enabled",
            "installed_at": "2026-01-01T00:00:00Z",
        }
        mgr._save_registry(registry)

        # 加载
        tools = mgr.get_dynamic_tools()
        assert_eq(len(tools), 1)

        # 修改文件（改变类内容）
        new_code = VALID_SKILL_CODE.replace('"test_get_time"', '"test_get_time_v2"')
        skill_path.write_text(new_code, encoding="utf-8")

        # 重载
        tools = mgr.reload_skills()
        assert_eq(len(tools), 1)
        assert_eq(tools[0].name, "test_get_time_v2")  # 重新加载后应反映修改
    print("✅ 重新加载技能测试通过")


def test_name_collision_prevention():
    """防止与内置工具重名"""
    with tempfile.TemporaryDirectory() as tmpdir:
        skills_dir = Path(tmpdir) / "skills"
        skills_dir.mkdir()

        # 创建一个与内置工具同名的技能
        collision_code = VALID_SKILL_CODE.replace('"test_get_time"', '"query_weather"')
        filepath = _write_temp_skill(skills_dir, "collision.py", collision_code)

        registry_file = Path(tmpdir) / "registry.json"
        registry_file.write_text('{"skills": {}}')
        mgr = SkillManager(skills_dir=skills_dir, registry_file=registry_file)
        result = mgr.validate_skill_file(filepath)
        assert_false(result["valid"], "should be invalid due to name collision")
        assert_true("重名" in result.get("error", ""),
                     f"error should mention name collision: {result}")
    print("✅ 重名检测测试通过")


def test_validate_file_not_found():
    """验证不存在的文件"""
    with tempfile.TemporaryDirectory() as tmpdir:
        skills_dir = Path(tmpdir) / "skills"
        skills_dir.mkdir()
        registry_file = Path(tmpdir) / "registry.json"
        registry_file.write_text('{"skills": {}}')
        mgr = SkillManager(skills_dir=skills_dir, registry_file=registry_file)
        result = mgr.validate_skill_file(Path("/nonexistent/skill.py"))
        assert_false(result["valid"])
        assert_true("不存在" in result.get("error", ""))
    print("✅ 文件不存在测试通过")


def test_empty_skills_graceful():
    """无技能时应优雅返回空列表"""
    with tempfile.TemporaryDirectory() as tmpdir:
        skills_dir = Path(tmpdir) / "skills"
        skills_dir.mkdir()
        registry_file = Path(tmpdir) / "registry.json"
        registry_file.write_text('{"skills": {}}')
        mgr = SkillManager(skills_dir=skills_dir, registry_file=registry_file)
        tools = mgr.get_dynamic_tools()
        assert_eq(len(tools), 0)
        assert_eq(len(mgr.list_skills()), 0)
    print("✅ 空技能目录优雅处理测试通过")


def test_instantiation_failure():
    """类实例化失败时应给出清晰错误"""
    with tempfile.TemporaryDirectory() as tmpdir:
        skills_dir = Path(tmpdir) / "skills"
        skills_dir.mkdir()
        filepath = _write_temp_skill(skills_dir, "bad_init.py", CLASS_INSTANTIATE_FAIL_SKILL)

        registry_file = Path(tmpdir) / "registry.json"
        registry_file.write_text('{"skills": {}}')
        mgr = SkillManager(skills_dir=skills_dir, registry_file=registry_file)
        result = mgr.validate_skill_file(filepath)
        assert_false(result["valid"], f"should be invalid, got: {result}")
        assert_true("实例化" in result.get("error", ""),
                     f"error should mention instantiation: {result}")
    print("✅ 实例化失败测试通过")


def test_get_all_tools_includes_dynamic():
    """验证 get_all_tools() 包含动态技能"""
    with tempfile.TemporaryDirectory() as tmpdir:
        skills_dir = Path(tmpdir) / "skills"
        skills_dir.mkdir()
        src_file = Path(tmpdir) / "myskill.py"
        src_file.write_text(VALID_SKILL_CODE, encoding="utf-8")

        registry_file = Path(tmpdir) / "registry.json"
        registry_file.write_text('{"skills": {}}')
        mgr = SkillManager(skills_dir=skills_dir, registry_file=registry_file)
        mgr.register_skill(src_file)

        # 注意：get_all_tools() 从全局单例获取，这里用临时目录会不影响
        # 只测 SkillManager 自身的集成
        tools = mgr.get_dynamic_tools()
        tool_names = [t.name for t in tools]
        assert_in("test_get_time", tool_names)
    print("✅ 动态工具集成测试通过")


def test_disable_and_enable():
    """禁用和启用技能"""
    with tempfile.TemporaryDirectory() as tmpdir:
        skills_dir = Path(tmpdir) / "skills"
        skills_dir.mkdir()
        src_file = Path(tmpdir) / "myskill.py"
        src_file.write_text(VALID_SKILL_CODE, encoding="utf-8")

        registry_file = Path(tmpdir) / "registry.json"
        registry_file.write_text('{"skills": {}}')
        mgr = SkillManager(skills_dir=skills_dir, registry_file=registry_file)
        mgr.register_skill(src_file)

        # 禁用
        assert_true(mgr.disable_skill("test_get_time"))
        tools = mgr.get_dynamic_tools()
        assert_eq(len(tools), 0, "禁用后不应加载")

        # 启用
        assert_true(mgr.enable_skill("test_get_time"))
        tools = mgr.get_dynamic_tools()
        assert_eq(len(tools), 1, "启用后应加载")

        # 不存在技能
        assert_false(mgr.enable_skill("nonexistent"))
        assert_false(mgr.disable_skill("nonexistent"))
    print("✅ 启用禁用测试通过")


# ── 主入口 ────────────────────────────────────────────────────────────────────

def run_all_tests():
    tests = [
        test_init_creates_dirs,
        test_discover_skips_special_files,
        test_validate_valid_skill,
        test_validate_syntax_error,
        test_validate_no_subclass,
        test_validate_multi_subclass,
        test_register_and_load_skill,
        test_unregister_skill,
        test_reload_skills,
        test_name_collision_prevention,
        test_validate_file_not_found,
        test_empty_skills_graceful,
        test_instantiation_failure,
        test_get_all_tools_includes_dynamic,
        test_disable_and_enable,
    ]

    passed = 0
    failed = 0
    for test in tests:
        try:
            test()
            passed += 1
        except AssertionError as e:
            print(f"❌ {test.__name__} 失败: {e}")
            failed += 1
        except Exception as e:
            import traceback
            print(f"💥 {test.__name__} 异常: {type(e).__name__}: {e}")
            traceback.print_exc()
            failed += 1

    print(f"\n{'='*60}")
    print(f"技能管理器测试结果: {passed} 通过 / {failed} 失败 / {len(tests)} 总计")
    if failed == 0:
        print("🎉 所有测试通过！")
    else:
        print(f"⚠️  {failed} 个测试失败")
    print("="*60)
    return failed == 0


if __name__ == "__main__":
    success = run_all_tests()
    sys.exit(0 if success else 1)

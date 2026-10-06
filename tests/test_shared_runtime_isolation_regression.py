"""共享 Runtime 多租户隔离——真实注册表集成回归测试（方案第 4/7/10 节）。

与 ``test_runtime_isolation.py``（用 fake registry 验证代理语义）不同，本文件
用**真实** ``FunctionToolManager`` / ``StarHandlerRegistry`` + 模块级
``SessionScopedProxy``（``llm_tools`` / ``star_handlers_registry``）验证：

- 回归 1：A/B 注册同名 LLM 工具 foo；B unregister 不得删 A 的 foo；
  activate/deactivate 互不影响。
- 回归 2：Registry isolation——A 的 handler 不出现在 B，反之亦然。
- 回归 5：Unload isolation——A 卸载（清空其 registry/session）后 B 仍正常。
- 回归 8：Plugin identity——身份从当前 PluginSession 派生（plugin_id 为准），
  不依赖进程级全局 / bridge 绑定身份。

隔离边界：仅验证「逻辑级插件归属」，不宣称解释器级隔离（sys.modules /
sys.path / C 扩展由 python-grpc 进程级隔离承担）。
"""
import os
import sys
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from astrbot._bridge.host import current_plugin_identity  # noqa: E402
from astrbot._runtime.context import (  # noqa: E402
    get_current_plugin_id,
    reset_current_session,
    set_current_session,
)
from astrbot._runtime.registry import PluginSession  # noqa: E402
from astrbot.core.provider.func_tool_manager import llm_tools  # noqa: E402
from astrbot.core.star.star_handler import (  # noqa: E402
    StarHandlerMetadata,
    star_handlers_registry,
)
from astrbot.core.star.star import star_map, star_registry  # noqa: E402


def _make_session(pid: str, name: str) -> PluginSession:
    """构造一个初始化了独立 registry 的 PluginSession（模拟共享 Runtime 加载）。"""
    s = PluginSession(plugin_id=pid, plugin_name=name)
    s.init_scoped_registries()
    return s


def _handler(full_name: str, module_path: str) -> StarHandlerMetadata:
    return StarHandlerMetadata(
        event_type=None,
        handler_full_name=full_name,
        handler_name=full_name,
        handler_module_path=module_path,
        handler=lambda *a, **k: None,
    )


class TestLLMToolIsolationReal(unittest.TestCase):
    """回归 1：真实 FunctionToolManager 的 A/B LLM 工具隔离。"""

    def test_same_named_tool_b_unregister_keeps_a(self):
        a = _make_session("plug_a", "A")
        b = _make_session("plug_b", "B")

        tok_a = set_current_session(a)
        try:
            llm_tools.add_func("foo", [], "tool from A", lambda: "A")
            self.assertEqual(llm_tools.get_func_by_name("foo").handler(), "A")
        finally:
            reset_current_session(tok_a)

        tok_b = set_current_session(b)
        try:
            llm_tools.add_func("foo", [], "tool from B", lambda: "B")
            # B 的 foo 是 B 的 handler
            self.assertEqual(llm_tools.get_func_by_name("foo").handler(), "B")
        finally:
            reset_current_session(tok_b)

        # A 的 foo 未被 B 覆盖/删除
        tok_a = set_current_session(a)
        try:
            self.assertEqual(llm_tools.get_func_by_name("foo").handler(), "A")
            # B unregister foo → 只删 B 的
            tok_b = set_current_session(b)
            try:
                llm_tools.remove_func("foo")
                self.assertIsNone(llm_tools.get_func_by_name("foo"))
            finally:
                reset_current_session(tok_b)
            # 回到 A：foo 仍在
            self.assertIsNotNone(llm_tools.get_func_by_name("foo"))
            self.assertEqual(llm_tools.get_func_by_name("foo").handler(), "A")
        finally:
            reset_current_session(tok_a)

    def test_activate_deactivate_isolation(self):
        a = _make_session("plug_a", "A")
        b = _make_session("plug_b", "B")
        for s in (a, b):
            tok = set_current_session(s)
            try:
                llm_tools.add_func("foo", [], "x", lambda: 1)
            finally:
                reset_current_session(tok)

        tok_a = set_current_session(a)
        try:
            llm_tools.deactivate("foo")
            self.assertFalse(llm_tools.get_func_by_name("foo").active)
            # B 的 foo 仍处于激活（默认）状态，不受 A deactivate 影响
            tok_b = set_current_session(b)
            try:
                self.assertTrue(llm_tools.get_func_by_name("foo").active)
            finally:
                reset_current_session(tok_b)
        finally:
            reset_current_session(tok_a)


class TestRegistryIsolationReal(unittest.TestCase):
    """回归 2：真实 StarHandlerRegistry / star_map 的 A/B 隔离。"""

    def test_handler_isolation(self):
        a = _make_session("plug_a", "A")
        b = _make_session("plug_b", "B")
        ha = _handler("A_cmd", "data.plugins.plug_a")
        hb = _handler("B_cmd", "data.plugins.plug_b")

        tok_a = set_current_session(a)
        try:
            star_handlers_registry.append(ha)
            star_map["data.plugins.plug_a"] = "meta_a"
        finally:
            reset_current_session(tok_a)
        tok_b = set_current_session(b)
        try:
            star_handlers_registry.append(hb)
            star_map["data.plugins.plug_b"] = "meta_b"
        finally:
            reset_current_session(tok_b)

        # A 只见自己的 handler 与 star_map
        tok_a = set_current_session(a)
        try:
            names = {h.handler_full_name for h in star_handlers_registry.all()}
            self.assertEqual(names, {"A_cmd"})
            self.assertIn("data.plugins.plug_a", star_map)
            self.assertNotIn("data.plugins.plug_b", star_map)
        finally:
            reset_current_session(tok_a)

        # B 只见自己的
        tok_b = set_current_session(b)
        try:
            names = {h.handler_full_name for h in star_handlers_registry.all()}
            self.assertEqual(names, {"B_cmd"})
        finally:
            reset_current_session(tok_b)

        # 移除 A 的 handler 不影响 B
        tok_a = set_current_session(a)
        try:
            star_handlers_registry.remove(ha)
        finally:
            reset_current_session(tok_a)
        tok_b = set_current_session(b)
        try:
            self.assertEqual(len(star_handlers_registry.all()), 1)
        finally:
            reset_current_session(tok_b)


class TestProviderRegistryIsolation(unittest.TestCase):
    """provider 适配器注册（register_provider_adapter）的 A/B 隔离。

    插件经装饰器注册 provider 适配器属于**插件运行时状态**：A 注册的 B 不可见、
    B 可用同名注册且不覆盖 A、A 卸载不影响 B。框架内置能力映射
    （provider.provider_cls_map）保持全局，不在此测试范围。
    """

    def setUp(self):
        from astrbot.core.provider.register import (
            provider_cls_map,
            provider_registry,
        )

        self.provider_registry = provider_registry
        self.provider_cls_map = provider_cls_map

    def test_same_named_provider_isolated(self):
        from astrbot.core.provider.register import register_provider_adapter

        a = _make_session("id_a", "A")
        b = _make_session("id_b", "B")

        tok = set_current_session(a)
        try:
            @register_provider_adapter("foo", "provider from A")
            class _A:  # noqa: N801
                pass

            self.assertIn("foo", self.provider_cls_map)
            self.assertEqual(self.provider_cls_map["foo"].desc, "provider from A")
            self.assertEqual(len(self.provider_registry), 1)
        finally:
            reset_current_session(tok)

        # B 注册同名 "foo"：不冲突（各自独立），且不覆盖 A。
        tok = set_current_session(b)
        try:
            @register_provider_adapter("foo", "provider from B")
            class _B:  # noqa: N801
                pass

            self.assertEqual(self.provider_cls_map["foo"].desc, "provider from B")
            self.assertEqual(len(self.provider_registry), 1)
        finally:
            reset_current_session(tok)

        # 回到 A：仍是 A 的注册，未被 B 覆盖。
        tok = set_current_session(a)
        try:
            self.assertEqual(self.provider_cls_map["foo"].desc, "provider from A")
        finally:
            reset_current_session(tok)

        # A 卸载（清空其 registry）不影响 B。
        a.provider_registry.clear()
        a.provider_cls_map.clear()
        tok = set_current_session(b)
        try:
            self.assertIn("foo", self.provider_cls_map)
        finally:
            reset_current_session(tok)


class TestUnloadIsolationReal(unittest.TestCase):
    """回归 5：A 卸载（清空 registry）后 B 仍正常工作。"""

    def test_unload_a_keeps_b(self):
        a = _make_session("plug_a", "A")
        b = _make_session("plug_b", "B")

        for s, tag in ((a, "A"), (b, "B")):
            tok = set_current_session(s)
            try:
                llm_tools.add_func("foo", [], tag, lambda t=tag: t)
                star_handlers_registry.append(
                    _handler(f"{tag}_cmd", f"data.plugins.{tag}")
                )
            finally:
                reset_current_session(tok)

        # 模拟 unload A：清空 A 的 session registry（不触碰 B）
        tok_a = set_current_session(a)
        try:
            a.llm_tools.func_list.clear()
            star_handlers_registry.clear()
        finally:
            reset_current_session(tok_a)

        tok_b = set_current_session(b)
        try:
            self.assertEqual(llm_tools.get_func_by_name("foo").handler(), "B")
            self.assertEqual(len(star_handlers_registry.all()), 1)
        finally:
            reset_current_session(tok_b)


class TestConfigPluginIDRouting(unittest.TestCase):
    """config RPC 按 plugin_id 路由（多租户精确归属）。

    - `_tenant_plugin_id()` 从当前 PluginSession 派生（不依赖插件传参）；
    - `HostBridge.get_config/set_config` 在 shared session 下把 plugin_id
      写进请求（plugin_name 仅作兼容/展示，不再是路由依据）；
    - 无 session（单插件 grpc）→ plugin_id 为空，宿主回退旧行为。
    """

    def _bridge(self, stub):
        from astrbot._bridge.host import HostBridge

        b = object.__new__(HostBridge)
        b._lock = threading.Lock()
        b._stub = stub
        b.plugin_name = "legacy"
        b.ensure_connected = lambda attempts=1: True
        return b

    def test_tenant_id_follows_session(self):
        from astrbot._bridge.host import HostBridge

        b = object.__new__(HostBridge)
        b.plugin_name = "legacy"
        a = _make_session("id_a", "A")
        tok = set_current_session(a)
        try:
            self.assertEqual(b._tenant_plugin_id(), "id_a")
        finally:
            reset_current_session(tok)
        # 单插件进程 / 无 session → 空（宿主回退按名，保持旧行为）
        self.assertEqual(b._tenant_plugin_id(), "")

    def test_get_config_sends_plugin_id(self):
        from astrbot._bridge.gen import plugin_pb2

        captured = {}

        class _Stub:
            def GetConfig(self, req, timeout=None):
                captured["id"] = req.plugin_id
                captured["name"] = req.plugin_name
                return plugin_pb2.GetConfigResponse(config_json=b"{}")

        b = self._bridge(_Stub())
        a = _make_session("id_a", "A")
        tok = set_current_session(a)
        try:
            b.get_config("A")
        finally:
            reset_current_session(tok)
        self.assertEqual(captured["id"], "id_a")
        self.assertEqual(captured["name"], "A")

    def test_set_config_sends_plugin_id(self):
        from astrbot._bridge.gen import plugin_pb2

        captured = {}

        class _Stub:
            def SetConfig(self, req, timeout=None):
                captured["id"] = req.plugin_id
                captured["name"] = req.plugin_name
                return plugin_pb2.Empty()

        b = self._bridge(_Stub())
        a = _make_session("id_a", "A")
        tok = set_current_session(a)
        try:
            self.assertTrue(b.set_config("A", {"x": 1}))
        finally:
            reset_current_session(tok)
        self.assertEqual(captured["id"], "id_a")
        self.assertEqual(captured["name"], "A")


class TestPluginIdentity(unittest.TestCase):
    """回归 8：身份从当前 PluginSession 派生（plugin_id 为准）。"""

    def test_identity_follows_session(self):
        a = _make_session("plug_a", "A")
        b = _make_session("plug_b", "B")

        tok_a = set_current_session(a)
        try:
            self.assertEqual(current_plugin_identity(), ("plug_a", "A"))
            self.assertEqual(get_current_plugin_id(), "plug_a")
        finally:
            reset_current_session(tok_a)

        tok_b = set_current_session(b)
        try:
            self.assertEqual(current_plugin_identity(), ("plug_b", "B"))
            self.assertEqual(get_current_plugin_id(), "plug_b")
        finally:
            reset_current_session(tok_b)

        # 无 session → 回退 bridge（未初始化时为空）。
        self.assertEqual(get_current_plugin_id(), "")


if __name__ == "__main__":
    unittest.main(verbosity=2)

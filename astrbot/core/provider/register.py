"""Provider 注册（Go 宿主兼容运行时，对齐本体 provider/register）。

- `llm_tools`：LLM 函数工具注册表实例（re-export
  `astrbot.core.provider.func_tool_manager.llm_tools`，同一对象）；
- `register_provider_adapter`：提供商适配器注册装饰器（宿主 Provider 由
  Go 侧实现，本装饰器仅记录元数据，不注册到宿主）。
"""
from __future__ import annotations

from dataclasses import asdict
from typing import Callable

from astrbot.core import logger
from astrbot.core.provider.entities import ProviderMetaData, ProviderType
from astrbot.core.provider.func_tool_manager import (  # noqa: F401  re-export
    FuncCall,
    llm_tools,
)

# 插件自注册的 provider 适配器是**插件运行时状态**（插件经
# register_provider_adapter 写入，同名适配器不应跨插件冲突/互相可见），
# 故按 SessionScopedProxy 路由到当前 PluginSession 的独立实例；单插件进程
# （无 session）回退模块级全局，行为与旧版一致。
#
# 注意：这与 astrbot.core.provider.provider.provider_cls_map 不同——后者是
# **框架内置能力映射**（chat_completion/tts/... → 内置类），属全局元数据，
# 不按租户隔离。
from astrbot._runtime.context import resolve_session_scoped  # noqa: E402
from astrbot._runtime.proxy import SessionScopedProxy  # noqa: E402

_global_provider_registry: list[ProviderMetaData] = []
_global_provider_cls_map: dict[str, ProviderMetaData] = {}

provider_registry = SessionScopedProxy(
    lambda: resolve_session_scoped("provider_registry", None),
    _global_provider_registry,
    name="provider_registry",
)
"""通过装饰器注册的 Provider 适配器（session-scoped；宿主 Provider 由 Go 实现）"""
provider_cls_map = SessionScopedProxy(
    lambda: resolve_session_scoped("provider_cls_map", None),
    _global_provider_cls_map,
    name="provider_cls_map",
)
"""Provider 类型名称 → ProviderMetaData 映射（session-scoped）"""


def register_provider_adapter(
    provider_type_name: str,
    desc: str,
    provider_type: ProviderType = ProviderType.CHAT_COMPLETION,
    default_config_tmpl: dict | None = None,
    provider_display_name: str | None = None,
):
    """注册提供商适配器的带参装饰器（SDK 本地记录，宿主侧不注册）。"""

    def decorator(cls):
        if provider_type_name in provider_cls_map:
            raise ValueError(
                f"检测到大模型提供商适配器 {provider_type_name} 已经注册，"
                "可能发生了大模型提供商适配器类型命名冲突。",
            )

        if default_config_tmpl:
            if "type" not in default_config_tmpl:
                default_config_tmpl["type"] = provider_type_name
            if "enable" not in default_config_tmpl:
                default_config_tmpl["enable"] = False
            if "id" not in default_config_tmpl:
                default_config_tmpl["id"] = provider_type_name

        pm = ProviderMetaData(
            id="default",
            model=None,
            type=provider_type_name,
            desc=desc,
            provider_type=provider_type,
            cls_type=cls,
            default_config_tmpl=default_config_tmpl,
            provider_display_name=provider_display_name,
        )
        provider_registry.append(pm)
        provider_cls_map[provider_type_name] = pm
        logger.debug("Model provider registered (SDK local): %s", provider_type_name)
        return cls

    return decorator


__all__ = [
    "FuncCall",
    "llm_tools",
    "provider_cls_map",
    "provider_registry",
    "register_provider_adapter",
]
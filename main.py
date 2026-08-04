from __future__ import annotations

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest
from astrbot.api.star import Context, Star


PLUGIN_MARK_BLOCKED = "astrbot_plugin_group_llm_guard_blocked"
COMMAND_FILTER_CLASS_NAMES = {"CommandFilter", "CommandGroupFilter"}


class GroupLLMGuard(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config

    @filter.on_llm_request(priority=10_000)
    async def block_group_llm_chat(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        """Block LLM requests from groups NOT in the whitelist, unless the user is in the user whitelist, or they come from commands."""
        group_id = self._group_id(event)
        if not group_id:
            return

        # 群在白名单中，放行
        if self._is_group_enabled(event, group_id):
            return

        # 用户在白名单中，即使群不在白名单也放行
        if self._is_user_enabled(event):
            return

        if self._allow_command_llm() and self._is_command_event(event):
            return

        event.set_extra(PLUGIN_MARK_BLOCKED, True)
        notice = str(self.config.get("blocked_reply", "") or "").strip()
        if notice:
            await event.send(event.plain_result(notice))

        logger.info(
            "GroupLLMGuard blocked LLM chat: group=%s user=%s umo=%s prompt=%s",
            group_id,
            self._user_id(event),
            event.unified_msg_origin,
            (getattr(req, "prompt", "") or "")[:80],
        )
        event.stop_event()

    @filter.command_group("groupllm", alias={"群llm", "gllm"})
    def groupllm(self):
        """管理指定群聊的 LLM 聊天开关。"""
        pass

    @filter.permission_type(filter.PermissionType.ADMIN)
    @groupllm.command("on", alias={"enable", "开启"})
    async def enable_group_llm(self, event: AstrMessageEvent, group_id: str = ""):
        """将当前群或指定群加入 LLM 白名单。"""
        target_group = self._resolve_group_arg(event, group_id)
        if not target_group:
            yield event.plain_result("请在群聊中使用，或追加群号：/groupllm on <群号>")
            return

        enabled_groups = self._enabled_groups()
        if target_group not in enabled_groups:
            enabled_groups.append(target_group)
            self._set_enabled_groups(enabled_groups)

        yield event.plain_result(f"已允许群 {target_group} 使用 LLM 聊天。/ 指令不受影响。")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @groupllm.command("off", alias={"disable", "关闭"})
    async def disable_group_llm(self, event: AstrMessageEvent, group_id: str = ""):
        """将当前群或指定群移出 LLM 白名单。"""
        target_group = self._resolve_group_arg(event, group_id)
        if not target_group:
            yield event.plain_result("请在群聊中使用，或追加群号：/groupllm off <群号>")
            return

        enabled_groups = [gid for gid in self._enabled_groups() if gid != target_group]
        self._set_enabled_groups(enabled_groups)

        yield event.plain_result(f"已禁止群 {target_group} 使用 LLM 聊天。")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @groupllm.command("status", alias={"状态"})
    async def group_llm_status(self, event: AstrMessageEvent, group_id: str = ""):
        """查看当前群或指定群的 LLM 聊天状态。"""
        target_group = self._resolve_group_arg(event, group_id)
        if not target_group:
            yield event.plain_result("请在群聊中使用，或追加群号：/groupllm status <群号>")
            return

        status = "开启" if target_group in self._enabled_groups() else "关闭"
        yield event.plain_result(f"群 {target_group} 的 LLM 聊天当前为：{status}")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @groupllm.command("list", alias={"列表"})
    async def list_enabled_groups(self, event: AstrMessageEvent):
        """列出白名单中允许 LLM 聊天的群。"""
        enabled_groups = self._enabled_groups()
        if not enabled_groups:
            yield event.plain_result("当前白名单为空，所有群聊的 LLM 均被拦截。")
            return

        yield event.plain_result("允许 LLM 聊天的群（白名单）：\n" + "\n".join(enabled_groups))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @groupllm.command("useron", alias={"用户开启", "uon"})
    async def enable_user_llm(self, event: AstrMessageEvent, user_id: str = ""):
        """将指定用户加入用户白名单。"""
        target_user = str(user_id).strip()
        if not target_user:
            yield event.plain_result("请指定用户 ID：/groupllm useron <用户ID>")
            return

        enabled_users = self._enabled_users()
        if target_user not in enabled_users:
            enabled_users.append(target_user)
            self._set_enabled_users(enabled_users)

        yield event.plain_result(f"已允许用户 {target_user} 使用 LLM 聊天。/ 指令不受影响。")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @groupllm.command("useroff", alias={"用户关闭", "uoff"})
    async def disable_user_llm(self, event: AstrMessageEvent, user_id: str = ""):
        """将指定用户移出用户白名单。"""
        target_user = str(user_id).strip()
        if not target_user:
            yield event.plain_result("请指定用户 ID：/groupllm useroff <用户ID>")
            return

        enabled_users = [uid for uid in self._enabled_users() if uid != target_user]
        self._set_enabled_users(enabled_users)

        yield event.plain_result(f"已禁止用户 {target_user} 使用 LLM 聊天。")

    @filter.permission_type(filter.PermissionType.ADMIN)
    @groupllm.command("userlist", alias={"用户列表", "ulist"})
    async def list_enabled_users(self, event: AstrMessageEvent):
        """列出用户白名单。"""
        enabled_users = self._enabled_users()
        if not enabled_users:
            yield event.plain_result("当前用户白名单为空。")
            return

        yield event.plain_result("允许 LLM 聊天的用户（白名单）：\n" + "\n".join(enabled_users))

    def _enabled_groups(self) -> list[str]:
        groups = self.config.get("enabled_group_ids", [])
        if not isinstance(groups, list):
            return []
        return [str(group).strip() for group in groups if str(group).strip()]

    def _set_enabled_groups(self, groups: list[str]) -> None:
        seen: set[str] = set()
        normalized_groups: list[str] = []
        for group in groups:
            normalized = str(group).strip()
            if normalized and normalized not in seen:
                normalized_groups.append(normalized)
                seen.add(normalized)

        self.config["enabled_group_ids"] = normalized_groups
        self.config.save_config()

    def _enabled_users(self) -> list[str]:
        users = self.config.get("enabled_user_ids", [])
        if not isinstance(users, list):
            return []
        return [str(user).strip() for user in users if str(user).strip()]

    def _set_enabled_users(self, users: list[str]) -> None:
        seen: set[str] = set()
        normalized_users: list[str] = []
        for user in users:
            normalized = str(user).strip()
            if normalized and normalized not in seen:
                normalized_users.append(normalized)
                seen.add(normalized)

        self.config["enabled_user_ids"] = normalized_users
        self.config.save_config()

    def _is_user_enabled(self, event: AstrMessageEvent) -> bool:
        user_id = self._user_id(event)
        if not user_id:
            return False
        enabled_users = set(self._enabled_users())
        candidates = {
            user_id,
            f"{event.get_platform_name()}:{user_id}",
            f"{event.get_platform_id()}:{user_id}",
        }
        return any(candidate in enabled_users for candidate in candidates if candidate)

    def _allow_command_llm(self) -> bool:
        return bool(self.config.get("allow_command_llm", True))

    def _group_id(self, event: AstrMessageEvent) -> str:
        return str(event.get_group_id() or "").strip()

    def _user_id(self, event: AstrMessageEvent) -> str:
        sender = getattr(event, "get_sender_id", None)
        if callable(sender):
            return str(sender() or "").strip()
        return str(getattr(event, "sender_id", "") or "").strip()

    def _resolve_group_arg(self, event: AstrMessageEvent, group_id: str) -> str:
        return str(group_id or self._group_id(event) or "").strip()

    def _is_group_enabled(self, event: AstrMessageEvent, group_id: str) -> bool:
        enabled_groups = set(self._enabled_groups())
        candidates = {
            group_id,
            event.session_id,
            event.unified_msg_origin,
            f"{event.get_platform_name()}:{group_id}",
            f"{event.get_platform_id()}:{group_id}",
        }
        return any(candidate in enabled_groups for candidate in candidates if candidate)

    def _is_command_event(self, event: AstrMessageEvent) -> bool:
        activated_handlers = event.get_extra("activated_handlers", []) or []
        for handler in activated_handlers:
            for event_filter in getattr(handler, "event_filters", []) or []:
                if type(event_filter).__name__ in COMMAND_FILTER_CLASS_NAMES:
                    return True
        return False

    async def terminate(self) -> None:
        logger.info("GroupLLMGuard terminated.")

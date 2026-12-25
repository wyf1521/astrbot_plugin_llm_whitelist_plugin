import json
import os
import random
import re
import traceback

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.provider import ProviderRequest
from astrbot.api.star import Context, Star, StarTools

try:
    from astrbot.api.web import error_response, json_response, request
except ImportError:
    try:
        from quart import jsonify
        from quart import request as _quart_request

        class _LegacyRequestProxy:
            async def json(self, default=None):
                data = await _quart_request.get_json(silent=True)
                if data is None:
                    return {} if default is None else default
                return data

        request = _LegacyRequestProxy()

        def json_response(payload):
            return jsonify(payload)

        def error_response(message, status_code=400):
            return jsonify({"error": message}), status_code

    except ImportError:
        error_response = None
        json_response = None
        request = None

PLUGIN_NAME = "astrbot_plugin_llm_whitelist_plugin"
DEFAULT_SELF_RATE = 0.3
PLUGIN_MARK_BLOCKED = "astrbot_plugin_group_llm_guard_blocked"
COMMAND_FILTER_CLASS_NAMES = {"CommandFilter", "CommandGroupFilter"}
USER_RATE_TEMPLATE_KEY = "reply_rate"


class LLMWhitelistReplyPlugin(Star):
    def __init__(self, context: Context, config: dict):
        super().__init__(context)
        self.config = config
        self.state_path = self._init_state_path()
        self._skip_cache_key = None
        self._skip_patterns = []
        self.state = self._load_state()
        self._migrate_user_rates()
        self._register_web_apis()

    # ---------- 数据与配置 ----------

    def _init_state_path(self):
        try:
            try:
                data_dir = StarTools.get_data_dir(PLUGIN_NAME)
            except TypeError:
                data_dir = StarTools.get_data_dir()
        except Exception:
            logger.error(f"LLM 白名单与主动回复插件：获取插件数据目录失败，数据将无法持久化\n{traceback.format_exc()}")
            return None
        return os.path.join(str(data_dir), "state.json")

    def _save_config(self):
        try:
            self.config.save_config()
        except Exception:
            logger.error(f"LLM 白名单与主动回复插件：保存配置失败\n{traceback.format_exc()}")

    @staticmethod
    def _to_rate(value):
        if isinstance(value, bool):
            return None
        try:
            rate = float(value)
        except (TypeError, ValueError):
            return None
        if not 0 <= rate <= 1:
            return None
        return rate

    @staticmethod
    def _clean_id(value):
        if value is None or isinstance(value, bool):
            return ""
        text = str(value).strip()
        if text == "*":
            return ""
        return text

    def _clean_rate_map(self, raw):
        result = {}
        if not isinstance(raw, dict):
            return result
        for key, value in raw.items():
            key = self._clean_id(key)
            if not key:
                continue
            rate = self._to_rate(value)
            if rate is not None:
                result[key] = rate
        return result

    def _clean_user_map(self, raw):
        result = {}
        if not isinstance(raw, dict):
            return result
        for group_id, users in raw.items():
            group_id = self._clean_id(group_id)
            if not group_id:
                continue
            cleaned = self._clean_rate_map(users)
            if cleaned:
                result[group_id] = cleaned
        return result

    def _clean_self_map(self, raw):
        result = {}
        if not isinstance(raw, dict):
            return result
        for group_id, users in raw.items():
            group_id = self._clean_id(group_id)
            if not group_id or not isinstance(users, dict):
                continue
            for user_id, entry in users.items():
                user_id = self._clean_id(user_id)
                if not user_id or not isinstance(entry, dict):
                    continue
                rate = self._to_rate(entry.get("rate"))
                if rate is None:
                    continue
                result.setdefault(group_id, {})[user_id] = {
                    "enabled": bool(entry.get("enabled", False)) and rate > 0,
                    "rate": rate,
                }
        return result

    def _get_skip_patterns(self):
        raw = self.config.get("regex_commands", [])
        if isinstance(raw, dict):
            raw = list(raw.values())
        if not isinstance(raw, list):
            raw = []
        key = tuple(str(item) for item in raw)
        if key == self._skip_cache_key:
            return self._skip_patterns
        patterns = []
        for item in raw:
            if not isinstance(item, str) or not item.strip():
                continue
            try:
                patterns.append(re.compile(item))
            except re.error:
                logger.warning(f"LLM 白名单与主动回复插件：无效的正则表达式 {item!r}，已忽略")
        self._skip_cache_key = key
        self._skip_patterns = patterns
        return patterns

    def _load_state(self):
        state = {"groups": {}, "users": {}, "self": {}}
        if self.state_path and os.path.exists(self.state_path):
            try:
                with open(self.state_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if not isinstance(data, dict):
                    raise ValueError("数据文件根节点必须为 JSON 对象")
                state["groups"] = self._clean_rate_map(data.get("groups"))
                state["users"] = self._clean_user_map(data.get("users"))
                state["self"] = self._clean_self_map(data.get("self"))
            except Exception:
                logger.error(f"LLM 白名单与主动回复插件：读取数据文件失败，已备份为 .bak\n{traceback.format_exc()}")
                try:
                    os.replace(self.state_path, self.state_path + ".bak")
                except OSError:
                    pass

        legacy = self.config.get("active_reply_rates")
        if isinstance(legacy, dict):
            migrated = False
            for group_id, rate in self._clean_rate_map(legacy.get("groups")).items():
                if group_id not in state["groups"]:
                    state["groups"][group_id] = rate
                    migrated = True
            for group_id, users in self._clean_user_map(legacy.get("users")).items():
                for user_id, rate in users.items():
                    if user_id not in state["users"].get(group_id, {}):
                        state["users"].setdefault(group_id, {})[user_id] = rate
                        migrated = True
            if migrated:
                self._save_state(state)
            self.config.pop("active_reply_rates", None)
            self._save_config()

        return state

    def _save_state(self, state=None):
        if not self.state_path:
            return
        data = self.state if state is None else state
        try:
            os.makedirs(os.path.dirname(self.state_path), exist_ok=True)
            tmp_path = self.state_path + ".tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            os.replace(tmp_path, self.state_path)
        except Exception:
            logger.error(f"LLM 白名单与主动回复插件：保存数据失败\n{traceback.format_exc()}")

    @property
    def plugin_enabled(self):
        return bool(self.config.get("plugin_enabled", True))

    def _default_self_rate(self):
        rate = self._to_rate(self.config.get("self_enable_default_rate", DEFAULT_SELF_RATE))
        return DEFAULT_SELF_RATE if rate is None else rate

    def _parse_user_rate_entries(self, raw):
        result = []
        if not isinstance(raw, list):
            return result
        seen = set()
        for item in raw:
            if not isinstance(item, dict):
                continue
            group_id = self._clean_id(item.get("group_id"))
            user_id = self._clean_id(item.get("user_id"))
            rate = self._to_rate(item.get("rate"))
            if not group_id or not user_id or rate is None:
                continue
            key = (group_id, user_id)
            if key in seen:
                continue
            seen.add(key)
            result.append((group_id, user_id, rate))
        return result

    def _dump_user_rate_entries(self, entries):
        return [
            {
                "__template_key": USER_RATE_TEMPLATE_KEY,
                "group_id": group_id,
                "user_id": user_id,
                "rate": rate,
            }
            for group_id, user_id, rate in entries
        ]

    def _user_rate_map(self):
        result = {}
        for group_id, user_id, rate in self._parse_user_rate_entries(
            self.config.get("user_reply_rates", [])
        ):
            result.setdefault(group_id, {})[user_id] = rate
        return result

    def _set_user_rate(self, group_id, user_id, rate):
        entries = self._parse_user_rate_entries(self.config.get("user_reply_rates", []))
        for index, (gid, uid, _) in enumerate(entries):
            if gid == group_id and uid == user_id:
                entries[index] = (group_id, user_id, rate)
                break
        else:
            entries.append((group_id, user_id, rate))
        self.config["user_reply_rates"] = self._dump_user_rate_entries(entries)
        self._save_config()

    def _remove_user_rate(self, group_id, user_id):
        entries = self._parse_user_rate_entries(self.config.get("user_reply_rates", []))
        kept = [entry for entry in entries if not (entry[0] == group_id and entry[1] == user_id)]
        if len(kept) == len(entries):
            return False
        self.config["user_reply_rates"] = self._dump_user_rate_entries(kept)
        self._save_config()
        return True

    def _migrate_user_rates(self):
        legacy = self._clean_user_map(self.state.get("users"))
        existing = {
            (group_id, user_id)
            for group_id, user_id, _ in self._parse_user_rate_entries(
                self.config.get("user_reply_rates", [])
            )
        }
        entries = self._parse_user_rate_entries(self.config.get("user_reply_rates", []))
        changed = False
        for group_id, users in legacy.items():
            for user_id, rate in users.items():
                if (group_id, user_id) not in existing:
                    entries.append((group_id, user_id, rate))
                    changed = True
        if changed:
            self.config["user_reply_rates"] = self._dump_user_rate_entries(entries)
            self._save_config()
        if self.state.get("users"):
            self.state["users"] = {}
            self._save_state()

    # ---------- 群聊 / 用户 LLM 白名单 ----------

    @filter.on_llm_request(priority=10_000)
    async def block_group_llm_chat(
        self, event: AstrMessageEvent, req: ProviderRequest
    ) -> None:
        """拦截非白名单群聊的 LLM 请求，白名单用户与允许的指令除外。"""
        group_id = self._group_id(event)
        if not group_id:
            return
        if self._is_llm_allowed(event):
            return

        event.set_extra(PLUGIN_MARK_BLOCKED, True)
        event.stop_event()
        notice = str(self.config.get("blocked_reply", "") or "").strip()
        if notice:
            try:
                await event.send(event.plain_result(notice))
            except Exception as exc:
                logger.warning(
                    "LLM 白名单与主动回复插件：发送拦截提示失败，已继续拦截请求: %s",
                    exc,
                )

        logger.info(
            "GroupLLMGuard blocked LLM chat: group=%s user=%s umo=%s prompt=%s",
            group_id,
            self._user_id(event),
            event.unified_msg_origin,
            (getattr(req, "prompt", "") or "")[:80],
        )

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

    def _enabled_groups(self):
        groups = self.config.get("enabled_group_ids", [])
        if not isinstance(groups, list):
            return []
        result = []
        for group in groups:
            group_id = self._clean_id(group)
            if group_id and group_id not in result:
                result.append(group_id)
        return result

    def _set_enabled_groups(self, groups):
        seen = set()
        normalized_groups = []
        for group in groups:
            normalized = self._clean_id(group)
            if normalized and normalized not in seen:
                normalized_groups.append(normalized)
                seen.add(normalized)

        self.config["enabled_group_ids"] = normalized_groups
        self._save_config()

    def _enabled_users(self):
        users = self.config.get("enabled_user_ids", [])
        if not isinstance(users, list):
            return []
        result = []
        for user in users:
            user_id = self._clean_id(user)
            if user_id and user_id not in result:
                result.append(user_id)
        return result

    def _set_enabled_users(self, users):
        seen = set()
        normalized_users = []
        for user in users:
            normalized = self._clean_id(user)
            if normalized and normalized not in seen:
                normalized_users.append(normalized)
                seen.add(normalized)

        self.config["enabled_user_ids"] = normalized_users
        self._save_config()

    def _is_llm_allowed(self, event: AstrMessageEvent) -> bool:
        group_id = self._group_id(event)
        if not group_id:
            return True
        if self._is_group_enabled(event, group_id):
            return True
        if self._is_user_enabled(event):
            return True
        if self._allow_command_llm() and self._is_command_event(event):
            return True
        return False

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

    # ---------- 主动回复概率 ----------

    def _self_whitelist(self):
        raw = self.config.get("whitelist", [])
        if not isinstance(raw, list):
            return []
        result = []
        for item in raw:
            user_id = self._clean_id(item)
            if user_id and user_id not in result:
                result.append(user_id)
        return result

    def _self_context(self, event):
        group_id = str(event.get_group_id() or "").strip()
        user_id = str(event.get_sender_id() or "").strip()
        if not group_id:
            return None, None, "请在群聊中使用该命令。"
        if not user_id:
            return None, None, "无法获取你的用户ID。"
        if user_id not in self._self_whitelist():
            return None, None, "你不在自助管理白名单中，无法使用该命令。"
        return group_id, user_id, None

    def _inherited_rate(self, group_id, user_id):
        users = self._user_rate_map().get(group_id, {})
        if user_id in users:
            return users[user_id]
        return self.state["groups"].get(group_id, 0.0)

    def _resolve_rate(self, group_id, user_id):
        entry = self.state["self"].get(group_id, {}).get(user_id)
        if entry is not None:
            return entry["rate"] if entry.get("enabled") else 0.0
        return self._inherited_rate(group_id, user_id)

    def _describe_user_state(self, group_id, user_id):
        entry = self.state["self"].get(group_id, {}).get(user_id)
        if entry is not None:
            if entry.get("enabled"):
                return f"已开启（个人概率 {entry['rate']}）"
            if entry["rate"] > 0:
                return f"已关闭（个人开关优先于管理员/群设置，重新开启后概率为 {entry['rate']}）"
            return "已关闭（个人概率 0，重新开启将继承管理员/群设置或使用默认概率）"
        users = self._user_rate_map().get(group_id, {})
        if user_id in users:
            return f"未单独开关，当前使用管理员设置的概率 {users[user_id]}"
        if group_id in self.state["groups"]:
            return f"未单独开关，当前继承群回复概率 {self.state['groups'][group_id]}"
        return "未设置任何回复概率（不会主动回复）"

    async def _get_current_conversation(self, event):
        try:
            curr_cid = await self.context.conversation_manager.get_curr_conversation_id(
                event.unified_msg_origin
            )
            if not curr_cid:
                return None
            return await self.context.conversation_manager.get_conversation(
                event.unified_msg_origin, curr_cid
            )
        except Exception as e:
            logger.warning(f"LLM 白名单与主动回复插件：获取当前会话失败，将按新会话处理: {e}")
            return None

    @filter.command("设置群回复率")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def set_group_reply_rate(self, event: AstrMessageEvent, 群ID: str, 概率: float):
        """设置指定群聊的主动回复概率。"""
        group_id = str(群ID).strip()
        rate = self._to_rate(概率)
        if not group_id:
            yield event.plain_result("群ID不能为空")
            return
        if rate is None:
            yield event.plain_result("概率必须在0到1之间")
            return
        self.state["groups"][group_id] = rate
        self._save_state()
        yield event.plain_result(f"已设置群 {group_id} 的回复概率为 {rate}")

    @filter.command("设置用户回复率")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def set_user_reply_rate(self, event: AstrMessageEvent, 群ID: str, 用户ID: str, 概率: float):
        """设置指定群聊中某个用户的主动回复概率。"""
        group_id = str(群ID).strip()
        user_id = str(用户ID).strip()
        rate = self._to_rate(概率)
        if not group_id or not user_id:
            yield event.plain_result("群ID和用户ID不能为空")
            return
        if rate is None:
            yield event.plain_result("概率必须在0到1之间")
            return
        self._set_user_rate(group_id, user_id, rate)
        had_self = self.state["self"].get(group_id, {}).pop(user_id, None) is not None
        if not self.state["self"].get(group_id):
            self.state["self"].pop(group_id, None)
        self._save_state()
        msg = f"已设置群 {group_id} 中用户 {user_id} 的回复概率为 {rate}"
        if had_self:
            msg += "，并已清除该用户的个人设置"
        yield event.plain_result(msg)

    @filter.command("移除用户回复率")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def remove_user_reply_rate(self, event: AstrMessageEvent, 群ID: str, 用户ID: str):
        """移除某个用户的回复概率及其个人设置。"""
        group_id = str(群ID).strip()
        user_id = str(用户ID).strip()
        removed = self._remove_user_rate(group_id, user_id)
        self_users = self.state["self"].get(group_id, {})
        if user_id in self_users:
            del self_users[user_id]
            removed = True
            if not self_users:
                self.state["self"].pop(group_id, None)
        if not removed:
            yield event.plain_result("未找到该用户的回复概率设置")
            return
        self._save_state()
        yield event.plain_result(f"已移除群 {group_id} 中用户 {user_id} 的回复概率及个人设置")

    @filter.command("删除群回复率")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def delete_group_reply_rate(self, event: AstrMessageEvent, 群ID: str):
        """删除指定群聊的回复概率设置。"""
        group_id = str(群ID).strip()
        if group_id not in self.state["groups"]:
            yield event.plain_result("未找到该群的回复概率设置")
            return
        del self.state["groups"][group_id]
        self._save_state()
        yield event.plain_result(f"已删除群 {group_id} 的回复概率设置，该群下用户单独设置仍然保留")

    @filter.command("主动回复列表")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def list_reply_rates(self, event: AstrMessageEvent):
        """查看全部回复概率设置。"""
        lines = ["群回复概率："]
        if self.state["groups"]:
            lines.extend(f"群 {group_id}：{rate}" for group_id, rate in self.state["groups"].items())
        else:
            lines.append("未设置")

        lines.append("")
        lines.append("管理员设置的用户回复概率：")
        user_lines = [
            f"群 {group_id} 用户 {user_id}：{rate}"
            for group_id, users in self._user_rate_map().items()
            for user_id, rate in users.items()
        ]
        lines.extend(user_lines or ["未设置"])

        lines.append("")
        lines.append("白名单用户自助设置：")
        self_lines = []
        for group_id, users in self.state["self"].items():
            for user_id, entry in users.items():
                state_text = "已开启" if entry.get("enabled") else "已关闭"
                self_lines.append(f"群 {group_id} 用户 {user_id}：{state_text}（概率 {entry.get('rate')}）")
        lines.extend(self_lines or ["未设置"])

        yield event.plain_result("\n".join(lines))

    @filter.command("主动回复帮助")
    async def help(self, event: AstrMessageEvent):
        """查看 LLM 白名单与主动回复插件帮助。"""
        help_text = """LLM 白名单与主动回复插件帮助：

LLM 白名单管理（管理员，/groupllm 或 /群llm）：
- /groupllm on [群ID]：允许当前群或指定群使用 LLM 聊天
- /groupllm off [群ID]：禁止当前群或指定群使用 LLM 聊天
- /groupllm status [群ID]：查看群聊 LLM 开关状态
- /groupllm list：查看群白名单
- /groupllm useron <用户ID>：允许指定用户使用 LLM 聊天
- /groupllm useroff <用户ID>：禁止指定用户使用 LLM 聊天
- /groupllm userlist：查看用户 LLM 白名单

主动回复管理（管理员）：
- /设置群回复率 <群ID> <概率>：设置群聊的回复概率（0到1）
- /设置用户回复率 <群ID> <用户ID> <概率>：设置群内某用户的回复概率（0到1）
- /移除用户回复率 <群ID> <用户ID>：移除某用户的回复概率及其个人设置
- /删除群回复率 <群ID>：删除群聊的回复概率设置
- /开启主动回复：开启主动回复开关
- /关闭主动回复：关闭主动回复开关
- /白名单添加 <用户ID>：允许该用户自助管理自己的回复
- /白名单移除 <用户ID>：取消该用户的自助管理权限
- /白名单列表：查看自助管理白名单
- /主动回复列表：查看全部回复概率设置

所有用户可用：
- /主动回复帮助：查看本帮助
- /获取群ID：获取当前群ID和自己的用户ID

自助管理白名单用户可用（仅影响自己在当前群的设置）：
- /我的回复状态：查看自己在当前群的主动回复状态
- /开启我的回复：在当前群开启自己的主动回复
- /关闭我的回复：在当前群关闭自己的主动回复，优先于群设置
- /设置我的回复率 <概率>：设置自己在当前群的回复概率并开启

说明：主动回复仍受 LLM 白名单约束，非白名单群聊或非白名单用户不会触发主动回复。"""
        yield event.plain_result(help_text)

    @filter.command("获取群ID")
    async def get_group_id(self, event: AstrMessageEvent):
        """获取当前群ID和发送者用户ID。"""
        group_id = event.get_group_id()
        user_id = event.get_sender_id()
        if group_id:
            yield event.plain_result(f"当前群ID: {group_id}, 发送者用户ID: {user_id}")
        else:
            yield event.plain_result("这不是群聊消息，无法获取群ID。")

    @filter.command("开启主动回复")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def enable_plugin(self, event: AstrMessageEvent):
        """开启主动回复开关。"""
        self.config["plugin_enabled"] = True
        self._save_config()
        yield event.plain_result("主动回复已开启。")

    @filter.command("关闭主动回复")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def disable_plugin(self, event: AstrMessageEvent):
        """关闭主动回复开关。"""
        self.config["plugin_enabled"] = False
        self._save_config()
        yield event.plain_result("主动回复已关闭，LLM 白名单拦截仍然生效。")

    @filter.command("白名单添加")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def add_whitelist(self, event: AstrMessageEvent, 用户ID: str):
        """将用户加入自助管理白名单。"""
        user_id = str(用户ID).strip()
        if not user_id:
            yield event.plain_result("用户ID不能为空")
            return
        whitelist = self._self_whitelist()
        if user_id in whitelist:
            yield event.plain_result(f"用户 {user_id} 已在自助管理白名单中。")
            return
        whitelist.append(user_id)
        self.config["whitelist"] = whitelist
        self._save_config()
        yield event.plain_result(f"已将用户 {user_id} 加入自助管理白名单，该用户可在群聊中自助管理自己的主动回复。")

    @filter.command("白名单移除")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def remove_whitelist(self, event: AstrMessageEvent, 用户ID: str):
        """将用户移出自助管理白名单。"""
        user_id = str(用户ID).strip()
        whitelist = self._self_whitelist()
        if user_id not in whitelist:
            yield event.plain_result(f"用户 {user_id} 不在自助管理白名单中。")
            return
        whitelist.remove(user_id)
        self.config["whitelist"] = whitelist
        self._save_config()
        yield event.plain_result(
            f"已将用户 {user_id} 从自助管理白名单移除。\n"
            "该用户已有的个人回复设置仍会生效，如需清除请使用 /移除用户回复率 <群ID> <用户ID>。"
        )

    @filter.command("白名单列表")
    @filter.permission_type(filter.PermissionType.ADMIN)
    async def list_whitelist(self, event: AstrMessageEvent):
        """查看自助管理白名单。"""
        whitelist = self._self_whitelist()
        if not whitelist:
            yield event.plain_result("自助管理白名单为空。")
            return
        yield event.plain_result("自助管理白名单用户：\n" + "\n".join(whitelist))

    @filter.command("开启我的回复")
    async def enable_my_reply(self, event: AstrMessageEvent):
        """在当前群开启自己的主动回复。"""
        group_id, user_id, error = self._self_context(event)
        if error:
            yield event.plain_result(error)
            return
        if not self.plugin_enabled:
            yield event.plain_result("主动回复当前已被管理员关闭，暂时无法开启。")
            return
        users = self.state["self"].get(group_id, {})
        entry = users.get(user_id)
        if entry is None:
            inherited = self._inherited_rate(group_id, user_id)
            rate = inherited if inherited > 0 else self._default_self_rate()
            if rate <= 0:
                yield event.plain_result(
                    "当前没有可用的回复概率（默认概率为 0），请使用 /设置我的回复率 <0到1> 指定概率。"
                )
                return
            self.state["self"].setdefault(group_id, {})[user_id] = {
                "enabled": True,
                "rate": rate,
            }
            self._save_state()
            yield event.plain_result(f"已开启你在本群的主动回复，回复概率为 {rate}")
        elif entry.get("enabled"):
            yield event.plain_result(f"你在本群的主动回复已经是开启状态，回复概率为 {entry['rate']}")
        else:
            if entry["rate"] <= 0:
                inherited = self._inherited_rate(group_id, user_id)
                rate = inherited if inherited > 0 else self._default_self_rate()
                if rate <= 0:
                    yield event.plain_result(
                        "当前没有可用的回复概率（默认概率为 0），请使用 /设置我的回复率 <0到1> 指定概率。"
                    )
                    return
                entry["rate"] = rate
            entry["enabled"] = True
            self._save_state()
            yield event.plain_result(f"已开启你在本群的主动回复，回复概率为 {entry['rate']}")

    @filter.command("关闭我的回复")
    async def disable_my_reply(self, event: AstrMessageEvent):
        """在当前群关闭自己的主动回复。"""
        group_id, user_id, error = self._self_context(event)
        if error:
            yield event.plain_result(error)
            return
        users = self.state["self"].setdefault(group_id, {})
        entry = users.get(user_id)
        if entry is not None and not entry.get("enabled"):
            yield event.plain_result("你在本群的主动回复已经是关闭状态。")
            return
        if entry is None:
            inherited = self._inherited_rate(group_id, user_id)
            rate = inherited if inherited > 0 else self._default_self_rate()
            users[user_id] = {"enabled": False, "rate": rate}
        else:
            entry["enabled"] = False
        self._save_state()
        yield event.plain_result("已关闭你在本群的主动回复，之后不会再自动回复你的消息。")

    @filter.command("设置我的回复率")
    async def set_my_reply_rate(self, event: AstrMessageEvent, 概率: float):
        """设置自己在当前群的回复概率。"""
        group_id, user_id, error = self._self_context(event)
        if error:
            yield event.plain_result(error)
            return
        if not self.plugin_enabled:
            yield event.plain_result("主动回复当前已被管理员关闭，无法修改回复概率。")
            return
        rate = self._to_rate(概率)
        if rate is None:
            yield event.plain_result("概率必须在0到1之间")
            return
        self.state["self"].setdefault(group_id, {})[user_id] = {
            "enabled": rate > 0,
            "rate": rate,
        }
        self._save_state()
        if rate > 0:
            yield event.plain_result(f"已设置你在本群的回复概率为 {rate}，主动回复已开启。")
        else:
            yield event.plain_result("已设置你在本群的回复概率为 0，主动回复保持关闭。")

    @filter.command("我的回复状态")
    async def my_reply_status(self, event: AstrMessageEvent):
        """查看自己在当前群的主动回复状态。"""
        group_id, user_id, error = self._self_context(event)
        if error:
            yield event.plain_result(error)
            return
        lines = [
            f"主动回复总开关：{'已开启' if self.plugin_enabled else '已关闭'}",
            f"当前群 LLM 权限：{'已允许' if self._is_llm_allowed(event) else '未允许（不会主动回复）'}",
            f"群ID：{group_id}，用户ID：{user_id}",
            f"本群状态：{self._describe_user_state(group_id, user_id)}",
        ]
        yield event.plain_result("\n".join(lines))

    @filter.event_message_type(
        filter.EventMessageType.GROUP_MESSAGE, priority=-10_000
    )
    async def on_group_message(self, event: AstrMessageEvent):
        """按概率触发群聊主动回复。"""
        if not self.plugin_enabled:
            return
        if event.is_at_or_wake_command or event.is_stopped():
            return
        if getattr(event, "call_llm", False):
            return
        if getattr(event, "_has_send_oper", False):
            return
        if event.get_extra("provider_request") is not None:
            return

        group_id = str(event.get_group_id() or "").strip()
        user_id = str(event.get_sender_id() or "").strip()
        self_id = str(event.get_self_id() or "").strip()
        if not group_id or not user_id or (self_id and user_id == self_id):
            return
        if not self._is_llm_allowed(event):
            return

        text = event.message_str or ""
        if not text.strip():
            return
        for pattern in self._get_skip_patterns():
            if pattern.match(text):
                return

        rate = self._resolve_rate(group_id, user_id)
        if rate <= 0 or random.random() >= rate:
            return

        conversation = await self._get_current_conversation(event)
        yield event.request_llm(prompt=text, conversation=conversation)

    # ---------- 插件 WebUI 后端 API ----------

    def _register_web_apis(self):
        register = getattr(self.context, "register_web_api", None)
        if (
            not callable(register)
            or request is None
            or json_response is None
            or error_response is None
        ):
            logger.info("LLM 白名单与主动回复插件：当前环境不支持插件 WebUI，已跳过页面接口注册")
            return
        try:
            register(
                f"/{PLUGIN_NAME}/state",
                self.api_get_state,
                ["GET"],
                "获取 LLM 白名单与主动回复管理面板状态",
            )
            register(
                f"/{PLUGIN_NAME}/action",
                self.api_action,
                ["POST"],
                "执行 LLM 白名单与主动回复管理面板操作",
            )
        except Exception:
            logger.error(f"LLM 白名单与主动回复插件：注册 WebUI 接口失败\n{traceback.format_exc()}")

    def _regex_list(self):
        raw = self.config.get("regex_commands", [])
        if isinstance(raw, dict):
            raw = list(raw.values())
        if not isinstance(raw, list):
            return []
        return [str(item).strip() for item in raw if isinstance(item, str) and str(item).strip()]

    def _build_web_state(self):
        user_rate_map = self._user_rate_map()
        group_rates = [
            {"group_id": group_id, "rate": rate}
            for group_id, rate in sorted(self.state["groups"].items(), key=lambda item: str(item[0]))
        ]
        user_rates = [
            {"group_id": group_id, "user_id": user_id, "rate": rate}
            for group_id, users in sorted(user_rate_map.items(), key=lambda item: str(item[0]))
            for user_id, rate in sorted(users.items(), key=lambda item: str(item[0]))
        ]
        self_settings = []
        for group_id, users in sorted(self.state["self"].items(), key=lambda item: str(item[0])):
            for user_id, entry in sorted(users.items(), key=lambda item: str(item[0])):
                self_settings.append(
                    {
                        "group_id": group_id,
                        "user_id": user_id,
                        "enabled": bool(entry.get("enabled")),
                        "rate": entry.get("rate", 0.0),
                        "effective_rate": self._resolve_rate(group_id, user_id),
                    }
                )
        return {
            "llm": {
                "enabled_groups": sorted(self._enabled_groups()),
                "enabled_users": sorted(self._enabled_users()),
                "allow_command_llm": self._allow_command_llm(),
                "blocked_reply": str(self.config.get("blocked_reply", "") or ""),
            },
            "reply": {
                "plugin_enabled": self.plugin_enabled,
                "self_enable_default_rate": self._default_self_rate(),
                "group_rates": group_rates,
                "user_rates": user_rates,
                "self_whitelist": sorted(self._self_whitelist()),
                "self_settings": self_settings,
                "regex_commands": self._regex_list(),
            },
        }

    async def api_get_state(self):
        return json_response({"ok": True, "state": self._build_web_state()})

    async def api_action(self):
        try:
            payload = await request.json(default={})
            if not isinstance(payload, dict):
                raise ValueError("请求体必须为 JSON 对象")
            action = payload.get("action")
            if not isinstance(action, str) or not action.strip():
                raise ValueError("缺少操作类型")
            message = self._apply_web_action(action.strip(), payload)
            return json_response(
                {
                    "ok": True,
                    "message": message,
                    "state": self._build_web_state(),
                }
            )
        except ValueError as exc:
            return error_response(str(exc), status_code=400)
        except Exception:
            logger.error(f"LLM 白名单与主动回复插件：WebUI 操作失败\n{traceback.format_exc()}")
            return error_response("操作失败，请查看 AstrBot 日志", status_code=500)

    @staticmethod
    def _web_require_id(payload, key, label):
        value = payload.get(key)
        if not isinstance(value, str):
            raise ValueError(f"{label}不能为空")
        value = value.strip()
        if not value:
            raise ValueError(f"{label}不能为空")
        if len(value) > 128 or any(ch.isspace() for ch in value):
            raise ValueError(f"{label}格式无效")
        return value

    def _web_require_rate(self, payload, key="rate"):
        rate = self._to_rate(payload.get(key))
        if rate is None:
            raise ValueError("概率必须是 0 到 1 之间的数字")
        return rate

    @staticmethod
    def _web_require_bool(payload, key, label):
        value = payload.get(key)
        if not isinstance(value, bool):
            raise ValueError(f"{label}必须为布尔值")
        return value

    @staticmethod
    def _web_optional_text(payload, key, label, max_length):
        value = payload.get(key, "")
        if value is None:
            value = ""
        if not isinstance(value, str):
            raise ValueError(f"{label}必须为文本")
        value = value.strip()
        if len(value) > max_length:
            raise ValueError(f"{label}长度不能超过 {max_length} 个字符")
        return value

    def _clear_self_setting(self, group_id, user_id):
        users = self.state["self"].get(group_id, {})
        removed = users.pop(user_id, None) is not None
        if not users:
            self.state["self"].pop(group_id, None)
        return removed

    def _apply_web_action(self, action, payload):
        if action == "set_llm_config":
            allow = self._web_require_bool(payload, "allow_command_llm", "允许指令内调用 LLM")
            blocked_reply = self._web_optional_text(payload, "blocked_reply", "拦截提示", 1000)
            self.config["allow_command_llm"] = allow
            self.config["blocked_reply"] = blocked_reply
            self._save_config()
            return "LLM 拦截设置已保存"

        if action == "add_group_llm":
            group_id = self._web_require_id(payload, "group_id", "群ID")
            groups = self._enabled_groups()
            if group_id in groups:
                return f"群 {group_id} 已在 LLM 白名单中"
            groups.append(group_id)
            self._set_enabled_groups(groups)
            return f"已将群 {group_id} 加入 LLM 白名单"

        if action == "remove_group_llm":
            group_id = self._web_require_id(payload, "group_id", "群ID")
            groups = self._enabled_groups()
            if group_id not in groups:
                return f"群 {group_id} 不在 LLM 白名单中"
            self._set_enabled_groups([gid for gid in groups if gid != group_id])
            return f"已将群 {group_id} 移出 LLM 白名单"

        if action == "add_user_llm":
            user_id = self._web_require_id(payload, "user_id", "用户ID")
            users = self._enabled_users()
            if user_id in users:
                return f"用户 {user_id} 已在 LLM 白名单中"
            users.append(user_id)
            self._set_enabled_users(users)
            return f"已将用户 {user_id} 加入 LLM 白名单"

        if action == "remove_user_llm":
            user_id = self._web_require_id(payload, "user_id", "用户ID")
            users = self._enabled_users()
            if user_id not in users:
                return f"用户 {user_id} 不在 LLM 白名单中"
            self._set_enabled_users([uid for uid in users if uid != user_id])
            return f"已将用户 {user_id} 移出 LLM 白名单"

        if action == "set_reply_config":
            enabled = self._web_require_bool(payload, "plugin_enabled", "主动回复开关")
            default_rate = self._web_require_rate(payload, "self_enable_default_rate")
            self.config["plugin_enabled"] = enabled
            self.config["self_enable_default_rate"] = default_rate
            self._save_config()
            return "主动回复设置已保存"

        if action == "set_group_rate":
            group_id = self._web_require_id(payload, "group_id", "群ID")
            rate = self._web_require_rate(payload)
            self.state["groups"][group_id] = rate
            self._save_state()
            return f"已设置群 {group_id} 的回复概率为 {rate}"

        if action == "delete_group_rate":
            group_id = self._web_require_id(payload, "group_id", "群ID")
            if group_id not in self.state["groups"]:
                return f"群 {group_id} 未设置回复概率"
            del self.state["groups"][group_id]
            self._save_state()
            return f"已删除群 {group_id} 的回复概率设置"

        if action == "set_user_rate":
            group_id = self._web_require_id(payload, "group_id", "群ID")
            user_id = self._web_require_id(payload, "user_id", "用户ID")
            rate = self._web_require_rate(payload)
            self._set_user_rate(group_id, user_id, rate)
            cleared = self._clear_self_setting(group_id, user_id)
            if cleared:
                self._save_state()
                return f"已设置群 {group_id} 用户 {user_id} 的回复概率为 {rate}，并清除该用户的个人设置"
            return f"已设置群 {group_id} 用户 {user_id} 的回复概率为 {rate}"

        if action == "delete_user_rate":
            group_id = self._web_require_id(payload, "group_id", "群ID")
            user_id = self._web_require_id(payload, "user_id", "用户ID")
            removed = self._remove_user_rate(group_id, user_id)
            cleared = self._clear_self_setting(group_id, user_id)
            if cleared:
                self._save_state()
            if not removed and not cleared:
                return "未找到该用户的回复概率或个人设置"
            return f"已移除群 {group_id} 用户 {user_id} 的回复概率及个人设置"

        if action == "add_self_whitelist":
            user_id = self._web_require_id(payload, "user_id", "用户ID")
            whitelist = self._self_whitelist()
            if user_id in whitelist:
                return f"用户 {user_id} 已在自助管理白名单中"
            whitelist.append(user_id)
            self.config["whitelist"] = whitelist
            self._save_config()
            return f"已将用户 {user_id} 加入自助管理白名单"

        if action == "remove_self_whitelist":
            user_id = self._web_require_id(payload, "user_id", "用户ID")
            whitelist = self._self_whitelist()
            if user_id not in whitelist:
                return f"用户 {user_id} 不在自助管理白名单中"
            whitelist.remove(user_id)
            self.config["whitelist"] = whitelist
            self._save_config()
            return f"已将用户 {user_id} 移出自助管理白名单"

        if action == "delete_self_setting":
            group_id = self._web_require_id(payload, "group_id", "群ID")
            user_id = self._web_require_id(payload, "user_id", "用户ID")
            if not self._clear_self_setting(group_id, user_id):
                return "未找到该用户的个人回复设置"
            self._save_state()
            return f"已重置群 {group_id} 用户 {user_id} 的个人回复设置"

        if action == "set_regex":
            raw_patterns = payload.get("patterns")
            if not isinstance(raw_patterns, list):
                raise ValueError("正则表达式列表格式无效")
            cleaned = []
            seen = set()
            for index, item in enumerate(raw_patterns):
                if not isinstance(item, str):
                    raise ValueError(f"第 {index + 1} 行正则表达式必须为文本")
                pattern = item.strip()
                if not pattern:
                    continue
                if len(pattern) > 500:
                    raise ValueError(f"第 {index + 1} 行正则表达式过长")
                try:
                    re.compile(pattern)
                except re.error as exc:
                    raise ValueError(f"第 {index + 1} 行正则表达式无效：{exc}")
                if pattern not in seen:
                    seen.add(pattern)
                    cleaned.append(pattern)
            self.config["regex_commands"] = cleaned
            self._skip_cache_key = None
            self._skip_patterns = []
            self._save_config()
            return f"已保存 {len(cleaned)} 条正则表达式"

        raise ValueError(f"未知操作：{action}")

    async def terminate(self) -> None:
        logger.info("LLMWhitelistReplyPlugin terminated.")

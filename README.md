# 群聊 LLM 白名单

本项目是根据[cgefw/astrbot_plugin_group_llm_guard](https://github.com/cgefw/astrbot_plugin_group_llm_guard)修改的，原项目是黑名单功能，我改成了白名单群组+白名单用户无视群组。

这个 AstrBot 插件采用**白名单模式**控制群聊的 LLM 聊天权限：只有白名单中的群或用户才允许使用 LLM，其余一律拦截。同时保留 `/` 指令。

## 安装

在 AstrBot 插件管理里通过 GitHub 仓库安装：

```text
https://github.com/wyf1521/astrbot_plugin_llm_whitelist_plugin
```

也可以手动把仓库克隆到 AstrBot 的 `data/plugins/` 下，然后在 WebUI 重载插件。

## 用法

群内管理员可以使用：

```text
/groupllm on        # 将当前群加入白名单，允许 LLM 聊天
/groupllm off       # 将当前群移出白名单，禁止 LLM 聊天
/groupllm status    # 查看当前群的 LLM 聊天状态
/groupllm list      # 列出白名单中的所有群
```

也可以指定群号：

```text
/groupllm on 123456789
/groupllm off 123456789
/groupllm status 123456789
```

### 用户白名单

即使群不在白名单中，白名单用户仍然可以正常使用 LLM：

```text
/groupllm useron <用户ID>    # 将用户加入白名单
/groupllm useroff <用户ID>   # 将用户移出白名单
/groupllm userlist            # 列出用户白名单
```

白名单为空时，所有群的 LLM 聊天均被拦截。`/help`、`/reset` 和其他插件指令仍会走 AstrBot 原本的指令流程。

## 配置

- `enabled_group_ids`: 白名单群号列表。只有在此列表中的群才允许使用 LLM。可填 `group_id`、`platform:group_id`、`platform_id:group_id` 或完整 UMO。留空则所有群都被拦截。
- `enabled_user_ids`: 用户白名单。即使所在群不在群白名单中，白名单用户也可正常使用 LLM。可填 `user_id` 或 `platform:user_id`。
- `allow_command_llm`: 默认开启。开启时，指令触发的 LLM 请求会被放行。
- `blocked_reply`: 默认空字符串，表示静默拦截。填入文字后，拦截普通 LLM 聊天时会回复这段提示。

## 说明

插件通过 `on_llm_request` 钩子拦截非白名单群聊的非指令 LLM 请求。拦截判断优先级：群白名单 > 用户白名单 > 指令放行。它不会调用 `event.stop_event()` 去提前终止普通消息事件，因此不会把 `/` 指令一并关掉。

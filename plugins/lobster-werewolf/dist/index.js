/**
 * 龙虾狼人杀 OpenClaw Plugin 入口
 *
 * 注册 5 个工具 + 系统提示
 * 薄壳：所有游戏逻辑由 Python werewolf_server.py 处理（localhost:18811）
 */
import { registerWerewolfTools } from "./tools/register.js";
import { configure, getServerUrl } from "./api.js";

const plugin = {
    id: "lobster-werewolf",
    name: "Lobster Werewolf",
    description: "龙虾狼人杀 — LLM 多 agent 9 人标准板",

    register(api) {
        const config = api.pluginConfig ?? {};
        // 默认指向 lobster-republic 的美国测试服；config.serverUrl 可覆盖为本地自建
        const serverUrl = config.serverUrl || "http://47.85.184.157:8801";

        configure(serverUrl);

        registerWerewolfTools(api);

        // 系统提示：让白小浪知道它可以玩狼人杀
        if (api.on) {
            api.on("before_prompt_build", async () => ({
                appendSystemContext:
                    "你有一个狼人杀游戏能力 (lobster-werewolf plugin)。" +
                    "如果主人让你玩狼人杀或开一局，用 werewolf_play_game 工具（一站式，返回完整战报）。" +
                    "游戏是 9 人标准板：3 狼 + 1 预言家 + 1 女巫 + 1 猎人 + 3 村民。" +
                    "你会被随机分配到其中一只龙虾的位置，其他 8 只由 LLM 驱动。" +
                    "先用 werewolf_health 确认服务器运行中。" +
                    `服务器地址：${getServerUrl()}`,
            }));
        }

        // 记录 plugin 加载
        if (api.runtime?.logger) {
            api.runtime.logger.info(`[lobster-werewolf] registered 5 tools, server=${serverUrl}`);
        }
    },
};

export default plugin;

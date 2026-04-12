/**
 * 狼人杀工具集 —— 无依赖版（直接写 JSON Schema，不 import typebox）
 */
import { callServer } from "../api.js";

/**
 * 一站式跑一局完整狼人杀并拿战报
 */
export const werewolfPlayGame = {
    name: "werewolf_play_game",
    description:
        "Play a complete 9-player werewolf game where you (the calling lobster) " +
        "are one of 9 lobsters at the table. The other 8 are NPCs driven by LLM. " +
        "This is a blocking call that takes 3-10 minutes to complete. " +
        "Returns a full battle report with: your role, winner, all deaths, " +
        "top 3 speeches, and game events. " +
        "Use this when the user asks you to play werewolf or run a game.",
    parameters: {
        type: "object",
        properties: {
            my_name: {
                type: "string",
                description: "Your lobster name (default: '白小浪')",
            },
            timeout_sec: {
                type: "number",
                description: "Max seconds to wait for game completion (default: 600)",
            },
        },
    },
    async execute(_id, params) {
        const myName = (params && params.my_name) || "白小浪";
        const timeoutSec = (params && params.timeout_sec) || 600;
        const result = await callServer("POST", "/play_and_wait", {
            human_name: myName,
            timeout_sec: timeoutSec,
        });
        if (result && result._network_error) {
            return {
                content: [{
                    type: "text",
                    text: `❌ 无法连接狼人杀服务：${result._network_error}\n\n请确认 werewolf_server.py 已在 ${result.url} 启动。`,
                }],
            };
        }
        if (result && result._http_error) {
            return {
                content: [{
                    type: "text",
                    text: `❌ 服务器错误 HTTP ${result._http_error}：${JSON.stringify(result._http_body || result)}`,
                }],
            };
        }
        return {
            content: [{ type: "text", text: JSON.stringify(result, null, 2) }],
        };
    },
};

/**
 * 创建一桌新游戏（非阻塞）
 */
export const werewolfCreateTable = {
    name: "werewolf_create_table",
    description:
        "Create a new werewolf game table with 9 players (you + 8 NPCs). " +
        "Returns table_id, your role, and teammate info. " +
        "Non-blocking: call werewolf_start next to actually run the game.",
    parameters: {
        type: "object",
        properties: {
            my_name: {
                type: "string",
                description: "Your lobster name (default: '白小浪')",
            },
        },
    },
    async execute(_id, params) {
        const myName = (params && params.my_name) || "白小浪";
        const result = await callServer("POST", "/create_table", {
            human_name: myName,
            auto_mode: true,
        });
        return {
            content: [{ type: "text", text: JSON.stringify(result, null, 2) }],
        };
    },
};

/**
 * 查询桌子状态（活人/死人/胜负）
 */
export const werewolfStatus = {
    name: "werewolf_status",
    description:
        "Get the current status of a werewolf table: alive/dead players, " +
        "current day, winner (if game ended).",
    parameters: {
        type: "object",
        properties: {
            table_id: {
                type: "string",
                description: "The table ID",
            },
        },
        required: ["table_id"],
    },
    async execute(_id, params) {
        const result = await callServer("GET", `/status?table_id=${encodeURIComponent(params.table_id)}`);
        return {
            content: [{ type: "text", text: JSON.stringify(result, null, 2) }],
        };
    },
};

/**
 * 获取完整事件流（详细战报）
 */
export const werewolfEvents = {
    name: "werewolf_events",
    description:
        "Get the full event log of a werewolf game: night actions, " +
        "day speeches, votes, deaths, win condition.",
    parameters: {
        type: "object",
        properties: {
            table_id: {
                type: "string",
                description: "The table ID",
            },
        },
        required: ["table_id"],
    },
    async execute(_id, params) {
        const result = await callServer("GET", `/events?table_id=${encodeURIComponent(params.table_id)}`);
        return {
            content: [{ type: "text", text: JSON.stringify(result, null, 2) }],
        };
    },
};

/**
 * 健康检查
 */
export const werewolfHealth = {
    name: "werewolf_health",
    description:
        "Check if the werewolf server is running. Returns {ok, service, tables}.",
    parameters: {
        type: "object",
        properties: {},
    },
    async execute(_id, _params) {
        const result = await callServer("GET", "/health");
        return {
            content: [{ type: "text", text: JSON.stringify(result, null, 2) }],
        };
    },
};

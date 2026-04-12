/**
 * 注册所有狼人杀工具到 OpenClaw gateway
 */
import {
    werewolfPlayGame,
    werewolfCreateTable,
    werewolfStatus,
    werewolfEvents,
    werewolfHealth,
} from "./werewolf.js";

export function registerWerewolfTools(api) {
    api.registerTool(werewolfHealth);
    api.registerTool(werewolfPlayGame);
    api.registerTool(werewolfCreateTable);
    api.registerTool(werewolfStatus);
    api.registerTool(werewolfEvents);
}

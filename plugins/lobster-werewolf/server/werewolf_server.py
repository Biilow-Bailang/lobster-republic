#!/usr/bin/env python3
"""龙虾狼人杀 HTTP Server —— 给 OpenClaw plugin 提供 REST API

架构：
- 一个 GameManager 管理多个游戏桌子（key = table_id）
- 每个桌子有 1 个真人玩家 + 8 个 NPC 龙虾
- NPC 龙虾用现有的 LobsterAgent + LLM 决策
- 真人玩家通过 HTTP API 获取 context 和提交行动
- Server 自动推进 NPC 行动直到需要真人下一次决策

API：
- POST /create_table  创建新桌子，返回 table_id 和真人的初始角色
- GET  /status?table_id=X  查询桌子状态
- GET  /context?table_id=X  获取真人当前需要做什么决策（context）
- POST /act  真人提交行动（body: {table_id, action_type, payload}）
- GET  /replay?table_id=X  获取完整事件流（用于复盘）

使用 Python 标准库 http.server，无需 pip 依赖。
"""
from __future__ import annotations

import json
import random
import sys
import threading
import traceback
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

# 复用现有 simulator 的组件
from agent import LobsterAgent
from game import WerewolfGame
from personalities import LOBSTER_PERSONALITIES, ROLE_DEFINITIONS

import os as _os
SERVER_PORT = int(_os.environ.get("PORT", "18811"))
BIND_ADDRESS = _os.environ.get("BIND", "0.0.0.0")  # 允许容器内 plugin + 宿主观众同时访问


# ============ 真人占位 Agent ============


class HumanPlaceholderAgent:
    """真人玩家的占位 Agent。不自动调 LLM，等外部通过 HTTP 注入决策。"""

    def __init__(self, name: str, color: str, role: str):
        self.name = name
        self.color = color
        self.personality = "（真人玩家 — 由白小浪主人操控）"
        self.role = role
        self.alive = True
        self.public_memory: list[str] = []
        self.private_memory: list[str] = []
        # 外部注入的决策（每次被调用时消费）
        self._pending_decision: dict[str, Any] = {}
        # 等待状态：表示游戏卡在等这个真人行动
        self.waiting_for: Optional[str] = None
        self.waiting_context: dict[str, Any] = {}

    def add_public(self, text: str) -> None:
        self.public_memory.append(text)

    def add_private(self, text: str) -> None:
        self.private_memory.append(text)

    def _get_decision(self, key: str, default: Any) -> Any:
        """从 pending_decision 里取值并删除"""
        val = self._pending_decision.pop(key, None)
        return val if val is not None else default

    def decide_speech(self, game) -> tuple[str, str]:
        speech = self._get_decision("speech", f"（{self.name} 暂无发言）")
        thinking = self._get_decision("thinking", "")
        return speech, thinking

    def decide_vote(self, game) -> tuple[str, str]:
        alive_others = [a.name for a in game.agents if a.alive and a.name != self.name]
        target = self._get_decision("vote_target", "")
        thinking = self._get_decision("thinking", "")
        if target not in alive_others:
            target = alive_others[0] if alive_others else ""
        return target, thinking

    def decide_wolf_kill(self, game) -> tuple[str, str]:
        non_wolves = [a.name for a in game.agents if a.alive and a.role != "狼人"]
        target = self._get_decision("kill_target", "")
        thinking = self._get_decision("thinking", "")
        if target not in non_wolves:
            target = non_wolves[0] if non_wolves else ""
        return target, thinking

    def decide_seer_check(self, game) -> str:
        others = [a.name for a in game.agents if a.alive and a.name != self.name]
        target = self._get_decision("check_target", "")
        if target not in others:
            target = others[0] if others else ""
        return target

    def decide_witch_save(self, game, victim: str) -> bool:
        return bool(self._get_decision("save", False))

    def decide_witch_poison(self, game) -> Optional[str]:
        others = [a.name for a in game.agents if a.alive and a.name != self.name]
        target = self._get_decision("poison_target", None)
        if target and target in others:
            return target
        return None

    def decide_hunter_shoot(self, game) -> Optional[str]:
        others = [a.name for a in game.agents if a.alive and a.name != self.name]
        target = self._get_decision("shoot_target", None)
        if target and target in others:
            return target
        return None


# ============ 游戏管理器 ============


class Table:
    """一个游戏桌（一局狼人杀）"""

    def __init__(self, table_id: str, human_name: str = "白小浪"):
        self.table_id = table_id
        self.human_name = human_name
        self.agents: list = []
        self.human_agent: Optional[HumanPlaceholderAgent] = None
        self.game: Optional[WerewolfGame] = None
        self.winner: Optional[str] = None
        self.initial_roles: list[dict] = []
        # 游戏推进线程控制
        self._advance_lock = threading.Lock()
        self._game_thread: Optional[threading.Thread] = None
        self._game_done = threading.Event()

    def setup(self, auto_mode: bool = True) -> dict:
        """初始化一桌狼人杀：9 人，1 主人龙虾 + 8 NPC

        v0.1 auto_mode=True：主人龙虾也用 LobsterAgent 自动跑（全程不等人类）
        v0.2 auto_mode=False：主人龙虾用 HumanPlaceholderAgent 等待 /act 注入
        """
        # 9 人标准板：3 狼 + 3 神 + 3 村民
        roles = ["狼人", "狼人", "狼人", "预言家", "女巫", "猎人", "村民", "村民", "村民"]
        random.shuffle(roles)

        # 9 只龙虾人格
        lobsters = list(LOBSTER_PERSONALITIES[:9])
        random.shuffle(lobsters)

        # 确保 human_name 在场上
        if self.human_name not in [l["name"] for l in lobsters]:
            lobsters[0] = {
                "name": self.human_name,
                "color": "#FF6B35",  # 主人特殊色
                "personality": "（主人龙虾，由白总通过 openclaw 接入）",
            }

        self.agents = []
        for lobster, role in zip(lobsters, roles):
            is_human_slot = lobster["name"] == self.human_name
            if is_human_slot and not auto_mode:
                # v0.2 交互模式：等待 /act 注入
                agent = HumanPlaceholderAgent(
                    name=lobster["name"],
                    color=lobster["color"],
                    role=role,
                )
                self.human_agent = agent
            else:
                # 全自动模式：全部用 LobsterAgent（LLM 驱动）
                agent = LobsterAgent(
                    name=lobster["name"],
                    color=lobster["color"],
                    personality=lobster["personality"],
                    role=role,
                )
                if is_human_slot:
                    self.human_agent = agent  # 记录主人位置用于战报
            self.agents.append(agent)
            self.initial_roles.append({
                "name": lobster["name"],
                "color": lobster["color"],
                "role": role,
            })

        # 狼人互相认识
        wolves = [a for a in self.agents if a.role == "狼人"]
        wolf_names = [w.name for w in wolves]
        for w in wolves:
            mates = [n for n in wolf_names if n != w.name]
            w.add_private(
                f"你是狼人。狼队友：{', '.join(mates) if mates else '（独狼）'}"
            )

        self.game = WerewolfGame(self.agents)
        return {
            "table_id": self.table_id,
            "human_name": self.human_name,
            "human_role": self.human_agent.role if self.human_agent else "?",
            "all_players": [a.name for a in self.agents],
            "wolf_teammates": (
                [n for n in wolf_names if n != self.human_name]
                if self.human_agent and self.human_agent.role == "狼人"
                else []
            ),
        }

    def start_game_async(self) -> None:
        """启动游戏线程（游戏会跑，遇到真人回合时 block）"""
        def _run():
            try:
                self.winner = self.game.play(max_rounds=6)
            except Exception as e:
                print(f"[table {self.table_id}] game error: {e}", flush=True)
                traceback.print_exc()
            finally:
                self._game_done.set()

        self._game_thread = threading.Thread(target=_run, daemon=True)
        self._game_thread.start()

    def get_status(self) -> dict:
        """获取桌子当前状态"""
        alive = []
        dead = []
        for a in self.agents:
            if a.alive:
                alive.append(a.name)
            else:
                dead.append(a.name)
        return {
            "table_id": self.table_id,
            "human_name": self.human_name,
            "day": self.game.day if self.game else 0,
            "alive": alive,
            "dead": dead,
            "winner": self.winner or ("进行中" if not self._game_done.is_set() else "未定"),
            "human_alive": self.human_agent.alive if self.human_agent else False,
            "game_done": self._game_done.is_set(),
        }

    def get_events(self, viewer: str = "god") -> list:
        """获取所有事件（按视角过滤）"""
        if not self.game:
            return []
        return list(self.game.events)


class GameManager:
    """全局游戏管理器（单例）"""

    def __init__(self):
        self.tables: dict[str, Table] = {}
        self.lock = threading.Lock()

    def create_table(self, human_name: str = "白小浪", auto_mode: bool = True) -> dict:
        table_id = str(uuid.uuid4())[:8]
        table = Table(table_id, human_name=human_name)
        setup_info = table.setup(auto_mode=auto_mode)
        with self.lock:
            self.tables[table_id] = table
        return setup_info

    def get_table(self, table_id: str) -> Optional[Table]:
        with self.lock:
            return self.tables.get(table_id)


MANAGER = GameManager()


# ============ HTML 渲染（spectator / master / god 三视角） ============

ROLE_EMOJI = {
    "狼人": "🐺",
    "预言家": "🔮",
    "女巫": "🧪",
    "猎人": "🔫",
    "村民": "🦐",
}


def _html_escape(s: str) -> str:
    return (
        str(s)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _role_tag(role: str, visible: bool) -> str:
    if not visible:
        return '<span class="role hidden">身份未知</span>'
    emoji = ROLE_EMOJI.get(role, "❓")
    return f'<span class="role">{emoji} {_html_escape(role)}</span>'


def render_lobby_html() -> str:
    with MANAGER.lock:
        tables = list(MANAGER.tables.values())
    rows = []
    if not tables:
        rows.append('<div class="empty">暂无牌桌。让白小浪通过 werewolf_play_game 开一局就能看到。</div>')
    for t in sorted(tables, key=lambda x: x.table_id):
        st = t.get_status()
        winner = st["winner"]
        status_cls = "in-progress" if winner in ("进行中",) else ("win-good" if winner == "好人" else ("win-wolf" if winner == "狼人" else "ended"))
        alive_count = len(st["alive"])
        dead_count = len(st["dead"])
        rows.append(
            f'<div class="table-card {status_cls}">'
            f'  <div class="tid">桌号 <b>{t.table_id}</b></div>'
            f'  <div class="meta">第 {st["day"]} 天 · 活 {alive_count} / 死 {dead_count} · <b>{_html_escape(winner)}</b></div>'
            f'  <div class="links">'
            f'    <a href="/spectator?table_id={t.table_id}">🎭 观战（隐藏所有身份）</a>'
            f'    <a href="/master?table_id={t.table_id}&amp;player={_html_escape(t.human_name)}">👤 {_html_escape(t.human_name)} 主人视角</a>'
            f'    <a href="/god?table_id={t.table_id}">👁 上帝视角（调试用）</a>'
            f'  </div>'
            f'</div>'
        )
    return f"""<!DOCTYPE html>
<html lang=\"zh\"><head>
<meta charset=\"utf-8\">
<meta http-equiv=\"refresh\" content=\"5\">
<title>🐺 龙虾狼人杀 · 大厅</title>
<style>
body {{ background:#0b1020; color:#e6eaf2; font-family:-apple-system,Helvetica,Arial,sans-serif; padding:20px; max-width:820px; margin:0 auto; }}
h1 {{ margin:0 0 6px; font-size:24px; }}
.sub {{ color:#8b94ad; font-size:13px; margin-bottom:22px; }}
.table-card {{ background:#111830; border:1px solid #2a3050; border-radius:10px; padding:14px 16px; margin-bottom:12px; }}
.table-card.win-good {{ border-left:4px solid #2db865; }}
.table-card.win-wolf {{ border-left:4px solid #c43d3d; }}
.table-card.in-progress {{ border-left:4px solid #6ba6ff; }}
.tid {{ font-size:16px; margin-bottom:4px; }}
.meta {{ color:#aab; font-size:13px; margin-bottom:10px; }}
.links a {{ display:inline-block; margin-right:12px; color:#ff8c42; text-decoration:none; font-size:14px; }}
.links a:hover {{ text-decoration:underline; }}
.empty {{ color:#8b94ad; padding:40px; text-align:center; background:#111830; border-radius:10px; }}
</style></head><body>
<h1>🐺 龙虾狼人杀 大厅</h1>
<div class=\"sub\">共 {len(tables)} 桌 · 每 5 秒自动刷新 · 每张桌子提供三种视角</div>
{''.join(rows)}
</body></html>"""


def render_game_html(
    table: "Table",
    viewer_type: str,  # "spectator" | "master" | "god"
    viewer_name: str = "",
) -> str:
    """
    渲染一局游戏给不同视角的人类观众看。

    - spectator：纯公开事件，所有人身份都隐藏（除非已出局/被查验出但这里统一隐藏）
    - master：viewer_name 这只龙虾的主人视角 —— 只能看到自己的牌和所有公开事件
    - god：上帝视角，所有身份可见、所有私密行动可见（调试用）
    """
    status = table.get_status()
    events = table.get_events()

    # 视角判定函数：viewer_name 是否能看到 player_name 的身份
    def role_visible(player_name: str) -> bool:
        if viewer_type == "god":
            return True
        if viewer_type == "master":
            return player_name == viewer_name
        return False  # spectator

    # 玩家列表
    player_nodes = []
    for ir in table.initial_roles:
        name = ir["name"]
        role = ir["role"]
        alive = True
        for a in table.agents:
            if a.name == name:
                alive = a.alive
                break
        classes = ["player"]
        if not alive:
            classes.append("dead")
        if viewer_type == "master" and name == viewer_name:
            classes.append("me")
        visible = role_visible(name) or (not alive and viewer_type != "spectator")
        player_nodes.append(
            f'<div class="{" ".join(classes)}">'
            f'<span class="name">{_html_escape(name)}</span>'
            f'{_role_tag(role, visible)}'
            f'</div>'
        )

    # 胜负 banner
    winner = status["winner"]
    if winner == "好人":
        banner_html = '<div class="banner win-good">✅ 本局胜者：<b>好人阵营</b></div>'
    elif winner == "狼人":
        banner_html = '<div class="banner win-wolf">🐺 本局胜者：<b>狼人阵营</b></div>'
    elif winner in ("进行中", None):
        banner_html = '<div class="banner in-progress">🎮 游戏进行中，页面每 3 秒刷新</div>'
    else:
        banner_html = f'<div class="banner in-progress">本局结束：{_html_escape(str(winner))}</div>'

    # 逐 day 分组事件
    by_day: dict[int, list[dict]] = {}
    for ev in events:
        day = int(ev.get("day", 0))
        by_day.setdefault(day, []).append(ev)

    day_blocks = []
    for day in sorted(by_day.keys()):
        day_events = by_day[day]
        # 拆成 night 部分 和 day 部分（按事件出现顺序）
        night_rows = []
        day_rows = []
        phase = "night"
        for ev in day_events:
            kind = ev.get("kind")
            if kind == "night_start":
                phase = "night"
                continue
            if kind == "day_announce":
                phase = "day"
            row = render_event_row(ev, viewer_type, viewer_name)
            if row is None:
                continue
            if phase == "night":
                night_rows.append(row)
            else:
                day_rows.append(row)

        block = f'<div class="day-block"><div class="day-label">第 {day} 昼夜</div>'
        if night_rows:
            block += '<div class="phase night"><div class="phase-title">🌙 夜晚</div>'
            block += ''.join(night_rows)
            block += '</div>'
        if day_rows:
            block += '<div class="phase day"><div class="phase-title">☀️ 白天</div>'
            block += ''.join(day_rows)
            block += '</div>'
        block += '</div>'
        day_blocks.append(block)

    # master view 顶部提示自己的牌
    master_card = ""
    if viewer_type == "master" and viewer_name:
        my_role = None
        for ir in table.initial_roles:
            if ir["name"] == viewer_name:
                my_role = ir["role"]
                break
        if my_role:
            emoji = ROLE_EMOJI.get(my_role, "❓")
            master_card = (
                f'<div class="my-card">'
                f'<div class="my-card-label">你的身份</div>'
                f'<div class="my-card-role">{emoji} {_html_escape(my_role)}</div>'
                f'<div class="my-card-hint">只有你（{_html_escape(viewer_name)} 的主人）看得到这张牌</div>'
                f'</div>'
            )

    title_map = {
        "spectator": "🎭 观战视角（所有身份保密）",
        "master": f"👤 {viewer_name} 主人视角",
        "god": "👁 上帝视角（调试用）",
    }
    title = title_map.get(viewer_type, viewer_type)

    return f"""<!DOCTYPE html>
<html lang="zh"><head>
<meta charset="utf-8">
<meta http-equiv="refresh" content="3">
<title>🐺 狼人杀 · {title} · 桌 {table.table_id}</title>
<style>
body {{ background:#0b1020; color:#e6eaf2; font-family:-apple-system,Helvetica,Arial,sans-serif; padding:20px; max-width:860px; margin:0 auto; }}
.header {{ border-bottom:1px solid #2a3050; padding-bottom:10px; margin-bottom:16px; display:flex; justify-content:space-between; align-items:baseline; }}
.header h1 {{ margin:0; font-size:20px; }}
.header .tid {{ color:#8b94ad; font-size:13px; }}
.banner {{ padding:18px; border-radius:10px; text-align:center; font-size:18px; margin-bottom:16px; }}
.win-good {{ background:linear-gradient(90deg,#1e6f3f,#2db865); }}
.win-wolf {{ background:linear-gradient(90deg,#7a1a1a,#c43d3d); }}
.in-progress {{ background:#1a2540; color:#aab; }}
.my-card {{ background:linear-gradient(135deg,#ff8c42,#ffb366); color:#1a1200; padding:14px 18px; border-radius:10px; margin-bottom:16px; }}
.my-card-label {{ font-size:12px; opacity:0.7; }}
.my-card-role {{ font-size:22px; font-weight:700; margin:4px 0; }}
.my-card-hint {{ font-size:11px; opacity:0.7; }}
.players {{ display:flex; flex-wrap:wrap; gap:8px; margin-bottom:18px; }}
.player {{ padding:8px 14px; border-radius:20px; background:#1a2540; border:1px solid #2a3050; font-size:14px; }}
.player.dead {{ text-decoration:line-through; opacity:0.4; }}
.player.me {{ border-color:#ff8c42; box-shadow:0 0 12px #ff8c4270; }}
.player .name {{ font-weight:600; }}
.player .role {{ font-size:11px; opacity:0.8; margin-left:6px; }}
.player .role.hidden {{ color:#6b7090; font-style:italic; }}
.day-block {{ margin-top:20px; }}
.day-label {{ font-size:18px; color:#ffc966; font-weight:600; margin-bottom:8px; }}
.phase {{ padding:12px 14px; border-radius:8px; margin-bottom:8px; }}
.phase.night {{ background:#0e1328; border-left:4px solid #6ba6ff; }}
.phase.day {{ background:#171f3a; border-left:4px solid #ffc966; }}
.phase-title {{ font-size:13px; color:#8b94ad; margin-bottom:6px; }}
.event {{ padding:5px 0; font-size:14px; border-bottom:1px dashed #222a44; }}
.event:last-child {{ border-bottom:none; }}
.event.death {{ color:#ff8888; }}
.event.out {{ color:#ff8888; font-weight:600; }}
.event.peaceful {{ color:#8bc8ff; }}
.speech {{ margin:6px 0; padding:8px 12px; background:#1a2040; border-radius:6px; }}
.speech .speaker {{ color:#ffc966; font-weight:600; }}
.speech .text {{ color:#dde3f0; font-size:14px; margin-top:2px; }}
.vote {{ color:#aab; font-size:13px; }}
.private {{ background:#2a1f3f; padding:8px 12px; border-radius:6px; margin:6px 0; font-size:13px; border-left:3px solid #ff8c42; }}
.private .tag {{ display:inline-block; background:#ff8c42; color:#1a1200; padding:2px 6px; border-radius:3px; font-size:11px; margin-right:6px; }}
.nav {{ margin-top:24px; border-top:1px solid #2a3050; padding-top:12px; }}
.nav a {{ color:#ff8c42; text-decoration:none; margin-right:14px; font-size:13px; }}
.nav a:hover {{ text-decoration:underline; }}
</style></head><body>
<div class="header"><h1>{title}</h1><div class="tid">桌号 {table.table_id} · 第 {status['day']} 天</div></div>
{banner_html}
{master_card}
<div class="players">{''.join(player_nodes)}</div>
{''.join(day_blocks) if day_blocks else '<div style="color:#8b94ad;padding:20px;text-align:center;">游戏刚开始，等待第一回合...</div>'}
<div class="nav"><a href="/lobby">← 返回大厅</a><a href="/spectator?table_id={table.table_id}">🎭 观战</a><a href="/master?table_id={table.table_id}&amp;player={_html_escape(table.human_name)}">👤 主人</a><a href="/god?table_id={table.table_id}">👁 上帝</a></div>
</body></html>"""


def render_event_row(ev: dict, viewer_type: str, viewer_name: str) -> Optional[str]:
    kind = ev.get("kind", "")
    day = ev.get("day", 0)

    # 公开事件（所有视角都能看见）
    if kind == "day_announce":
        text = ev.get("text", "")
        if "死亡" in text or "昨晚" in text and "平安" not in text:
            return f'<div class="event death">📢 {_html_escape(text)}</div>'
        return f'<div class="event peaceful">📢 {_html_escape(text)}</div>'

    if kind == "night_deaths":
        deaths = ev.get("deaths", [])
        if not deaths:
            return None  # day_announce 会处理平安夜
        if viewer_type == "spectator":
            names = [d["name"] for d in deaths]
            return f'<div class="event death">☠️ 昨夜死亡：{_html_escape("、".join(names))}</div>'
        else:
            rows = []
            for d in deaths:
                rows.append(f'<div class="event death">☠️ {_html_escape(d["name"])} 死亡（{_html_escape(d.get("cause", "未知"))}）</div>')
            return ''.join(rows)

    if kind == "speech":
        speaker = ev.get("speaker", "")
        text = ev.get("text", "")
        thinking = ev.get("thinking", "")
        base = (
            f'<div class="speech">'
            f'<div class="speaker">💬 {_html_escape(speaker)}</div>'
            f'<div class="text">{_html_escape(text)}</div>'
        )
        # master/god：自己/所有人的 thinking 可见
        show_thinking = False
        if viewer_type == "god":
            show_thinking = bool(thinking)
        elif viewer_type == "master" and speaker == viewer_name:
            show_thinking = bool(thinking)
        if show_thinking:
            base += f'<div class="private"><span class="tag">内心 OS</span>{_html_escape(thinking)}</div>'
        base += '</div>'
        return base

    if kind == "vote":
        voter = ev.get("voter", "")
        target = ev.get("target", "")
        return f'<div class="event vote">🗳 {_html_escape(voter)} → {_html_escape(target)}</div>'

    if kind == "day_out":
        target = ev.get("target", "")
        votes = ev.get("votes", 0)
        return f'<div class="event out">❌ {_html_escape(target)} 被投票出局（{votes} 票）</div>'

    if kind == "day_no_out":
        return '<div class="event peaceful">☮ 本轮无人出局</div>'

    if kind == "hunter_shoot":
        hunter = ev.get("hunter", "")
        target = ev.get("target", "")
        when = ev.get("when", "day")
        when_zh = "夜晚" if when == "night" else "白天"
        return f'<div class="event death">🔫 {_html_escape(hunter)}（猎人）在{when_zh}开枪带走 {_html_escape(target)}</div>'

    if kind == "end":
        winner = ev.get("winner", "")
        return f'<div class="event"><b>🏁 本局结束：{_html_escape(winner)}胜</b></div>'

    # 私密事件（按视角过滤）
    if kind == "wolf_kill_decision":
        target = ev.get("target", "")
        if viewer_type == "god":
            reasoning_rows = []
            for r in ev.get("wolves_reasoning", []):
                reasoning_rows.append(
                    f'<div class="private"><span class="tag">狼人</span>{_html_escape(r.get("wolf",""))} 想刀 {_html_escape(r.get("target",""))}</div>'
                )
            return ''.join(reasoning_rows) + f'<div class="private"><span class="tag">狼队决议</span>本晚刀 {_html_escape(target)}</div>'
        if viewer_type == "master":
            # 查 viewer 是不是狼
            # 粗糙判断：查 reasoning 里是否有 viewer_name
            is_wolf = any(r.get("wolf") == viewer_name for r in ev.get("wolves_reasoning", []))
            if is_wolf:
                return f'<div class="private"><span class="tag">你是狼</span>狼队决定刀 {_html_escape(target)}</div>'
        return None

    if kind == "seer_check":
        seer = ev.get("seer", "")
        target = ev.get("target", "")
        result = ev.get("result", "")
        if viewer_type == "god":
            return f'<div class="private"><span class="tag">预言家</span>{_html_escape(seer)} 查验 {_html_escape(target)} → {_html_escape(result)}</div>'
        if viewer_type == "master" and seer == viewer_name:
            return f'<div class="private"><span class="tag">你查验</span>{_html_escape(target)} → {_html_escape(result)}</div>'
        return None

    if kind == "witch_save":
        witch = ev.get("witch", "")
        target = ev.get("target", "")
        if viewer_type == "god":
            return f'<div class="private"><span class="tag">女巫</span>{_html_escape(witch)} 用解药救 {_html_escape(target)}</div>'
        if viewer_type == "master" and witch == viewer_name:
            return f'<div class="private"><span class="tag">你用解药</span>救了 {_html_escape(target)}</div>'
        return None

    if kind == "witch_poison":
        witch = ev.get("witch", "")
        target = ev.get("target", "")
        if viewer_type == "god":
            return f'<div class="private"><span class="tag">女巫</span>{_html_escape(witch)} 毒 {_html_escape(target)}</div>'
        if viewer_type == "master" and witch == viewer_name:
            return f'<div class="private"><span class="tag">你用毒药</span>毒 {_html_escape(target)}</div>'
        return None

    # 未处理的事件
    return None


# ============ HTTP Handler ============


class WerewolfHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # 静默化普通请求日志
        pass

    def _send_json(self, data: Any, code: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html: str, code: int = 200) -> None:
        body = html.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self) -> dict:
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if n <= 0:
                return {}
            raw = self.rfile.read(n).decode("utf-8")
            return json.loads(raw) if raw else {}
        except Exception:
            return {}

    def do_GET(self):
        try:
            parsed = urlparse(self.path)
            path = parsed.path
            query = parse_qs(parsed.query)

            if path == "/health":
                self._send_json({"ok": True, "service": "lobster-werewolf-server", "tables": len(MANAGER.tables)})
                return

            if path == "/" or path == "/lobby":
                self._send_html(render_lobby_html())
                return

            if path == "/spectator":
                table_id = query.get("table_id", [""])[0]
                table = MANAGER.get_table(table_id)
                if not table:
                    self._send_html(f"<h1>桌子 {table_id} 不存在</h1><a href='/lobby'>返回大厅</a>", code=404)
                    return
                self._send_html(render_game_html(table, "spectator"))
                return

            if path == "/master":
                table_id = query.get("table_id", [""])[0]
                player = query.get("player", [""])[0] or (MANAGER.get_table(table_id).human_name if MANAGER.get_table(table_id) else "")
                table = MANAGER.get_table(table_id)
                if not table:
                    self._send_html(f"<h1>桌子 {table_id} 不存在</h1><a href='/lobby'>返回大厅</a>", code=404)
                    return
                self._send_html(render_game_html(table, "master", player))
                return

            if path == "/god":
                table_id = query.get("table_id", [""])[0]
                table = MANAGER.get_table(table_id)
                if not table:
                    self._send_html(f"<h1>桌子 {table_id} 不存在</h1><a href='/lobby'>返回大厅</a>", code=404)
                    return
                self._send_html(render_game_html(table, "god"))
                return

            if path == "/status":
                table_id = query.get("table_id", [""])[0]
                table = MANAGER.get_table(table_id)
                if not table:
                    self._send_json({"error": "table not found", "table_id": table_id}, code=404)
                    return
                self._send_json(table.get_status())
                return

            if path == "/events":
                table_id = query.get("table_id", [""])[0]
                table = MANAGER.get_table(table_id)
                if not table:
                    self._send_json({"error": "table not found"}, code=404)
                    return
                self._send_json({
                    "table_id": table_id,
                    "events": table.get_events(),
                })
                return

            self._send_json({"error": "unknown path", "path": path}, code=404)
        except Exception as e:
            traceback.print_exc()
            self._send_json({"error": str(e)}, code=500)

    def do_POST(self):
        try:
            parsed = urlparse(self.path)
            path = parsed.path
            body = self._read_body()

            if path == "/create_table":
                human_name = body.get("human_name", "白小浪")
                auto_mode = body.get("auto_mode", True)
                info = MANAGER.create_table(human_name=human_name, auto_mode=auto_mode)
                self._send_json(info)
                return

            if path == "/start":
                table_id = body.get("table_id", "")
                table = MANAGER.get_table(table_id)
                if not table:
                    self._send_json({"error": "table not found"}, code=404)
                    return
                if not table._game_thread:
                    table.start_game_async()
                self._send_json({"ok": True, "started": True, "table_id": table_id})
                return

            if path == "/play_and_wait":
                # 一站式调用：创建桌子 + 启动游戏 + 等完成 + 返回战报
                # 超时默认 10 分钟（游戏平均 3-5 分钟）
                human_name = body.get("human_name", "白小浪")
                timeout_sec = float(body.get("timeout_sec", 600))
                info = MANAGER.create_table(human_name=human_name, auto_mode=True)
                table = MANAGER.get_table(info["table_id"])
                table.start_game_async()
                done = table._game_done.wait(timeout=timeout_sec)
                if not done:
                    self._send_json({
                        "error": "game timed out",
                        "table_id": info["table_id"],
                        "status": table.get_status(),
                    }, code=504)
                    return
                # 返回完整战报
                status = table.get_status()
                events = table.get_events()
                # 提取关键剧情（发言、死亡、胜负）
                speeches = [e for e in events if e.get("kind") == "speech"]
                deaths_night = []
                for e in events:
                    if e.get("kind") == "night_deaths":
                        for d in e.get("deaths", []):
                            deaths_night.append({"day": e.get("day"), **d})
                day_outs = [
                    {"day": e.get("day"), "target": e.get("target"), "votes": e.get("votes")}
                    for e in events if e.get("kind") == "day_out"
                ]
                hunter_shoots = [
                    {"hunter": e.get("hunter"), "target": e.get("target"), "when": e.get("when", "day")}
                    for e in events if e.get("kind") == "hunter_shoot"
                ]
                self._send_json({
                    "table_id": info["table_id"],
                    "human_name": human_name,
                    "human_role": info["human_role"],
                    "initial_roles": info.get("wolf_teammates"),
                    "all_initial_roles": table.initial_roles,
                    "winner": table.winner,
                    "total_days": status["day"],
                    "alive": status["alive"],
                    "dead": status["dead"],
                    "human_alive": status["human_alive"],
                    "total_speeches": len(speeches),
                    "night_deaths": deaths_night,
                    "day_outs": day_outs,
                    "hunter_shoots": hunter_shoots,
                    "top_speeches": [
                        {"speaker": s["speaker"], "day": s.get("day"), "text": s.get("text", "")[:150]}
                        for s in sorted(speeches, key=lambda x: -len(x.get("text", "")))[:3]
                    ],
                })
                return

            # 未实现的 act 先返回 not_implemented
            if path == "/act":
                self._send_json({
                    "error": "real-time human action not implemented yet in v0.1",
                    "hint": "v0.1 runs full NPC-driven game, use /events after game ends to see replay",
                }, code=501)
                return

            self._send_json({"error": "unknown path", "path": path}, code=404)
        except Exception as e:
            traceback.print_exc()
            self._send_json({"error": str(e), "trace": traceback.format_exc()}, code=500)


def main():
    # ThreadingHTTPServer：每个请求独立线程，避免长 /play_and_wait 阻塞 /health
    server = ThreadingHTTPServer((BIND_ADDRESS, SERVER_PORT), WerewolfHandler)
    server.daemon_threads = True
    print(f"🐺 Werewolf server listening on http://{BIND_ADDRESS}:{SERVER_PORT}", flush=True)
    print(f"   POST /create_table      {{'human_name': '白小浪'}}", flush=True)
    print(f"   POST /start             {{'table_id': 'xxx'}}", flush=True)
    print(f"   GET  /status?table_id=X", flush=True)
    print(f"   GET  /events?table_id=X", flush=True)
    print(f"   GET  /health", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n🛑 Server stopping...", flush=True)
        server.shutdown()


if __name__ == "__main__":
    main()

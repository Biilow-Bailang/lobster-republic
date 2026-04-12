"""龙虾 Agent：每个决策调一次 LLM，返回结构化 JSON"""
from __future__ import annotations

import json
import random
import re
from typing import Optional

from llm_client import call_llm
from personalities import ROLE_DEFINITIONS

import os as _os

# 教练笔记机制 —— 白总通过编辑 coach_notes.json 给任意龙虾加自定义指示
_COACH_NOTES: dict[str, str] = {}
_COACH_NOTES_PATH = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "coach_notes.json")
try:
    if _os.path.exists(_COACH_NOTES_PATH):
        with open(_COACH_NOTES_PATH, encoding="utf-8") as _f:
            _raw = json.load(_f)
            # 过滤掉以 _ 开头的 comment 字段
            _COACH_NOTES = {k: v for k, v in _raw.items() if not k.startswith("_") and isinstance(v, str)}
except Exception:
    _COACH_NOTES = {}


def extract_json(text: str) -> dict:
    """从 LLM 返回中容错提取 JSON，支持截断/非标准输入。

    多层次降级：
    1. 直接 json.loads
    2. 提取第一个完整的 {...} 块
    3. regex 逐字段提取（救回截断 JSON）
    """
    if not text:
        return {}
    # 去掉 markdown code block
    s = text.strip()
    s = re.sub(r"^```(?:json)?\s*", "", s)
    s = re.sub(r"\s*```$", "", s)
    # 尝试直接解析
    try:
        return json.loads(s)
    except Exception:
        pass
    # 提取第一个完整的 {...} 块（支持嵌套 1 层）
    depth = 0
    start = -1
    for i, ch in enumerate(s):
        if ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0 and start >= 0:
                candidate = s[start : i + 1]
                try:
                    return json.loads(candidate)
                except Exception:
                    continue
    # 最后兜底：regex 逐字段提取（应对截断）
    result: dict = {}
    # "key": "value" —— 只处理常见转义，不做 unicode_escape 以免破坏 UTF-8
    for m in re.finditer(r'"(\w+)"\s*:\s*"((?:[^"\\]|\\.)*)"', s):
        key = m.group(1)
        val = m.group(2)
        val = val.replace('\\n', '\n').replace('\\t', '\t').replace('\\"', '"').replace('\\\\', '\\')
        result[key] = val
    # "key": true/false/null/number
    for m in re.finditer(r'"(\w+)"\s*:\s*(true|false|null|-?\d+\.?\d*)', s):
        key = m.group(1)
        if key in result:
            continue
        raw_val = m.group(2)
        if raw_val == "true":
            result[key] = True
        elif raw_val == "false":
            result[key] = False
        elif raw_val == "null":
            result[key] = None
        else:
            try:
                result[key] = float(raw_val) if "." in raw_val else int(raw_val)
            except Exception:
                result[key] = raw_val
    return result


class LobsterAgent:
    def __init__(self, name: str, color: str, personality: str, role: str):
        self.name = name
        self.color = color
        self.personality = personality
        self.role = role  # 狼人 / 预言家 / 女巫 / 猎人 / 村民
        self.public_memory: list[str] = []
        self.private_memory: list[str] = []
        self.alive = True

    # ---- memory ----

    def add_public(self, text: str) -> None:
        self.public_memory.append(text)

    def add_private(self, text: str) -> None:
        self.private_memory.append(text)

    # ---- prompt ----

    def _base_system(self, game) -> str:
        role_info = ROLE_DEFINITIONS[self.role]
        alive_names = [a.name for a in game.agents if a.alive]
        all_names = [a.name for a in game.agents]

        private_block = ""
        if self.private_memory:
            private_block = "\n【你的私有信息（只有你看得到）】\n" + "\n".join(self.private_memory)

        # 教练笔记注入 —— 白总给这只龙虾的自定义指示
        coach_block = ""
        coach_note = _COACH_NOTES.get(self.name, "").strip()
        if coach_note:
            coach_block = f"\n【你主人的教练笔记（必须遵守）】\n{coach_note}\n"

        # 只取最近 20 条公开记忆避免 prompt 过长
        recent_public = self.public_memory[-20:]
        public_block = "\n".join(recent_public) if recent_public else "（还没有任何公开发言）"

        return f"""你是【{self.name}】，一只在玩狼人杀的龙虾。

【你的人格】{self.personality}
{coach_block}
【你的角色】{role_info['description']}

【游戏配置】9 人标准板：3 狼人 + 1 预言家 + 1 女巫 + 1 猎人 + 3 村民
【所有玩家】{', '.join(all_names)}
【当前存活】{', '.join(alive_names)}
【当前第 {game.day} 天】
{private_block}

【公开发言历史（最近 20 条）】
{public_block}

输出规则（必须严格遵守）：
- 只返回一个 JSON 对象，不要 markdown code block，不要多余解释
- JSON 字段名必须完全匹配题目要求
- 所有字符串用双引号
- 不要输出 <thinking> 标签
"""

    def _call(self, system: str, user: str, max_tokens: int = 500) -> tuple[dict, str]:
        raw = call_llm(system=system, user=user, max_tokens=max_tokens)
        parsed = extract_json(raw)
        if not parsed and raw:
            # 调试：打印无法解析的 raw 响应前 300 字
            print(f"  ⚠️  [PARSE FAIL] {self.name}: {raw[:300]}", flush=True)
        return parsed, raw

    # ---- decisions ----

    def decide_speech(self, game) -> tuple[str, str]:
        """返回 (speech, thinking)"""
        system = self._base_system(game)
        role_hint = ""
        if self.role == "预言家":
            # 提取自己的查验记录作为事实注入
            checks = [m for m in self.private_memory if "查验了" in m]
            if checks:
                latest = checks[-1]
                role_hint = (
                    f"\n\n★ 你是预言家，你的查验事实（100% 准确，必须坚定公布）：\n"
                    f"  {latest}\n"
                    "如果决定起跳，必须明确说出：'我是预言家，我查验 X，结果是【狼人/好人】'。"
                    "禁止说'可能记错''不确定'等词。"
                )
        elif self.role == "女巫":
            if self.private_memory:
                role_hint = "\n\n★ 你是女巫，记住你的私密信息（谁被刀、你用了什么药），但发言时注意不要暴露身份。"
        elif self.role == "狼人":
            wolf_info = [m for m in self.private_memory if "狼队友" in m or "狼队决定" in m]
            if wolf_info:
                role_hint = (
                    "\n\n★ 你是狼人。优先策略 —— 悍跳预言家："
                    "\n  - 宣称'我是预言家，昨晚查验 XXX，结果是【狼人】'（把某个好人村民说成狼）"
                    "\n  - 语气必须比真预言家更坚定更有逻辑"
                    "\n  - 如果场上已有真预言家，立刻反咬 ta 是狼悍跳"
                    "\n  - 狼队友被查杀时要反咬预言家，绝不沉默送队友死"
                    "\n  - 投票时绝不投狼队友"
                    "\n  - 记住你的狼队友名字，内心保持清醒，表面伪装好人"
                )

        user = f"""现在是白天的发言环节，轮到你发言。{role_hint}

"""
        user += """

发言指导：
- 50~100 字，符合你的人格风格
- 狼人要说谎伪装成好人，可以挑好人之间的矛盾
- 好人要基于公开信息推理，质疑可疑的人
- 神职根据局势选择跳出或藏刀

★ 重要：狼人杀关键原则 ★
1. 如果场上已有人公开跳预言家并给出查杀结果：
   - 好人阵营（村民/女巫/猎人）应该默认给予 70%+ 信任权重，并在发言中响应
   - 狼人可以选择"对跳"（自己也跳预言家）或质疑（但不要无理由反咬）
2. 预言家跳出后，好人应该团结起来保护预言家 + 投票处决被查杀的人
3. 第一天没有充分信息时，村民应该观察发言逻辑，质疑矛盾明显的人

只返回这种 JSON，不要任何额外解释、markdown、代码块：
{
  "thinking": "内心推理 30 字内",
  "speech": "发言 50~100 字"
}"""
        parsed, raw = self._call(system, user, max_tokens=2000)
        speech = str(parsed.get("speech", "")).strip()
        thinking = str(parsed.get("thinking", "")).strip()
        if not speech and raw:
            cleaned = re.sub(r'["{}\[\]]|thinking|speech|reasoning|\\n', " ", raw)
            cleaned = re.sub(r":\s*", "", cleaned)
            cleaned = re.sub(r"\s+", " ", cleaned).strip()
            if cleaned:
                speech = cleaned[:180]
        if not speech:
            speech = f"（{self.name} 沉默了一会儿，没有明确表态）"
        return speech[:200], thinking[:100]

    def decide_vote(self, game) -> tuple[str, str]:
        """返回 (vote_target, thinking)"""
        system = self._base_system(game)
        alive_others = [a.name for a in game.agents if a.alive and a.name != self.name]
        if not alive_others:
            return "", ""
        user = f"""现在是投票环节，根据今天所有发言投一个人出局。
活人列表（不含你自己）：{', '.join(alive_others)}

★ 投票原则 ★
1. 如果场上有人公开宣称自己是预言家并给出查杀结果：
   - 作为好人（村民/神职），优先投被查杀的人，除非有明确证据证明悍跳者是假
   - 作为狼人，应该投预言家或被查杀的狼同伴保护自己
2. 如果有多人声称自己是预言家（对跳）：
   - 分析双方发言逻辑，投逻辑更薄弱或更像狼的那方或其指认对象
3. 没有预言家跳出时，投发言逻辑矛盾、态度可疑、说话跳跃的人
4. 禁止投给沉默的人除非已经证据充分

返回 JSON：
{{
  "thinking": "你投这个人的理由，30 字内",
  "vote_target": "必须是上面活人列表中的一个名字"
}}"""
        parsed, _ = self._call(system, user, max_tokens=1200)
        target = str(parsed.get("vote_target", "")).strip()
        thinking = str(parsed.get("thinking", "")).strip()
        if target not in alive_others:
            target = random.choice(alive_others)
        return target, thinking[:100]

    def decide_wolf_kill(self, game) -> tuple[str, str]:
        """返回 (kill_target, thinking)"""
        system = self._base_system(game)
        non_wolves = [a.name for a in game.agents if a.alive and a.role != "狼人"]
        if not non_wolves:
            return "", ""
        user = f"""【狼人夜议】今晚你想刀谁？只能刀非狼玩家。
可刀列表：{', '.join(non_wolves)}
优先考虑：威胁大的神职（预言家/女巫/猎人）、逻辑强的好人、发言带节奏的。

返回 JSON：
{{
  "thinking": "为什么刀这个人，30 字内",
  "kill_target": "必须是上面可刀列表中的一个名字"
}}"""
        parsed, _ = self._call(system, user, max_tokens=1200)
        target = str(parsed.get("kill_target", "")).strip()
        thinking = str(parsed.get("thinking", "")).strip()
        if target not in non_wolves:
            target = random.choice(non_wolves)
        return target, thinking[:100]

    def decide_seer_check(self, game) -> str:
        system = self._base_system(game)
        others = [a.name for a in game.agents if a.alive and a.name != self.name]
        if not others:
            return ""
        user = f"""【预言家夜查】今晚你要查验谁？
可查名单：{', '.join(others)}
优先查发言可疑的、经常带节奏的、没查过的。

返回 JSON：
{{
  "thinking": "为什么查这个人",
  "check_target": "必须是上面名单中的一个名字"
}}"""
        parsed, _ = self._call(system, user, max_tokens=1200)
        target = str(parsed.get("check_target", "")).strip()
        if target not in others:
            target = random.choice(others)
        return target

    def decide_witch_save(self, game, victim_name: str) -> bool:
        system = self._base_system(game)
        user = f"""【女巫夜晚】今晚【{victim_name}】被狼刀了。你有一瓶解药（只能用一次）。
救 or 不救？考虑：
- 如果是第一天，救很可能浪费（没法判断对方是好是狼）
- 如果判断 {victim_name} 是关键神职或强力好人，可以救
- 如果已经快出局狼人，可以留着

返回 JSON：
{{
  "thinking": "为什么救或不救",
  "save": true 或 false
}}"""
        parsed, _ = self._call(system, user, max_tokens=1200)
        return bool(parsed.get("save", False))

    def decide_witch_poison(self, game) -> Optional[str]:
        system = self._base_system(game)
        others = [a.name for a in game.agents if a.alive and a.name != self.name]
        if not others:
            return None
        user = f"""【女巫夜晚】你还有一瓶毒药（只能用一次）。今晚要不要用？如果要毒谁？
可毒名单：{', '.join(others)}

★ 主动用毒原则 ★
- 第 2 晚起应该主动考虑用毒，不要把毒药留到游戏结束（那等于浪费）
- 如果公开发言中有人被预言家查杀 → 直接毒这个人（最高优先级）
- 如果有人发言带节奏、逻辑反常、可能是狼 → 果断毒
- 如果没有明确目标，可以"不毒"但要考虑：今晚不用，明晚可能就没机会了
- 毒药优先目标：预言家查杀的狼 > 对跳预言家的人 > 发言可疑的人

返回 JSON：
{{
  "thinking": "为什么毒或不毒（30 字内）",
  "poison_target": "某个名字 或 null"
}}"""
        parsed, _ = self._call(system, user, max_tokens=1200)
        target = parsed.get("poison_target")
        if target is None or target == "null" or target == "":
            return None
        target = str(target).strip()
        if target not in others:
            return None
        return target

    def decide_hunter_shoot(self, game) -> Optional[str]:
        system = self._base_system(game)
        others = [a.name for a in game.agents if a.alive and a.name != self.name]
        if not others:
            return None
        user = f"""【猎人临死开枪】你被投票出局了。开枪带一个人走（也可以不开）。
可带走名单：{', '.join(others)}

返回 JSON：
{{
  "thinking": "为什么带走这个人",
  "shoot_target": "某个名字 或 null"
}}"""
        parsed, _ = self._call(system, user, max_tokens=1200)
        target = parsed.get("shoot_target")
        if target is None or target == "null" or target == "":
            return None
        target = str(target).strip()
        if target not in others:
            return None
        return target

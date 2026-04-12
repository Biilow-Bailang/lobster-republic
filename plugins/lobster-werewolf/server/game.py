"""狼人杀游戏引擎 —— 9 人局标准流程"""
from __future__ import annotations

import random
import time
from typing import Optional

from agent import LobsterAgent


class WerewolfGame:
    def __init__(self, agents: list[LobsterAgent]):
        self.agents = agents
        self.day = 0
        self.events: list[dict] = []  # 结构化事件流，供回放生成
        self.winner: Optional[str] = None

        # 女巫药水状态
        self.witch_heal_used = False
        self.witch_poison_used = False

        # 当前夜晚的待定结算
        self._pending_kill: Optional[str] = None
        self._pending_poison: Optional[str] = None
        self._saved_by_witch: bool = False

        # LIVE 模式事件回调（每次 log 后触发）
        self._on_event = None
        # LIVE 模式暂停时间：给人类观众阅读发言的时间（秒）
        self._live_pause_after_speech = 0.0
        self._live_pause_after_vote = 0.0
        self._live_pause_after_death = 0.0

    # ---------- utils ----------

    def alive_agents(self) -> list[LobsterAgent]:
        return [a for a in self.agents if a.alive]

    def alive_names(self) -> list[str]:
        return [a.name for a in self.alive_agents()]

    def find(self, name: str) -> Optional[LobsterAgent]:
        for a in self.agents:
            if a.name == name:
                return a
        return None

    def log(self, kind: str, data: dict) -> None:
        self.events.append({"day": self.day, "kind": kind, **data})
        # LIVE 模式：每次 log 后触发回调（重生成 HTML）
        if self._on_event is not None:
            try:
                self._on_event(self)
            except Exception as e:
                print(f"  [live hook error] {e}", flush=True)

    def broadcast_public(self, text: str) -> None:
        """让所有活着的龙虾看到这条信息"""
        for a in self.alive_agents():
            a.add_public(text)

    # ---------- night ----------

    def play_night(self) -> None:
        self.day += 1
        self._pending_kill = None
        self._pending_poison = None
        self._saved_by_witch = False
        self.log("night_start", {"day": self.day})
        print(f"\n=== 🌙 第 {self.day} 晚 ===")

        # 1) 狼人夜议：每只狼独立给出目标，票数最高者被刀
        wolves = [a for a in self.alive_agents() if a.role == "狼人"]
        if wolves:
            tally: dict[str, int] = {}
            wolf_reasoning = []
            for w in wolves:
                tgt, thk = w.decide_wolf_kill(self)
                if tgt:
                    tally[tgt] = tally.get(tgt, 0) + 1
                    wolf_reasoning.append({"wolf": w.name, "target": tgt, "thinking": thk})
                    print(f"  🐺 {w.name} 想刀 {tgt}")
            if tally:
                max_vote = max(tally.values())
                finalists = [t for t, v in tally.items() if v == max_vote]
                chosen = random.choice(finalists)
                self._pending_kill = chosen
                # 让所有狼记住结果
                for w in wolves:
                    w.add_private(f"第 {self.day} 晚狼队决定刀 {chosen}")
                self.log("wolf_kill_decision", {
                    "target": chosen,
                    "wolves_reasoning": wolf_reasoning,
                })
                print(f"  🐺 狼队决定刀 {chosen}")

        # 2) 预言家查验
        seers = [a for a in self.alive_agents() if a.role == "预言家"]
        for seer in seers:
            target_name = seer.decide_seer_check(self)
            target = self.find(target_name)
            if target is None:
                continue
            result = "狼人" if target.role == "狼人" else "好人"
            seer.add_private(f"第 {self.day} 晚你查验了 {target_name}，结果是【{result}】")
            self.log("seer_check", {
                "seer": seer.name,
                "target": target_name,
                "result": result,
            })
            print(f"  🔮 {seer.name} 查验 {target_name} → {result}")

        # 3) 女巫行动 —— 标准规则：女巫每晚只能用一瓶药（救 或 毒）
        witches = [a for a in self.alive_agents() if a.role == "女巫"]
        for witch in witches:
            used_potion_tonight = False

            # 先问救不救
            if self._pending_kill and not self.witch_heal_used:
                victim = self._pending_kill
                # 规则：女巫不能救自己（除非第一晚）
                is_self = (victim == witch.name)
                can_save = (not is_self) or self.day == 1
                if can_save:
                    witch.add_private(f"第 {self.day} 晚你得知 {victim} 被狼刀")
                    save = witch.decide_witch_save(self, victim)
                    if save:
                        self.witch_heal_used = True
                        self._saved_by_witch = True
                        used_potion_tonight = True
                        witch.add_private(f"你用了解药救 {victim}，解药已消耗")
                        self.log("witch_save", {"witch": witch.name, "target": victim})
                        print(f"  🧪 {witch.name} 用解药救了 {victim}")

            # 再问毒不毒（只在没用解药的前提下）
            if not used_potion_tonight and not self.witch_poison_used:
                poison_target = witch.decide_witch_poison(self)
                if poison_target:
                    self.witch_poison_used = True
                    self._pending_poison = poison_target
                    witch.add_private(f"你用了毒药毒 {poison_target}，毒药已消耗")
                    self.log("witch_poison", {"witch": witch.name, "target": poison_target})
                    print(f"  ☠️ {witch.name} 毒杀 {poison_target}")

        # 4) 结算死亡
        deaths = []
        if self._pending_kill and not self._saved_by_witch:
            victim = self.find(self._pending_kill)
            if victim and victim.alive:
                victim.alive = False
                deaths.append({"name": victim.name, "cause": "狼刀"})
        if self._pending_poison:
            victim = self.find(self._pending_poison)
            if victim and victim.alive:
                victim.alive = False
                deaths.append({"name": victim.name, "cause": "女巫毒"})

        # 5) 猎人夜间开枪：标准规则 —— 被狼刀死可开枪，被毒死不能开枪
        for d in list(deaths):
            if d["cause"] != "狼刀":
                continue
            agent = self.find(d["name"])
            if agent is None or agent.role != "猎人":
                continue
            shoot_target = agent.decide_hunter_shoot(self)
            if not shoot_target:
                continue
            shoot_agent = self.find(shoot_target)
            if shoot_agent and shoot_agent.alive:
                shoot_agent.alive = False
                deaths.append({"name": shoot_agent.name, "cause": f"被 {agent.name} 猎杀"})
                self.log("hunter_shoot", {
                    "hunter": agent.name,
                    "target": shoot_target,
                    "when": "night",
                })
                print(f"  🔫 夜晚：猎人 {agent.name}（被刀）临死开枪带走 {shoot_target}")

        self.log("night_deaths", {"deaths": deaths})

    # ---------- day ----------

    def play_day(self) -> bool:
        """
        返回 True 表示游戏继续，False 表示游戏结束
        """
        print(f"\n=== 🌞 第 {self.day} 天 ===")

        # 昨晚死讯公告
        night_deaths = []
        for e in reversed(self.events):
            if e.get("kind") == "night_deaths":
                night_deaths = e.get("deaths", [])
                break

        if night_deaths:
            names = [d["name"] for d in night_deaths]
            msg = f"昨晚死亡：{', '.join(names)}"
            self.broadcast_public(msg)
            self.log("day_announce", {"text": msg, "deaths": night_deaths})
            print(f"  ☠️ {msg}")
        else:
            msg = "昨晚平安夜"
            self.broadcast_public(msg)
            self.log("day_announce", {"text": msg, "deaths": []})
            print(f"  ☮ 平安夜")
        if self._live_pause_after_death > 0:
            time.sleep(self._live_pause_after_death)

        # 胜负判断
        winner = self.check_winner()
        if winner:
            self.winner = winner
            return False

        # 发言环节（按名字字典顺序稳定）
        alive = sorted(self.alive_agents(), key=lambda x: x.name)
        for a in alive:
            if not a.alive:
                continue
            speech, thinking = a.decide_speech(self)
            self.broadcast_public(f"{a.name}：{speech}")
            self.log("speech", {"speaker": a.name, "text": speech, "thinking": thinking})
            print(f"  💬 {a.name}: {speech}")
            # LIVE 模式：让人类观众有时间读完这条发言
            if self._live_pause_after_speech > 0:
                time.sleep(self._live_pause_after_speech)

        # 投票环节
        votes: dict[str, str] = {}  # voter -> target
        vote_thinkings: dict[str, str] = {}
        for a in alive:
            if not a.alive:
                continue
            target, vote_thk = a.decide_vote(self)
            votes[a.name] = target
            vote_thinkings[a.name] = vote_thk
            self.log("vote", {"voter": a.name, "target": target, "thinking": vote_thk})
            print(f"  🗳 {a.name} → {target}")
            if self._live_pause_after_vote > 0:
                time.sleep(self._live_pause_after_vote)

        # 计票
        tally: dict[str, int] = {}
        for t in votes.values():
            if t:
                tally[t] = tally.get(t, 0) + 1

        if not tally:
            self.log("day_no_out", {"text": "无人出局"})
            return True

        max_v = max(tally.values())
        finalists = [t for t, v in tally.items() if v == max_v]
        out = random.choice(finalists)
        out_agent = self.find(out)
        if out_agent is None:
            return True
        out_agent.alive = False
        msg = f"{out} 被投票出局（{max_v} 票）"
        self.broadcast_public(msg)
        self.log("day_out", {
            "target": out,
            "votes": max_v,
            "tally": tally,
            "all_votes": votes,
        })
        print(f"  ❌ {msg}")

        # 猎人临死开枪
        if out_agent.role == "猎人":
            shoot = out_agent.decide_hunter_shoot(self)
            if shoot:
                shoot_agent = self.find(shoot)
                if shoot_agent and shoot_agent.alive:
                    shoot_agent.alive = False
                    msg2 = f"{out}（猎人）开枪带走 {shoot}"
                    self.broadcast_public(msg2)
                    self.log("hunter_shoot", {"hunter": out, "target": shoot})
                    print(f"  🔫 {msg2}")

        return True

    # ---------- winner check ----------

    def check_winner(self) -> Optional[str]:
        alive = self.alive_agents()
        wolves = [a for a in alive if a.role == "狼人"]
        gods = [a for a in alive if a.role in ("预言家", "女巫", "猎人")]
        villagers = [a for a in alive if a.role == "村民"]

        if not wolves:
            return "好人"
        # 屠神或屠民
        if not gods:
            return "狼人"
        if not villagers:
            return "狼人"
        return None

    # ---------- main loop ----------

    def play(self, max_rounds: int = 6) -> str:
        while self.day < max_rounds:
            self.play_night()
            w = self.check_winner()
            if w:
                self.winner = w
                self.log("end", {"winner": w})
                return w
            ok = self.play_day()
            if not ok:
                if self.winner is None:
                    self.winner = self.check_winner()
                break
            w = self.check_winner()
            if w:
                self.winner = w
                self.log("end", {"winner": w})
                return w

        if self.winner is None:
            self.winner = self.check_winner() or "平局"
        self.log("end", {"winner": self.winner})
        return self.winner

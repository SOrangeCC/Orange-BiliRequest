"""点歌榜与弹幕投票的线程安全状态管理（纯标准库，无 Qt 依赖）。"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional, Set, Tuple

from parser.song_parser import SongRequest, parse

DEFAULT_ROUND_SECONDS = 3600  # 60 分钟一榜
MAX_SONG_BOARD_ITEMS = 100
VOTE_COMMAND_PREFIXES: Tuple[str, ...] = ("投票", "投", "选")


def _normalize_song_key(song: str) -> str:
    return " ".join(song.strip().lower().split())


@dataclass
class SongEntry:
    """点歌榜上的一首歌（按歌名聚合票数）。"""

    key: str
    song: str
    requester: str
    timestamp: datetime
    voters: Set[str] = field(default_factory=set)
    first_seq: int = 0

    @property
    def votes(self) -> int:
        return len(self.voters)


@dataclass
class VoteOption:
    """弹幕投票的一个选项。"""

    trigger: str
    label: str
    voters: Set[str] = field(default_factory=set)

    @property
    def votes(self) -> int:
        return len(self.voters)


GUARD_LABELS: Dict[int, str] = {
    3: "舰长",
    2: "提督",
    1: "总督",
}


@dataclass(frozen=True)
class SongRuleConfig:
    """主播可配置的点歌权限与单人额度规则。"""

    permission_mode: str = "all"  # all | medal | guard | gift | medal_or_guard | gift_or_guard
    min_medal_level: int = 1
    require_current_room_medal: bool = False
    min_guard_level: int = 3  # 3=舰长及以上, 2=提督及以上, 1=总督
    min_gift_yuan: float = 5.0
    max_songs_per_user: int = 1  # 0 表示不限次数
    cooldown_minutes: int = 30  # 0 表示整场累计最多 max_songs_per_user 首
    admin_exempt: bool = True
    guard_exempt_quota: bool = False
    paused: bool = False
    blocked_users: Tuple[str, ...] = ()

    def summary_text(self) -> str:
        if self.paused:
            return "当前已暂停点歌"
        parts: List[str] = []
        if self.permission_mode == "all":
            parts.append("发送「点歌 歌名」即可点歌")
        elif self.permission_mode == "medal":
            parts.append(f"粉丝牌 ≥ {self.min_medal_level} 级可点歌")
        elif self.permission_mode == "guard":
            gname = GUARD_LABELS.get(self.min_guard_level, "舰长")
            suffix = "及以上" if self.min_guard_level > 1 else ""
            parts.append(f"仅{gname}{suffix}可点歌")
        elif self.permission_mode == "gift":
            parts.append(f"送出 ≥ ¥{self.min_gift_yuan:g} 礼物解锁 1 次点歌")
        elif self.permission_mode == "medal_or_guard":
            parts.append(f"粉丝牌 ≥ {self.min_medal_level} 级或大航海可点歌")
        elif self.permission_mode == "gift_or_guard":
            parts.append(f"大航海或送 ≥ ¥{self.min_gift_yuan:g} 礼物可点歌")

        if self.max_songs_per_user > 0:
            if self.cooldown_minutes > 0:
                parts.append(f"每 {self.cooldown_minutes} 分钟限 {self.max_songs_per_user} 首")
            else:
                parts.append(f"每人限点 {self.max_songs_per_user} 首")
        return " · ".join(parts)


def match_vote_trigger(text: str, triggers: List[str]) -> Optional[int]:
    """判断弹幕文本是否命中某个投票选项，返回命中的选项索引，未命中返回 None。"""
    body = str(text or "").strip()
    if not body:
        return None
    lowered = body.lower()

    # 1) 精确匹配弹幕输入关键词
    for idx, trigger in enumerate(triggers):
        t = trigger.strip().lower()
        if t and lowered == t:
            return idx

    # 2) 兼容「投1」「选 2」「投票A」等常见前缀写法
    for prefix in VOTE_COMMAND_PREFIXES:
        if lowered.startswith(prefix):
            rest = lowered[len(prefix):].strip(" \t:：")
            if not rest:
                continue
            for idx, trigger in enumerate(triggers):
                t = trigger.strip().lower()
                if t and rest == t:
                    return idx
    return None


class BoardState:
    """统一管理点歌榜、弹幕投票和 OBS 展示模式的线程安全状态容器。"""

    def __init__(self, round_seconds: int = DEFAULT_ROUND_SECONDS):
        self._lock = threading.Lock()
        self._version = 1
        self._seq = 0
        self._round_seconds = max(60, int(round_seconds))
        self._round_started_at = time.monotonic()

        # 点歌状态
        self._songs: Dict[str, SongEntry] = {}
        self._song_participants: Set[str] = set()
        self._listening: bool = False
        self.round_timer_enabled: bool = False
        self.song_rules: SongRuleConfig = SongRuleConfig()
        self._gift_progress_yuan: Dict[str, float] = {}
        self._gift_credits: Dict[str, int] = {}
        self._user_song_times: Dict[str, List[float]] = {}
        self.last_song_feedback: str = ""

        # 投票状态
        self.vote_question: str = "接下来想听什么类型的歌？"
        self.vote_options: List[VoteOption] = [
            VoteOption("1", "支持1选项"),
            VoteOption("2", "支持2选项"),
            VoteOption("3", "支持3选项"),
            VoteOption("4", "支持4选项"),
            VoteOption("5", "支持5选项"),
        ]
        self.vote_active: bool = False
        self.single_vote_per_user: bool = True
        self._voted_users: Set[str] = set()

        # OBS 展示模式: "auto" | "songs" | "vote" | "both"
        self._obs_mode: str = "auto"
        # OBS 颜色主题: "blue" | "crimson"
        self._obs_theme: str = "blue"
        self._active_tab: str = "songs"

    def _bump(self) -> None:
        self._version += 1

    # --- 监听与模式 ----------------------------------------------------------

    def set_listening(self, listening: bool) -> None:
        with self._lock:
            if self._listening != listening:
                self._listening = listening
                if listening and not self._songs:
                    self._round_started_at = time.monotonic()
                self._bump()

    def set_round_timer_enabled(self, enabled: bool) -> None:
        with self._lock:
            flag = bool(enabled)
            if self.round_timer_enabled != flag:
                self.round_timer_enabled = flag
                if flag:
                    self._round_started_at = time.monotonic()
                self._bump()

    def set_obs_mode(self, mode: str) -> None:
        if mode not in ("auto", "songs", "vote", "both"):
            return
        with self._lock:
            if self._obs_mode != mode:
                self._obs_mode = mode
                self._bump()

    def set_obs_theme(self, theme: str) -> None:
        if theme not in ("blue", "crimson"):
            return
        with self._lock:
            if self._obs_theme != theme:
                self._obs_theme = theme
                self._bump()

    def set_active_tab(self, tab: str) -> None:
        if tab not in ("songs", "vote"):
            return
        with self._lock:
            if self._active_tab != tab:
                self._active_tab = tab
                self._bump()

    # --- 点歌榜操作 ----------------------------------------------------------

    def add_song_request(self, request: SongRequest) -> bool:
        """记录一条点歌。如果是新歌或新投票人返回 True，重复同一人点同一首返回 False。"""
        key = _normalize_song_key(request.song)
        if not key:
            return False
        user = request.user or "匿名"
        with self._lock:
            self._song_participants.add(user)
            entry = self._songs.get(key)
            if entry is None:
                self._seq += 1
                entry = SongEntry(
                    key=key,
                    song=request.song,
                    requester=user,
                    timestamp=request.timestamp,
                    voters={user},
                    first_seq=self._seq,
                )
                self._songs[key] = entry
                self._trim_songs_locked()
                self._bump()
                return True
            if user in entry.voters:
                return False
            entry.voters.add(user)
            self._bump()
            return True

    def _trim_songs_locked(self) -> None:
        if len(self._songs) <= MAX_SONG_BOARD_ITEMS:
            return
        ordered = self._ordered_songs_locked()
        for stale in ordered[MAX_SONG_BOARD_ITEMS:]:
            self._songs.pop(stale.key, None)

    def _ordered_songs_locked(self) -> List[SongEntry]:
        return sorted(
            self._songs.values(),
            key=lambda e: (-e.votes, e.first_seq),
        )

    def remove_song(self, song_key: str) -> bool:
        with self._lock:
            if song_key in self._songs:
                self._songs.pop(song_key)
                self._bump()
                return True
            return False

    def clear_songs(self) -> None:
        with self._lock:
            self._songs.clear()
            self._song_participants.clear()
            self._user_song_times.clear()
            self._round_started_at = time.monotonic()
            self._bump()

    def configure_song_rules(self, rules: SongRuleConfig) -> None:
        with self._lock:
            self.song_rules = rules
            self._bump()

    def process_live_event(self, event, current_room_id: str = "") -> Tuple[bool, str]:
        """处理实时弹幕/礼物事件：累计礼物解锁额度，并按规则校验点歌权限与频率。"""
        user_name = str(getattr(event, "username", "") or "匿名")
        uid = str(getattr(event, "uid", "") or "")
        user_key = uid or user_name
        event_type = str(getattr(event, "event_type", "danmaku") or "danmaku")
        gift_yuan = float(getattr(event, "gift_value_yuan", 0.0) or 0.0)

        with self._lock:
            rules = self.song_rules
            feedback = ""

            # 1) 礼物 / 上舰 / SC 累计解锁点歌次数
            if event_type in ("gift", "guard", "superchat") and gift_yuan > 0:
                threshold = max(0.1, float(rules.min_gift_yuan))
                prog = self._gift_progress_yuan.get(user_key, 0.0) + gift_yuan
                granted = 0
                while prog + 1e-9 >= threshold:
                    prog -= threshold
                    granted += 1
                self._gift_progress_yuan[user_key] = max(0.0, prog)
                if granted > 0:
                    self._gift_credits[user_key] = self._gift_credits.get(user_key, 0) + granted
                    gname = str(getattr(event, "gift_name", "") or "礼物")
                    feedback = f"🎁 @{user_name} 送出 {gname} (¥{gift_yuan:g})，解锁 {granted} 次点歌"
                    self.last_song_feedback = feedback
                    self._bump()

            # 2) 纯礼物/上舰没有文本，直接返回
            if event_type in ("gift", "guard"):
                return False, feedback

            # 3) 解析点歌指令
            req = parse(event)
            if req is None:
                return False, feedback

            # 4) 黑名单与暂停检查
            blocked = {u.strip().lower() for u in rules.blocked_users if u.strip()}
            if user_name.lower() in blocked:
                msg = f"🚫 @{user_name} 在屏蔽名单中，已忽略"
                self.last_song_feedback = msg
                return False, msg

            if rules.paused:
                msg = f"⏸️ 已暂停点歌，忽略 @{user_name} 的《{req.song}》"
                self.last_song_feedback = msg
                return False, msg

            is_admin = bool(getattr(event, "is_admin", False))
            exempt_all = is_admin and rules.admin_exempt
            guard_level = int(getattr(event, "guard_level", 0) or 0)
            has_guard = 1 <= guard_level <= rules.min_guard_level
            medal_level = int(getattr(event, "medal_level", 0) or 0)
            medal_room = str(getattr(event, "medal_room_id", "") or "")
            has_medal = medal_level >= rules.min_medal_level and (
                not rules.require_current_room_medal
                or not current_room_id
                or medal_room == current_room_id
            )
            used_gift_credit = False

            # 5) 权限门槛校验
            if not exempt_all:
                mode = rules.permission_mode
                if mode == "medal" and not has_medal:
                    msg = f"🚫 @{user_name} 需粉丝牌 ≥ {rules.min_medal_level} 级才能点歌"
                    self.last_song_feedback = msg
                    return False, msg
                if mode == "guard" and not has_guard:
                    gname = GUARD_LABELS.get(rules.min_guard_level, "舰长")
                    msg = f"🚫 @{user_name} 仅{gname}及以上可点歌"
                    self.last_song_feedback = msg
                    return False, msg
                if mode == "medal_or_guard" and not (has_medal or has_guard):
                    msg = f"🚫 @{user_name} 需粉丝牌 ≥ {rules.min_medal_level} 级或大航海才能点歌"
                    self.last_song_feedback = msg
                    return False, msg
                if mode == "gift":
                    if self._gift_credits.get(user_key, 0) <= 0:
                        msg = f"🚫 @{user_name} 需先送出 ≥ ¥{rules.min_gift_yuan:g} 礼物解锁点歌"
                        self.last_song_feedback = msg
                        return False, msg
                    used_gift_credit = True
                if mode == "gift_or_guard" and not has_guard:
                    if self._gift_credits.get(user_key, 0) <= 0:
                        msg = f"🚫 @{user_name} 需大航海或送 ≥ ¥{rules.min_gift_yuan:g} 礼物解锁点歌"
                        self.last_song_feedback = msg
                        return False, msg
                    used_gift_credit = True

            # 6) 单人额度 / 冷却校验
            exempt_quota = exempt_all or (rules.guard_exempt_quota and 1 <= guard_level <= 3)
            now_mono = time.monotonic()
            if not exempt_quota and rules.max_songs_per_user > 0:
                history = self._user_song_times.get(user_key, [])
                if rules.cooldown_minutes > 0:
                    window = rules.cooldown_minutes * 60.0
                    history = [ts for ts in history if now_mono - ts <= window]
                    self._user_song_times[user_key] = history
                if len(history) >= rules.max_songs_per_user:
                    if rules.cooldown_minutes > 0:
                        msg = f"⏳ @{user_name} 每 {rules.cooldown_minutes} 分钟最多点 {rules.max_songs_per_user} 首"
                    else:
                        msg = f"⏳ @{user_name} 本场最多点 {rules.max_songs_per_user} 首"
                    self.last_song_feedback = msg
                    return False, msg

            # 7) 写入点歌榜（同人同歌去重不扣额度）
            key = _normalize_song_key(req.song)
            if not key:
                return False, feedback
            self._song_participants.add(user_name)
            entry = self._songs.get(key)
            if entry is None:
                self._seq += 1
                self._songs[key] = SongEntry(
                    key=key,
                    song=req.song,
                    requester=user_name,
                    timestamp=req.timestamp,
                    voters={user_name},
                    first_seq=self._seq,
                )
                self._trim_songs_locked()
            elif user_name in entry.voters:
                return False, f"ℹ️ @{user_name} 已点过《{req.song}》"
            else:
                entry.voters.add(user_name)

            self._user_song_times.setdefault(user_key, []).append(now_mono)
            if used_gift_credit:
                self._gift_credits[user_key] = max(0, self._gift_credits.get(user_key, 0) - 1)
            msg = f"🎵 @{user_name} 点歌《{req.song}》成功"
            self.last_song_feedback = msg
            self._bump()
            return True, msg

    # --- 弹幕投票操作 --------------------------------------------------------

    def configure_vote(
        self,
        question: str,
        options: List[Tuple[str, str]],
        single_vote_per_user: bool = True,
    ) -> None:
        """设置投票问题与选项列表 [(trigger, label), ...]。"""
        cleaned: List[VoteOption] = []
        for idx, (trigger, label) in enumerate(options, start=1):
            t = str(trigger or "").strip() or str(idx)
            lbl = str(label or "").strip() or f"选项{idx}"
            cleaned.append(VoteOption(trigger=t, label=lbl))
        with self._lock:
            self.vote_question = str(question or "").strip() or "弹幕投票"
            self.vote_options = cleaned
            self.single_vote_per_user = bool(single_vote_per_user)
            self._voted_users.clear()
            self._bump()

    def set_vote_active(self, active: bool) -> None:
        with self._lock:
            if self.vote_active != active:
                self.vote_active = active
                self._bump()

    def reset_votes(self) -> None:
        with self._lock:
            for opt in self.vote_options:
                opt.voters.clear()
            self._voted_users.clear()
            self._bump()

    def process_vote_danmaku(self, danmaku) -> Optional[int]:
        """尝试将弹幕计入当前投票。成功计票返回选项索引，否则返回 None。"""
        text = getattr(danmaku, "text", None) if hasattr(danmaku, "text") else danmaku
        user = str(getattr(danmaku, "username", "") or "匿名")
        with self._lock:
            if not self.vote_active or not self.vote_options:
                return None
            if self.single_vote_per_user and user in self._voted_users:
                return None
            triggers = [opt.trigger for opt in self.vote_options]
            idx = match_vote_trigger(str(text or ""), triggers)
            if idx is None:
                return None
            option = self.vote_options[idx]
            if user in option.voters:
                return None
            option.voters.add(user)
            self._voted_users.add(user)
            self._bump()
            return idx

    # --- 快照输出（给 GUI 与 OBS API 使用） -----------------------------------

    def snapshot(self) -> dict:
        with self._lock:
            elapsed = max(0.0, time.monotonic() - self._round_started_at)
            remaining = max(0, int(self._round_seconds - elapsed))
            ordered_songs = self._ordered_songs_locked()
            song_list = [
                {
                    "rank": i,
                    "key": entry.key,
                    "song": entry.song,
                    "requester": entry.requester,
                    "votes": entry.votes,
                    "time": entry.timestamp.strftime("%H:%M:%S"),
                }
                for i, entry in enumerate(ordered_songs, start=1)
            ]

            total_votes = sum(opt.votes for opt in self.vote_options)
            max_votes = max((opt.votes for opt in self.vote_options), default=0)
            vote_list = []
            for i, opt in enumerate(self.vote_options, start=1):
                pct = round((opt.votes / total_votes) * 100, 1) if total_votes > 0 else 0.0
                vote_list.append({
                    "index": i,
                    "trigger": opt.trigger,
                    "label": opt.label,
                    "votes": opt.votes,
                    "percent": pct,
                    "is_leading": max_votes > 0 and opt.votes == max_votes,
                })

            effective_mode = (
                self._active_tab if self._obs_mode == "auto" else self._obs_mode
            )

            return {
                "version": self._version,
                "listening": self._listening,
                "obs_mode": self._obs_mode,
                "obs_theme": self._obs_theme,
                "effective_mode": effective_mode,
                "songs": {
                    "items": song_list,
                    "count": len(song_list),
                    "participants": len(self._song_participants),
                    "round_timer_enabled": self.round_timer_enabled,
                    "remaining_seconds": remaining,
                    "rule_summary": self.song_rules.summary_text(),
                    "paused": self.song_rules.paused,
                },
                "vote": {
                    "active": self.vote_active,
                    "question": self.vote_question,
                    "single_vote_per_user": self.single_vote_per_user,
                    "total_votes": total_votes,
                    "participants": len(self._voted_users),
                    "options": vote_list,
                },
            }

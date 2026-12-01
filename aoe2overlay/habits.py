"""Play habits of known players (beta).

Source: age-stammtisch.de/liga/api.php?action=habits – per player the last 40 normal games with civ, map group,
opening and the units they trained (taken from the public replays of finished games, the same data the
website's "Spielstil" and "Eröffnungen" views show). Nothing here is guessed: the overlay only summarises
what the player actually built.

Players without Stammtisch replays (guests, AI) simply have no habits.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import urllib.request
from dataclasses import dataclass, field

from .civdata import Civ, find_civ, load_civs
from .config import user_dir

log = logging.getLogger("aoe2overlay")

API = os.environ.get("AOE2_HABITS_API", "https://age-stammtisch.de/liga/api.php") + "?action=habits&pids={pids}&civs={civs}"
USER_AGENT = "aoe2-counter-overlay-beta (+https://github.com/j-n-w/aoe2-overlay)"
CACHE = "habits_cache.json"

# trained base unit id (as recorded in the replay) -> unit line (keys as in counters.LINES)
LINE_OF: dict[int, str] = {
    93: "spear", 329: "camel", 38: "knight", 448: "scout", 1755: "scout", 2550: "scout",
    4: "archer", 2579: "archer", 7: "skirm", 39: "cav_archer", 74: "militia", 2552: "militia",
    5: "hand_cannon", 280: "mangonel", 279: "scorpion", 751: "eagle", 125: "monk",
    1132: "elephant", 1370: "steppe_lancer", 185: "slinger",
}
LINE_LABEL = {
    "spear": "Spearmen", "camel": "Camels", "knight": "Knights", "scout": "Scouts", "archer": "Archers",
    "skirm": "Skirmishers", "cav_archer": "Cav Archers", "militia": "Militia", "hand_cannon": "Hand Cannons",
    "mangonel": "Mangonels", "scorpion": "Scorpions", "eagle": "Eagles", "monk": "Monks",
    "elephant": "Elephants", "steppe_lancer": "Steppe Lancers", "slinger": "Slingers", "uu": "unique units",
}
OPENING = {"dr": "Drush", "sc": "Scouts", "mi": "Men-at-Arms", "ar": "Archers", "ea": "Eagles",
           "fc": "Fast Castle", "fe": "Late Castle", "ab": "Spears/Skirms"}
AFTER_FC = {"kn": "Cavalry", "xb": "Ranged", "in": "Infantry", "mo": "Monks", "si": "Siege", "uu": "Unique",
            "bo": "Boom", "fi": "Fast Imp", "fc": "Fast Castle", "fe": "Late Castle"}
MAP_LABEL = {"arena": "Arena", "arabia": "Arabia", "rf": "Rage Forest", "other": "other maps"}

MIN_UNITS = 5        # a game counts as "built X" from this many units on
MIN_SHARE = 0.12     # a unit type is a habit when it makes up at least this share of their army on average
MAX_ITEMS = 3


@dataclass
class Habit:
    games: int
    scope: str                                   # e.g. "as Franks on Arena", "on Rage Forest", "all maps"
    items: list[tuple[str, str, float]] = field(default_factory=list)   # (key, label, average army share)
    opening: list[tuple[str, int]] = field(default_factory=list)        # (label, games), most common first
    opening_games: int = 0
    unit_ids: dict[str, int] = field(default_factory=dict)              # unique key -> unit id (this civ)
    player_civ: dict[str, float] = field(default_factory=dict)  # army share per unit type, this player with this civ
    player_civ_games: int = 0
    group_civ: dict[str, float] = field(default_factory=dict)   # same for all Stammtisch players with this civ
    group_civ_games: int = 0


def map_cat(map_name: str | None, map_enum: str | None = None) -> str:
    s = f"{map_name or ''} {map_enum or ''}".lower()
    if "rage forest" in s or "rage_forest" in s:
        return "rf"
    if "arena" in s:
        return "arena"
    if "arabia" in s or "arabien" in s:
        return "arabia"
    return "other"


_UNIQUE: dict[int, str] | None = None


def _unique_ids() -> dict[int, str]:
    """Base unit id of every civ's unique land unit -> techtree civ key."""
    global _UNIQUE
    if _UNIQUE is None:
        from .counters import unique_unit_ids
        _UNIQUE = {}
        for c in load_civs().values():
            for uid in unique_unit_ids(c):
                _UNIQUE.setdefault(uid, c.key)
    return _UNIQUE


def _key(uid: int, civ: Civ | None) -> str | None:
    """Line key, 'u<id>' for a unique unit of the civ in question, 'uu' for other unique units."""
    if uid in LINE_OF:
        return LINE_OF[uid]
    if uid in _unique_ids():
        return f"u{uid}" if civ and uid in civ.units else "uu"
    return None


def _opening(g: dict) -> str | None:
    op, o2 = g.get("op"), g.get("o2")
    if op not in OPENING:
        return None
    return OPENING[op] + (f" → {AFTER_FC[o2]}" if o2 in AFTER_FC else "")


def army_shares(games: list[dict], civ: Civ) -> tuple[dict[str, float], int]:
    """Average army share per unit type over these games (games with fewer than MIN_UNITS units are skipped)."""
    total: dict[str, float] = {}
    n = 0
    for g in games:
        per: dict[str, int] = {}
        for k, v in (g.get("u") or {}).items():
            key = _key(int(k), civ)
            if key and v:
                per[key] = per.get(key, 0) + int(v)
        t = sum(per.values())
        if t < MIN_UNITS:
            continue
        n += 1
        for key, v in per.items():
            total[key] = total.get(key, 0.0) + v / t
    return ({k: v / n for k, v in total.items()} if n else {}), n


def summarise(games: list[dict], civ: Civ | None, mc: str) -> Habit | None:
    """Pick the narrowest group with enough games: same civ (+map), else same map, else all games."""
    if not games:
        return None
    ck = civ.key.lower() if civ else None
    same_civ = [g for g in games if ck and (find_civ(g.get("c") or "") or civ).key.lower() == ck] if civ else []
    same_civ_map = [g for g in same_civ if g.get("mc") == mc]
    same_map = [g for g in games if g.get("mc") == mc]
    cname = civ.name if civ else ""
    for sel, scope, need in ((same_civ_map, f"as {cname} on {MAP_LABEL[mc]}", 3), (same_civ, f"as {cname}", 3),
                             (same_map, f"on {MAP_LABEL[mc]}", 4), (games, "all maps", 4)):
        if len(sel) >= need:
            break
    else:
        return None

    from .counters import unit_name
    share: dict[str, float] = {}
    used: dict[str, int] = {}
    counted = 0
    unit_ids: dict[str, int] = {}
    for g in sel:
        per: dict[str, int] = {}
        for k, n in (g.get("u") or {}).items():
            key = _key(int(k), civ)
            if key and n:
                per[key] = per.get(key, 0) + int(n)
                if key.startswith("u") and key != "uu":
                    unit_ids[key] = int(k)
        total = sum(per.values())
        if total < MIN_UNITS:
            continue
        counted += 1
        for key, n in per.items():
            share[key] = share.get(key, 0.0) + n / total
            if n >= MIN_UNITS:
                used[key] = used.get(key, 0) + 1
    if not counted:
        return None
    items = []
    for key, s in sorted(share.items(), key=lambda x: -x[1]):
        avg = s / counted
        if avg < MIN_SHARE or len(items) >= MAX_ITEMS:
            continue
        label = unit_name(unit_ids[key]) if key in unit_ids else LINE_LABEL.get(key, key)
        items.append((key, label, avg))

    opening: dict[str, int] = {}
    op_games = [g for g in sel if g.get("mc") == mc] or sel
    for g in op_games:
        o = _opening(g)
        if o:
            opening[o] = opening.get(o, 0) + 1
    ops = sorted(opening.items(), key=lambda x: -x[1])
    return Habit(games=len(sel), scope=scope, items=items, opening=ops[:2], opening_games=len(op_games), unit_ids=unit_ids)


class HabitStore:
    """Loads habits for the players of a match in the background; on_change() is called when data arrived."""

    def __init__(self, on_change):
        self.on_change = on_change
        self.data: dict[int, list[dict]] = {}
        self.civ_data: dict[str, list[dict]] = {}
        self.loading: set[int] = set()
        self.failed = False
        self._lock = threading.Lock()
        self._load_cache()

    def _cache_path(self):
        return user_dir() / CACHE

    def _load_cache(self) -> None:
        try:
            raw = json.loads(self._cache_path().read_text(encoding="utf-8"))
            self.data = {int(k): v for k, v in raw.get("p", {}).items()}
            self.civ_data = dict(raw.get("c", {}))
        except (OSError, ValueError, AttributeError):
            self.data, self.civ_data = {}, {}

    def _save_cache(self) -> None:
        try:
            self._cache_path().write_text(json.dumps({"p": self.data, "c": self.civ_data}), encoding="utf-8")
        except OSError:
            pass

    def request(self, pids: list[int], civs: list[str]) -> None:
        """Fetch fresh habits for these players and civs (once per match; cached data is used meanwhile)."""
        pids = [p for p in pids if p and p > 0 and p not in self.loading][:8]
        civs = sorted({c for c in civs if c})[:8]
        if not pids and not civs:
            return
        self.loading.update(pids or [-1])
        threading.Thread(target=self._fetch, args=(pids or [-1], civs), daemon=True).start()

    def _fetch(self, pids: list[int], civs: list[str]) -> None:
        try:
            req = urllib.request.Request(API.format(pids=",".join(str(p) for p in pids if p > 0), civs=",".join(civs)),
                                         headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=8) as r:
                j = json.loads(r.read().decode("utf-8"))
            got = {int(k): v for k, v in (j.get("p") or {}).items()}
            with self._lock:
                for p in pids:
                    if p > 0:
                        self.data[p] = got.get(p, [])
                for c in civs:
                    self.civ_data[c] = (j.get("c") or {}).get(c, [])
                self._save_cache()
            self.failed = False
            log.info("habits loaded for %s (%s with games)", pids, len(got))
        except Exception as e:  # offline or site down: keep the cached data
            self.failed = True
            log.warning("habits: %r", e)
        finally:
            self.loading.difference_update(pids)
            self.on_change()

    def habit(self, pid: int | None, civ: Civ | None, civ_enum: str | None, mc: str) -> Habit | None:
        """Summary for one enemy. Also carries what this player and the whole group build with this civ,
        which orders the key units (counters.counters_for)."""
        with self._lock:
            games = list(self.data.get(pid) or []) if pid else []
            group = list(self.civ_data.get((civ_enum or "").lower()) or [])
        h = summarise(games, civ, mc) if games else None
        if civ is None:
            return h
        mine = [g for g in games if (find_civ(g.get("c") or "") or civ).key == civ.key]
        pc, pn = army_shares(mine, civ)
        gc, gn = army_shares(group, civ)
        if not h and not pn and not gn:
            return None
        h = h or Habit(games=0, scope="")
        h.player_civ, h.player_civ_games, h.group_civ, h.group_civ_games = pc, pn, gc, gn
        return h

"""Three-player Dou Dizhu with points local to the table."""

from collections import Counter, defaultdict
from random import SystemRandom
from typing import NamedTuple


RANKS = "3456789TJQKA2"
DECK = [rank + suit for rank in RANKS for suit in "CDHS"] + ["BJ", "RJ"]
RANK = {card: i // 4 for i, card in enumerate(DECK[:52])} | {"BJ": 13, "RJ": 14}
RNG = SystemRandom()


class Shape(NamedTuple):
    kind: str
    label: str
    copies: int
    minimum_run: int = 1
    wings: int = 0       # attachment groups per core rank
    wing_width: int = 1


SHAPES = (
    Shape("single", "单张", 1), Shape("pair", "对子", 2), Shape("triple", "三张", 3),
    Shape("bomb", "炸弹", 4), Shape("straight", "顺子", 1, 5),
    Shape("pair_run", "连对", 2, 3), Shape("plane", "飞机", 3, 2),
    Shape("triple_single", "三带一", 3, wings=1),
    Shape("triple_pair", "三带一对", 3, wings=1, wing_width=2),
    Shape("plane_singles", "飞机带单", 3, 2, 1), Shape("plane_pairs", "飞机带对", 3, 2, 1, 2),
    Shape("four_singles", "四带二", 4, wings=2),
    Shape("four_pairs", "四带两对", 4, wings=2, wing_width=2),
)
LABELS = {shape.kind: shape.label for shape in SHAPES} | {"rocket": "王炸"}


class Combo(NamedTuple):
    kind: str
    high: int
    size: int


def _cores(counts, shape, run):
    for start in sorted(counts):
        if run > 1 and start + run - 1 >= RANKS.index("2"):
            break
        core = range(start, start + run)
        if all(counts.get(rank, 0) >= shape.copies for rank in core):
            yield core


def classify(cards):
    """Classify distinct physical cards. A single-wing pair may be split as two wings."""
    if not isinstance(cards, (tuple, list)) or not 1 <= len(cards) <= 20:
        return None
    if any(not isinstance(card, str) or card not in RANK for card in cards) or len(set(cards)) != len(cards):
        return None
    if set(cards) == {"BJ", "RJ"}:
        return Combo("rocket", 14, 2)
    counts = Counter(RANK[card] for card in cards)
    for shape in SHAPES:
        run, extra = divmod(len(cards), shape.copies + shape.wings * shape.wing_width)
        if extra or run < shape.minimum_run or (shape.minimum_run == 1 and run != 1):
            continue
        for core in _cores(counts, shape, run):
            if any(counts[rank] != shape.copies for rank in core):
                continue
            wing_counts = [n for rank, n in counts.items() if rank not in core]
            if shape.wing_width == 2 and any(n != 2 for n in wing_counts):
                continue
            if shape.wing_width == 1 and any(n > 2 for n in wing_counts):
                continue
            return Combo(shape.kind, core[-1], len(cards))
    return None


def beats(candidate, target):
    if target is None:
        return True
    if candidate.kind == target.kind:
        return candidate.size == target.size and candidate.high > target.high
    return candidate.kind == "rocket" or (candidate.kind == "bomb" and target.kind != "rocket")


def _suggest(hand, target):
    """Construct one legal representative per core, without enumerating card subsets."""
    finish = classify(hand)
    if finish and beats(finish, target):
        return list(hand)
    if target and target.kind == "rocket":
        return []
    groups = defaultdict(list)
    for card in hand:
        groups[RANK[card]].append(card)
    counts = {rank: len(group) for rank, group in groups.items()}
    options = []
    for shape in SHAPES:
        if target and shape.kind not in (target.kind, "bomb"):
            continue
        width = shape.copies + shape.wings * shape.wing_width
        max_run = len(hand) // width if shape.minimum_run > 1 else 1
        for run in range(shape.minimum_run, max_run + 1):
            for core in _cores(counts, shape, run):
                candidate = Combo(shape.kind, core[-1], width * run)
                if not beats(candidate, target):
                    continue
                cards = [c for rank in core for c in groups[rank][:shape.copies]]
                remaining = shape.wings * run
                if remaining:
                    for rank, group in sorted(groups.items()):
                        if rank in core:
                            continue
                        take = min(len(group), 2, remaining) if shape.wing_width == 1 else 2
                        if take > len(group):
                            continue
                        cards.extend(group[:take])
                        remaining -= take // shape.wing_width
                        if not remaining:
                            break
                if not remaining and classify(cards) == candidate:
                    # Save bombs when a regular reply is possible; prefer a longer opening.
                    options.append(((shape.kind == "bomb", -len(cards), candidate.high), cards))
    if options:
        return min(options, key=lambda item: item[0])[1]
    if "BJ" in hand and "RJ" in hand:
        return ["BJ", "RJ"]
    return []


def _event(game, player, action, label, cards=(), kind=None):
    seq = game.get("last_event", {}).get("seq", 0) + 1
    game["last_event"] = dict(seq=seq, player=player, action=action, label=label, cards=list(cards), kind=kind)


def _deal(game, opener):
    deck = DECK.copy()
    RNG.shuffle(deck)
    players = game["order"]
    game.update(
        phase="bidding", opener=opener, turn=opener, landlord=None,
        hands={p: deck[i:51:3] for i, p in enumerate(players)}, bottom=deck[-3:],
        bids={p: None for p in players}, highest_bid=0, multiplier=1,
        last_play=None, passed=0, play_counts={p: 0 for p in players},
    )
    game["deal"] += 1
    _event(game, None, "deal", "无人叫分，重新发牌" if game["deal"] > 1 else "发牌完成")


def create(players):
    if len(players) != 3 or len(set(players)) != 3:
        raise ValueError("斗地主需要三位玩家。")
    game = dict(order=list(players), finished=False, result="", winners=[], spring=None, deal=0,
                scores=dict.fromkeys(players, 0))
    _deal(game, RNG.choice(players))
    return game


def _next(game, player):
    order = game["order"]
    return order[(order.index(player) + 1) % len(order)]


def _bid(game, player, value):
    if type(value) is not int or value not in [0, *range(game["highest_bid"] + 1, 4)]:
        raise ValueError("请选择更高的分数，或不叫。")
    game["bids"][player] = value
    if value:
        game["highest_bid"] = value
    _event(game, player, "bid", f"叫 {value} 分" if value else "不叫")
    if value < 3 and None in game["bids"].values():
        game["turn"] = _next(game, player)
        return
    if not game["highest_bid"]:
        _deal(game, _next(game, game["opener"]))
        return
    landlord = max(game["bids"], key=lambda p: game["bids"][p] or 0)
    game.update(landlord=landlord, phase="playing", turn=landlord)
    game["hands"][landlord].extend(game["bottom"])
    _event(game, landlord, "landlord", f"成为地主 · {game['highest_bid']} 分底")


def _finish(game, first_out):
    landlord = game["landlord"]
    farmers = [p for p in game["order"] if p != landlord]
    solo_win = first_out == landlord
    if solo_win and all(game["play_counts"][p] == 0 for p in farmers):
        game["spring"] = "spring"
    elif not solo_win and game["play_counts"][landlord] == 1:
        game["spring"] = "counter_spring"
    if game["spring"]:
        game["multiplier"] *= 2
    unit = game["highest_bid"] * game["multiplier"]
    winners = [landlord] if solo_win else farmers
    for p in game["order"]:
        game["scores"][p] = unit * (2 if p == landlord else 1) * (1 if p in winners else -1)
    title = "地主获胜" if solo_win else "农民获胜"
    spring = {None: "", "spring": " · 春天", "counter_spring": " · 反春"}[game["spring"]]
    breakdown = "，".join(f"{p} {game['scores'][p]:+d}" for p in game["order"])
    game.update(finished=True, phase="finished", turn=None, winners=winners,
                result=f"{title}{spring}，底分 {game['highest_bid']} × {game['multiplier']} 倍。{breakdown}")


def play(game, player, action, value=None):
    if game["finished"] or player not in game["hands"] or player != game["turn"]:
        raise ValueError("请等待自己的回合。")
    if game["phase"] == "bidding":
        if action != "bid":
            raise ValueError("当前需要叫分。")
        _bid(game, player, value)
        return
    last = game["last_play"]
    if action == "pass" and last:
        game["passed"] += 1
        game["turn"] = _next(game, player)
        if game["passed"] == 2:
            game.update(last_play=None, passed=0)
        _event(game, player, "pass", "不出")
        return
    if action != "play":
        raise ValueError("首家必须出牌。" if action == "pass" else "当前需要出牌。")
    combo = classify(value)
    hand = game["hands"][player]
    if not combo or any(card not in hand for card in value):
        raise ValueError("请从自己的手牌中选择合法牌型。")
    if last and not beats(combo, Combo(last["kind"], last["high"], len(last["cards"]))):
        raise ValueError("出牌需要压过上一手。")
    ordered = sorted(value, key=RANK.__getitem__, reverse=True)
    for card in value:
        hand.remove(card)
    game["play_counts"][player] += 1
    game["last_play"] = dict(player=player, cards=ordered, label=LABELS[combo.kind], kind=combo.kind, high=combo.high)
    game["passed"] = 0
    if combo.kind in {"bomb", "rocket"}:
        game["multiplier"] *= 2
    _event(game, player, "play", LABELS[combo.kind], ordered, combo.kind)
    if hand:
        game["turn"] = _next(game, player)
    else:
        _finish(game, player)


def view(game, player=None):
    mine = game["hands"].get(player, [])
    landlord = game["landlord"]
    players = [
        dict(id=p, count=len(game["hands"][p]), role=("landlord" if p == landlord else "farmer") if landlord else None,
             bid=game["bids"][p], score=game["scores"][p])
        for p in game["order"]
    ]
    active = player is not None and player == game["turn"]
    bidding = game["phase"] == "bidding"
    last = game["last_play"]
    target = Combo(last["kind"], last["high"], len(last["cards"])) if last else None
    state = {k: game[k] for k in ("phase", "turn", "landlord", "highest_bid", "multiplier", "last_play", "last_event",
                                  "result", "finished", "spring", "winners", "deal")}
    return state | dict(players=players, hand=sorted(mine, key=RANK.__getitem__, reverse=True),
                        bottom=game["bottom"] if landlord else [],
                        bid_options=[0, *range(game["highest_bid"] + 1, 4)] if active and bidding else [],
                        can_pass=bool(active and not bidding and last), hint=_suggest(mine, target) if active and not bidding else [])

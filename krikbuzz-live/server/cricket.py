from copy import deepcopy
from dataclasses import dataclass
from random import Random


TEAMS = (
    {
        "id": "mumbai", "code": "MUM", "name": "Mumbai", "color": "blue",
        "players": (
            "Rohan Mehta", "Ishan Kulkarni", "Surya Rao", "Tilak Desai",
            "Hardik Naik", "Neel Shah", "Arjun Patil", "Karan More",
            "Jas Singh", "Dev Bhat", "Mayank Kale",
        ),
    },
    {
        "id": "chennai", "code": "CHE", "name": "Chennai", "color": "gold",
        "players": (
            "Ruturaj Iyer", "Devon Thomas", "Ajay Srinivasan", "Shiv Dubey",
            "Ravi Jadeja", "Mohan Das", "Deepak Nair", "Sameer Khan",
            "Tushar Rao", "Matheesha Perera", "Maheesh Silva",
        ),
    },
)

DEMO = {
    "id": "demo",
    "name": "Mumbai vs Chennai",
    "series": "Krikbuzz T20",
    "venue": "Wankhede Stadium, Mumbai",
    "format": "T20",
    "oversLimit": 20,
    "teams": [{key: team[key] for key in ("id", "code", "name", "color")} for team in TEAMS],
}

BUCKETS = ("0-5", "6-10", "11+")


@dataclass(frozen=True)
class Delivery:
    batter_runs: int = 0
    extras: int = 0
    extra_type: str | None = None
    wicket: bool = False
    weight: int = 0

    @property
    def legal(self):
        return self.extra_type is None


OUTCOMES = {
    "dot": Delivery(weight=27),
    "single": Delivery(batter_runs=1, weight=28),
    "two": Delivery(batter_runs=2, weight=11),
    "three": Delivery(batter_runs=3, weight=3),
    "four": Delivery(batter_runs=4, weight=14),
    "six": Delivery(batter_runs=6, weight=6),
    "wicket": Delivery(wicket=True, weight=5),
    "wide": Delivery(extras=1, extra_type="wide", weight=5),
    "no_ball": Delivery(extras=1, extra_type="no_ball", weight=1),
}

# Seed a genuine scorecard and replay history for the first visitor.
DEMO_OPENING = (
    "dot", "four", "single", "single", "dot", "two",
    "four", "dot", "dot", "wide", "single", "two", "four",
    "single", "wicket", "dot", "four", "single", "single",
    "two", "six", "dot", "single", "dot", "four",
    "single", "dot", "four", "two", "dot", "single",
    "dot", "four", "single", "six", "wide", "single", "dot",
    "two", "four",
)


def innings_number(innings):
    return (innings - 1) % 2 + 1


def cycle_number(innings):
    return (innings - 1) // 2 + 1


def overs_text(legal_balls):
    return f"{legal_balls // 6}.{legal_balls % 6}"


def bucket_for(runs):
    if runs <= 5:
        return BUCKETS[0]
    if runs <= 10:
        return BUCKETS[1]
    return BUCKETS[2]


def prediction_points(predicted, actual):
    distance = abs(BUCKETS.index(predicted) - BUCKETS.index(actual))
    return (10, 3, 0)[distance]


def start_innings(innings=1, first_score=None):
    batting_team = TEAMS[innings_number(innings) - 1]
    bowling_team = TEAMS[2 - innings_number(innings)]
    return {
        "innings": innings,
        "team": batting_team["id"],
        "bowlingTeam": bowling_team["id"],
        "firstScore": first_score,
        "target": first_score["runs"] + 1 if first_score else None,
        "runs": 0,
        "wickets": 0,
        "legalBalls": 0,
        "extras": 0,
        "overRuns": 0,
        "overDeliveries": 0,
        "freeHit": False,
        "recent": [],
        "striker": 0,
        "nonStriker": 1,
        "nextBatter": 2,
        "batting": [
            {"name": name, "runs": 0, "balls": 0, "fours": 0, "sixes": 0, "dismissed": None}
            for name in batting_team["players"]
        ],
        "bowling": [
            {"name": name, "runs": 0, "balls": 0, "wickets": 0, "wides": 0, "noBalls": 0}
            for name in bowling_team["players"][-5:]
        ],
    }


def next_prediction(state, overs_limit):
    over = state["legalBalls"] // 6 + 1 + bool(state["overDeliveries"])
    innings = state["innings"]
    if over > overs_limit:
        innings += 1
        over = 1
    return {"innings": innings, "inningsNumber": innings_number(innings), "over": over}


def score_of(state):
    legal = state["legalBalls"]
    return {
        "team": state["team"],
        "runs": state["runs"],
        "wickets": state["wickets"],
        "overs": overs_text(legal),
        "legalBalls": legal,
        "runRate": round(state["runs"] * 6 / legal, 2) if legal else 0,
    }


def scorecard_of(state, complete, last_seq):
    return {
        "innings": state["innings"],
        "inningsNumber": innings_number(state["innings"]),
        "cycle": cycle_number(state["innings"]),
        "seq": last_seq,
        "score": score_of(state),
        "extras": state["extras"],
        "batting": [
            {**entry, "onStrike": not complete and index == state["striker"]}
            for index, entry in enumerate(state["batting"][:state["nextBatter"]])
        ],
        "yetToBat": [entry["name"] for entry in state["batting"][state["nextBatter"]:]],
        "bowling": [
            {**entry, "overs": overs_text(entry["balls"])}
            for entry in state["bowling"]
            if entry["balls"] or entry["wides"] or entry["noBalls"]
        ],
        "complete": complete,
    }


def choose_outcome(rng: Random, free_hit):
    available = [kind for kind in OUTCOMES if not (free_hit and kind == "wicket")]
    return rng.choices(available, [OUTCOMES[kind].weight for kind in available])[0]


def play_delivery(state, kind, seq, created_at, match=DEMO):
    state = deepcopy(state)
    delivery = OUTCOMES[kind]
    if state["freeHit"] and delivery.wicket:
        raise ValueError("The simulator cannot bowl a batter on a free hit.")

    overs_limit = match["oversLimit"]
    over = state["legalBalls"] // 6 + 1
    position = state["legalBalls"] % 6 + 1
    ball_label = f"{over - 1}.{position}"
    if delivery.extra_type:
        ball_label += " wd" if kind == "wide" else " nb"

    batter = state["batting"][state["striker"]]
    bowler = state["bowling"][(over - 1) % len(state["bowling"])]
    runs = delivery.batter_runs + delivery.extras
    state["runs"] += runs
    state["extras"] += delivery.extras
    state["overRuns"] += runs
    state["overDeliveries"] += 1
    bowler["runs"] += runs
    batter["runs"] += delivery.batter_runs
    batter["fours"] += kind == "four"
    batter["sixes"] += kind == "six"

    if delivery.legal:
        state["legalBalls"] += 1
        batter["balls"] += 1
        bowler["balls"] += 1
        state["freeHit"] = False
    elif kind == "wide":
        bowler["wides"] += 1
    else:
        bowler["noBalls"] += 1
        state["freeHit"] = True

    if delivery.wicket:
        state["wickets"] += 1
        bowler["wickets"] += 1
        batter["dismissed"] = f"b {bowler['name']}"
        if state["wickets"] < 10:
            state["striker"] = state["nextBatter"]
            state["nextBatter"] += 1
    elif delivery.batter_runs % 2:
        state["striker"], state["nonStriker"] = state["nonStriker"], state["striker"]

    over_ended = delivery.legal and position == 6
    target = state["target"]
    chased = target is not None and state["runs"] >= target
    innings_ended = chased or state["wickets"] == 10 or state["legalBalls"] == overs_limit * 6
    if over_ended and not innings_ended:
        state["striker"], state["nonStriker"] = state["nonStriker"], state["striker"]
    if state["overDeliveries"] == 1 and (not state["recent"] or state["recent"][-1]["over"] != over):
        state["recent"] = []
    state["recent"].append({"seq": seq, "over": over, "outcome": kind, "runs": runs})

    score = score_of(state)
    innings = state["innings"]
    result = None
    if innings_ended and target is not None:
        if chased:
            result = {"winner": state["team"], "margin": 10 - state["wickets"], "unit": "wickets"}
        elif state["runs"] == target - 1:
            result = {"winner": None, "margin": 0, "unit": None}
        else:
            result = {"winner": state["bowlingTeam"], "margin": target - 1 - state["runs"], "unit": "runs"}

    ball = {
        "type": "ball",
        "matchId": match["id"],
        "seq": seq,
        "innings": innings,
        "inningsNumber": innings_number(innings),
        "cycle": cycle_number(innings),
        "over": over,
        "ball": position,
        "label": ball_label,
        "batter": batter["name"],
        "bowler": bowler["name"],
        "runs": runs,
        "batterRuns": delivery.batter_runs,
        "extras": delivery.extras,
        "extraType": delivery.extra_type,
        "legal": delivery.legal,
        "wicket": delivery.wicket,
        "outcome": kind,
        "overEnded": over_ended or innings_ended,
        "overRuns": state["overRuns"],
        "inningsEnded": innings_ended,
        "score": score,
        "previousScore": state["firstScore"],
        "target": target,
        "runsNeeded": max(0, target - state["runs"]) if target is not None else None,
        "ballsRemaining": overs_limit * 6 - state["legalBalls"],
        "result": result,
        "recent": list(state["recent"]),
        "batters": [
            {**state["batting"][index], "onStrike": index == state["striker"]}
            for index in (state["striker"], state["nonStriker"])
        ] if not innings_ended else [],
        "bowlerStats": {**bowler, "overs": overs_text(bowler["balls"])},
        "createdAt": created_at,
    }
    card = scorecard_of(state, innings_ended, seq)

    if innings_ended:
        next_state = start_innings(innings + 1, score if target is None else None)
    else:
        next_state = state
        if over_ended:
            next_state["overRuns"] = 0
            next_state["overDeliveries"] = 0
    ball["predictionTarget"] = next_prediction(next_state, overs_limit)
    return ball, next_state, card

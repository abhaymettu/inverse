"""One deterministic MiniGrid DoorKey episode in a disposable SQLite database."""

import numpy as np
from minigrid.core.actions import Actions
from minigrid.core.grid import Grid
from minigrid.core.world_object import WorldObj
from minigrid.envs import DoorKeyEnv

import inverse

SIZE = 5


def save(db, game, reward, won, timeout):
    hand = bytes(game.carrying.encode()) if game.carrying else None
    db.execute(
        "INSERT OR REPLACE INTO episode VALUES(1,?,?,?,?,?,?,?,?,?)",
        (
            game.grid.encode().tobytes(),
            hand,
            *map(int, game.agent_pos),
            int(game.agent_dir),
            game.step_count,
            float(reward),
            int(won),
            int(timeout),
        ),
    )


def seed(db, layout=1):
    game = DoorKeyEnv(size=SIZE)
    game.reset(seed=layout)
    db.execute("""CREATE TABLE episode(
        id INTEGER PRIMARY KEY CHECK(id=1), board BLOB, hand BLOB,
        x INTEGER, y INTEGER, facing INTEGER, turns INTEGER,
        reward REAL, won INTEGER, timeout INTEGER)""")
    save(db, game, 0, False, False)
    db.commit()


def read(db):
    _, board, hand, x, y, facing, turns, reward, won, timeout = db.execute(
        "SELECT * FROM episode"
    ).fetchone()
    grid, _ = Grid.decode(np.frombuffer(board, np.uint8).reshape(SIZE, SIZE, 3))
    return grid, hand, (x, y), facing, turns, reward, bool(won), bool(timeout)


def observe(db):
    grid, hand, pos, facing, turns, reward, won, timeout = read(db)
    key = "held" if hand else None
    for i, obj in enumerate(grid.grid):
        if obj and obj.type == "door":
            door = obj
        if obj and obj.type == "key":
            key = [i % SIZE, i // SIZE]
    return {
        "position": list(pos),
        "facing": facing,
        "key": key,
        "carrying": bool(hand),
        "locked": bool(door.is_locked),
        "open": bool(door.is_open),
        "turns": turns,
        "reward": reward,
        "won": won,
        "timeout": timeout,
    }


def actions(db):
    if not db.execute("SELECT won OR timeout FROM episode").fetchone()[0]:
        for button in Actions:
            yield {"button": button.name}


def apply(db, action):
    grid, hand, pos, facing, turns, _, won, timeout = read(db)
    if won or timeout or action not in actions(db):
        raise inverse.Rejected("Episode over or unknown button")
    game = DoorKeyEnv(size=SIZE)
    game.grid, game.agent_pos, game.agent_dir = grid, pos, facing
    game.step_count = turns
    game.carrying = WorldObj.decode(*hand) if hand else None
    _, reward, won, timeout, _ = game.step(Actions[action["button"]])
    save(db, game, reward, won, timeout)

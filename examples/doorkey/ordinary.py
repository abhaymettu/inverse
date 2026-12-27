"""Direct solver restricted to these two DoorKey tasks. No Inverse or SQLite."""

from collections import deque
from copy import copy

from minigrid.core.actions import Actions
from minigrid.envs import DoorKeyEnv


def native(seed):
    env = DoorKeyEnv(size=5)
    env.reset(seed=seed)
    return env


def identity(g):
    # Only the first visit matters. Earlier wins strictly improve the reward
    # and neither request requires waiting. MiniGrid's hash omits the hand.
    return (
        tuple(g.agent_pos),
        g.agent_dir,
        g.grid.encode().tobytes(),
        g.carrying.encode() if g.carrying else None,
    )


def key_place(g):
    if g.carrying:
        return "held"
    for x in range(g.width):
        for y in range(g.height):
            tile = g.grid.get(x, y)
            if tile and tile.type == "key":
                return [x, y]
    raise AssertionError("No key")


def success(name, game, won, reward):
    if name == "finish":
        return won and reward >= 0.96
    assert name == "stash"
    return game.carrying is None and any(
        obj and obj.type == "door" and obj.is_open for obj in game.grid.grid
    )


def replay(name, seed, path):
    g = native(seed)
    origin = tuple(g.agent_pos)
    for button in path:
        _, reward, won, timeout, _ = g.step(Actions[button])
        assert name != "stash" or tuple(g.agent_pos) == origin
        assert not timeout
        assert not won or g.step_count == len(path)
    assert success(name, g, won, reward)
    return key_place(g), reward


def solve(name, seed, depth):
    game = native(seed)
    origin = tuple(game.agent_pos)
    queue = deque([(game, ())])
    seen = {identity(game)}
    hits = {}
    calls = 0
    buttons = sorted(Actions, key=lambda b: b.name)
    while queue:
        game, path = queue.popleft()
        for button in buttons:
            g = copy(game)
            # Only these three button types may mutate objects in DoorKey.
            if button in (Actions.toggle, Actions.pickup, Actions.drop):
                g.grid = game.grid.copy()
                g.carrying = copy(game.carrying)
            _, reward, won, timeout, _ = g.step(button)
            calls += 1
            if name == "stash" and tuple(g.agent_pos) != origin:
                continue
            state = identity(g)
            if state in seen:
                continue
            seen.add(state)
            candidate = (*path, button.name)
            if success(name, g, won, reward):
                place = key_place(g)
                hits.setdefault(str(place), candidate)
            if not (won or timeout) and len(candidate) < depth:
                queue.append((g, candidate))
    choices = []
    for place, path in hits.items():
        key, reward = replay(name, seed, path)
        assert str(key) == place
        choices.append({"key": key, "reward": reward, "path": path, "cost": len(path)})
    return {
        "search_steps": calls,
        "replay_steps": sum(c["cost"] for c in choices),
        "states": len(seen),
        "choices": choices,
    }

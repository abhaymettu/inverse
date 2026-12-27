# Win the game, or leave the door open

Use Inverse to change the outcome of a [MiniGrid DoorKey game](https://minigrid.farama.org/environments/minigrid/DoorKeyEnv/). Each request starts from the same generated 5×5 board. The player faces a key one square south. The locked door is one square east.

Run from this directory with Python 3.12 and SQLite 3.37 or newer. The example uses memory only and needs no display or network after installation.

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install ../.. -r requirements.txt
python demo.py
python -m unittest
```

**Finish** asks for a win worth at least 0.96 in at most ten turns. The cheapest plan earns 0.9748 in seven turns.

```text
pickup left toggle forward forward right forward
```

Three ten-turn alternatives earn 0.964 and leave the key on the floor at (1, 1), (1, 3) or (3, 1). Coordinates start at the upper left, with x increasing rightward and y downward.

**Stash** asks for the door to be open and the player's hands empty within five turns. The player must stay on the starting square throughout. Both options take five turns.

```text
pickup left toggle left drop
pickup left toggle right drop
```

The script prints the choices and commits the first one to a disposable copy per request. Ranking charges one point per elapsed turn and groups answers by the key's final location. Edit only the requests in demo.py to change the goals. Both examples exhaust their stated depths with a cap of 10,000 evaluated moves. At 1,000 the first request returns only the seven-turn win on this fixture.

## What the adapter supplies

doorkey.py stores the board, held object, player pose, elapsed turns, last reward and episode status in SQLite. It exposes the complete board state needed for planning, beyond the player's partial view. Every button is available until the episode ends. MiniGrid decides what happens through its own step method. Turning left and toggling without picking up the key burns two turns and leaves the door locked. The adapter never treats an ineffective button as an illegal move.

This is a deterministic snapshot for DoorKey only. Other games may require object identities, hidden state or random generator state. This example provides no integration with a running game or undo after commit.

The board comes from seed 1 in the [MiniGrid 3.3.0 package](https://pypi.org/project/minigrid/3.3.0/). The game, [source and license](https://github.com/Farama-Foundation/Minigrid) belong to their respective authors. Install dependencies separately. No third-party code, graphics, recorded games or model weights are bundled here.

## Compare the same board

Run `python compare.py`. The [direct breadth-first search](ordinary.py) keeps the earliest visit to each combination of board, position, direction and held object. Waiting cannot help either request. It also replays the solutions on new episodes. The comparison checks Inverse’s plans in MiniGrid and compares minimum turn counts for each final key location.

With 10,000 evaluations available, Inverse matched all four finish choices and both stash choices. At 1,000 it found one of the four finish choices. The direct search ran faster here. Inverse keeps elapsed time and reward in its SQLite state, pays for snapshot checks and verifies each plan through the adapter. Use the direct solver if these two fixed requests are all you need.

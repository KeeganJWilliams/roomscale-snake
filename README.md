# roomscale-snake

Snake projected onto the wall of the Georgia Tech Aware Home. The player
steers by stepping onto a taped 3x3 d-pad; an **Aqara FP2** mmWave presence
sensor reports which zone they are standing in.

## Running

Install with `opencv-python`, **not** `opencv-contrib-python`; never install
both, and don't install regular `pygame` alongside `pygame-ce`:

```
python3 -m pip install -r requirements.txt
```

```
python main.py --input keyboard                              # no sensor needed
python main.py --input fp2                                   # paired FP2
python main.py --input fp2 --fake config/fp2_fake_script.json  # replay, no hardware
python main.py --input both                                  # keyboard + FP2
python main.py --demo-objects                                # sample portals, keys, gates
```

Keyboard: arrow keys / WASD steer, SPACE starts or restarts, P pauses,
F11 fullscreen, ESC quits. `--input both` keeps the keyboard live next to
the sensor, which is what facilitators want during testing.

Tutorial: press **T** on the start screen, or start with `--tutorial`. It
teaches the d-pad one step at a time (forward = UP, back to center after a
turn, stepping off pauses), then a portal and a key/gate practice level.
Each step waits for the player; crashes just restart the practice. N skips
a step (logged as facilitator help), ESC leaves. With the FP2 the d-pad
panel lights up live; with the keyboard alone the pad-only steps are left
out. Each run is logged to `telemetry/logs/tutorial_<timestamp>.csv`
(time per step, wrong turns, retries, skips) for the user study.
The d-pad panel beside the board outlines the square each step wants.

The d-pad panel lights the square the player is on: from the FP2 when it's
in use, otherwise from the arrow keys (the pressed direction, or center when
no key is down). It needs a widescreen window or display; at 4:3 sizes like
1024x768 there's no room beside the board, so it's hidden.

Layout: `engine/` (grid, tick loop, snake, collisions, game states),
`input/` (keyboard + FP2), `render/` (pygame drawing, homography later),
`objects/` (ArUco), `ambient/` (sound effects + ambient display), `telemetry/`
(latency logs for objective O3).

Every input source produces the same `Command`s - `Turn`, `PlayerLost`,
`PlayerFound` (see `input/base.py`) - so the Engine never learns which
device steered it.

## ArUco marker tools

Work on Windows, macOS and Linux:

```
python3 -m objects.list_cameras
python3 -m objects.generate_markers
python3 -m objects.detect_live --camera 1
```

Printable markers: `print/markers_3.1in.pdf` is ready to print (portals 10-15,
keys 20-23, gates 30-33 three each, walls 40-49). Print at **Actual size / 100%**,
not "Fit to page", on matte paper. Cut on the dashed lines and never into the
white border. Each piece is 3.1" to fit the 3.2" cells of the default 20x15 grid.
To make a different set or size:

```
python3 -m objects.generate_markers --pdf print/markers_3.1in.pdf
python3 -m objects.generate_markers --pdf out.pdf --size 3.1 --ids 30 31 --copies 4
```

### Scanning a level

```
python main.py --fullscreen --camera 1     # camera index or rtsp:// URL
```

Stick markers on the wall inside the projected grid, one marker per cell.
With `--camera` set, the screen between rounds shows the cell lines and
shades the cells where markers aren't allowed in red.
Between rounds press **C**: the game shows a white screen with four
calibration markers (IDs 0-3) in the grid's corners, the camera grabs ~10
frames, and the markers it finds become the level. Rules:

- A marker belongs to the cell under its center.
- Portals: exactly one of each ID in a pair (10/11, 12/13, 14/15).
- Keys: one per ID. Key 20+n opens every gate 30+n.
- Gates and walls: as many as you like; three gate-31 markers make a 3-cell gate.
- Keep markers out of the 2x2 cell blocks in each corner (the calibration
  markers are projected there) and off the snake's starting cells.

Problems (a portal missing its partner, two markers on one cell, ...) don't
stop the scan: that marker is skipped and the reason is shown at the bottom
of the screen. Fix the wall and press C again. The level stays frozen
during a round and resets keys/gates each round.

At home, a monitor works as the projector: point the camera at the screen
and hold markers flat against it.



## FP2 setup

The FP2 has no local API of its own, so the game laptop talks to it over
HomeKit (HAP over IP on the LAN) with `aiohomekit`. No Home Assistant in
this path.

**A HomeKit accessory can only be paired to one controller at a time.**
The game laptop owns the pairing, so the FP2 must not also be added to
Apple Home or Home Assistant. Remove it there first.

### 1. Draw the zones (once, phone)

In the Aqara Home app, draw five zones on the floor plan matching the tape:

```
 [dead] [ up  ] [dead]
 [left] [center] [right]
 [dead] [down ] [dead]
```

Corners stay unassigned. Each zone becomes its own HomeKit Occupancy
Sensor; there is also one sensor covering the whole detection area.

### 2. Pair (once, on the game laptop, with the sensor in hand)

Needs the physical sensor and its 8-digit setup code:

```
pip install aiohomekit
python3 pair_fp2.py A65F <SETUP_CODE>    # A65F = end of the sensor's name, e.g. Presence-Sensor-FP2-A65F
```

Use `pair_fp2.py`, not `aiohomekitctl pair`: in aiohomekit 4.0.1 the CLI
pairs the sensor but saves an empty pairing file, which leaves the FP2
locked to keys nobody has. The FP2 must first be removed from Apple Home /
Home Assistant (a HomeKit device has one controller), and its Device ID
changes every time its pairing is reset, which is why the script finds it
by name. Re-adding the FP2 in the Aqara app resets the pairing; just rerun
`pair_fp2.py`.

That writes `~/.local/share/aiohomekit/pairing.json`. **Never commit that
file or a setup code** - `pairing.json`, `charmap.json` and `.env` are in
`.gitignore`.

### 3. Map zones to directions

HomeKit zone names don't reliably match the Aqara app's names or
numbering, so zones are identified by `aid.iid`:

```
python -m input.fp2 list       # every occupancy sensor, as aid.iid + name
python -m input.fp2 identify   # walk each zone and watch which id turns on
```

`identify` prints `HH:MM:SS  1.13  ON/off`. Walk into each taped zone in
turn and write the ids into `config/fp2_zones.json`:

```json
{
  "alias": "fp2",
  "zones": {"center": "1.10", "up": "1.13", "down": "1.16", "left": "1.19", "right": "1.22"},
  "debounce_ms": 150,
  "lost_grace_ms": 1000
}
```

All five names are required and the ids must be distinct; the loader says
exactly what to fix otherwise. Check the mapping with:

```
python -m input.fp2 run        # prints TURN / PlayerLost / PlayerFound
```

### Tuning

- `debounce_ms` (150): how long one zone must hold before it counts as a
  turn. Raising it rejects more accidental brushes but adds latency.
- `lost_grace_ms` (1000): how long the pad may read empty before the game
  pauses. The FP2 can briefly report every zone off mid-step, so this
  cannot be much lower.
- Zone sensitivity and size are tuned in the Aqara app, not in code.

### When the sensor isn't there

The FP2 client runs on a daemon background thread. If it can't connect, or
the connection drops, the game logs it, pauses (`PlayerLost`) and keeps
retrying with backoff up to 30s. It never crashes the game, and a sensor
that comes back needs no restart. A bad *config*, by contrast, fails
immediately with a message - that's a setup mistake worth catching early.

`aiohomekit` is imported only by `input/fp2/client.py`, so the rest of the
game runs on a machine that never installed it.

## Running a study session

The study compares two conditions, with the same speed, grid, steering,
d-pad panel and tutorial in both:

- **full**: the scanned physical objects (portals, keys, gates, walls) are
  on the board, and ambient feedback is on.
- **baseline**: movement only. The board is empty and there's no ambient
  feedback.

```
python main.py --fullscreen --input both --camera 1 --participant P03
python main.py --fullscreen --input both --camera 1 --participant P03 --condition baseline
```

Facilitator keys:

- **F2** (between rounds) switches condition. The scanned layout is kept,
  so you can go full -> baseline -> full without rescanning. The window
  title and a notice show the current condition.
- **H** (during a round) logs that you helped the player.
- **C** scans the wall (full condition only). **T** starts the tutorial.

Every round is logged to `telemetry/logs/rounds_<participant>_<time>.csv`,
one row per round, written as soon as it ends: condition, duration (active
and paused), how it ended (`collision:wall`, `collision:self`, `won`,
`quit`...), score, length, turns, pauses and how many came from leaving
the pad, portals/keys/gates used, assists, the objects on the board, input
and speed. Tutorial runs go to `tutorial_<participant>_<time>.csv`.
`--no-telemetry` turns all logging off.

Ambient code only reacts when `Conditions.ambient_enabled` is true
(see `study/conditions.py`).

## Ambient feedback

Two output classes react to game events (objective O2), in the full
condition only:

- **Sound**: synthesized effects (start, food, crash, win, portal, key,
  gate) through a local speaker with `pygame.mixer`. No audio files.
- **Ambient display**: a second window that glows with each event's color
  (portal colors match the projection) and shows the score. It stands in
  for the Hue edge-glow, which couldn't be reached on the Aware Home network.

With one HDMI port: set Windows to **Extend** (Win+P), put the game on the
projector and the ambient display on the laptop screen, turned toward the
player:

```
python main.py --fullscreen --display 1 --ambient-display 0 --demo-objects
```

Without `--ambient-display` it opens as a normal window (drag it where you
want, **F9** toggles fullscreen). Closing it doesn't stop the game.
`--ambient sound|display|off` picks the outputs. Ambient only listens to
engine events, never changes game state, and a failing device is logged
and skipped.

Every cue on every output is logged to `telemetry/logs/ambient_<time>.csv`
(event time, output time, ok/failed). For O3 (>= 100 triggers, >= 95%
successful, p95 <= 750 ms), let the autopilot generate the triggers and
summarize:

```
python main.py --soak 5 --demo-objects --speed 8
python -m telemetry.ambient_report telemetry/logs/ambient_*.csv
```

Latency is measured to `play()` / the frame flip; the speaker's and the
screen's own lag are on top (phone video if you want that number).

## Telemetry (objective O3)

With `--input fp2`, every zone event is logged to
`telemetry/logs/fp2_zones_<timestamp>.csv`:

```
t_recv_ns, zone_key, zone_name, occupied, command_emitted, t_command_ns
```

A row's command columns are filled in when that event caused a command, so
`t_command_ns - t_recv_ns` is the sensor-to-command latency. Pass
`--no-telemetry` to skip the file.

Note that this latency **includes `debounce_ms` by construction** - a turn
cannot be emitted sooner than 150 ms after the zone first reads occupied.
The proposal's target (median <= 150 ms, 95th <= 250 ms sensor to
projection) therefore needs either a smaller `debounce_ms` or the budget
measured from "zone held" rather than "zone first seen". `Turn` carries
`t_recv_ns` so Render can add the frame timestamp and close out the
measurement.

### Turn latency, sensor to screen

Every turn in a real round (not the tutorial) is followed from the sensor
to the screen and logged to `telemetry/logs/latency_<participant>_<time>.csv`.
Summarize one or more logs against the O3 target:

```
python -m telemetry.latency_report "telemetry/logs/latency_*.csv"
python -m telemetry.latency_report "telemetry/logs/latency_P03_*.csv" --source fp2
```

It reports median and 95th percentile for each stage:

- **sensor -> command**: includes `debounce_ms`.
- **sensor -> frame with the input**: the system latency the O3 target
  (median <= 150 ms, p95 <= 250 ms) is checked against.
- **waiting for the snake's next step**: the snake only moves once per
  tick (about 1.2 s at the default speed), so a turn shows on its next
  step. This is set by `--speed`, not by the hardware, so it's reported
  separately.
- **sensor -> snake visibly turns**: the total a player experiences.

The software clock stops at the frame flip. The projector's own display
lag, and the FP2's time before its event reaches the laptop, are on top;
measure those once with 240 fps phone video.

### Direction accuracy test

O3 asks for at least 90% correct direction classification over at least 120
scripted zone transitions:

```
python main.py --fullscreen --input fp2 --accuracy --participant T1
python main.py --input fp2 --accuracy --trials 40 --seed 7     # shorter, repeatable
```

(Or press **F3** on the start screen.) The screen prompts a direction, the
d-pad panel outlines that square, and the tester steps into it from the
center. Each trial is scored correct, wrong (another direction was
recognized) or missed (nothing within 3 s). Turns recognized while walking
back to center count as false turns. The prompt order is balanced (equal
numbers of each direction) and fixed by `--seed`.

Keys: **X** discards the last trial when the *tester* stepped the wrong way
(it's redone at the end, so human mistakes don't count against the
sensor); **ESC** stops early (what's done is still saved); **SPACE** closes
the results. Stepping off the pad cancels the current trial and reruns it.

Each run is saved to `telemetry/logs/accuracy_<participant>_<time>.csv`.
Combine runs (the 120 can be split across sessions) with:

```
python -m telemetry.accuracy_report "telemetry/logs/accuracy_*.csv"
```

Running it at two `debounce_ms` values (for example 150 and 60) and
comparing with the latency report shows the accuracy/latency trade-off.

### Soak test

O3 asks for no unhandled failure during a 15-minute run:

```
python main.py --fullscreen --input both --demo-objects --soak       # 15 minutes
python main.py --soak 2 --speed 4                                    # quick check
```

An autopilot plays unattended through the normal input path (it avoids
walls and itself, goes for food, and wanders through portals, keys and
gates). Rounds restart on their own, and the game is paused and resumed
now and then. With the FP2 connected, it keeps running the whole time, and
an empty pad is counted as a dropout instead of pausing the game. A status
line shows progress; ESC stops early, which counts as a fail.

The run FAILs on any unhandled exception (traceback in the report) or any
error logged along the way. It also reports frame stalls over 250 ms, the
worst frame time, and memory each minute. Results go to
`telemetry/logs/soak_<time>_summary.txt` and a per-minute
`soak_<time>.csv`. For the real test, run it on the Aware Home setup with
the projector and FP2 attached.

### Registration error

O3 asks for a median projection-registration error of at most 5 cm across
at least 12 control points:

```
python main.py --fullscreen --camera 1 --registration --cell-cm 8.26
```

(Or press **F4** on the start screen with `--camera` set.) The game projects
the four calibration corners plus 12 test markers at known grid positions.
The camera calibrates from the corners exactly as a level scan does, then
locates each test marker; the error is how far that is from where the game
drew it. That's how far off the game would be about a paper marker stuck
in the same spot. Expect errors to grow toward the edges (lens distortion,
a wall that isn't perfectly flat).

`--cell-cm` is one projected grid cell in cm: measure the projected grid's
width on the wall and divide by `--cols` (65 in / 20 = 8.26 cm when we
measured). Without it, errors are shown in cells and the test can't pass.
Take paper markers off the wall first. The results screen shows each point
and its error; **R** measures again, **SPACE/ESC** closes it. Each run is
saved to `telemetry/logs/registration_<time>.csv`.

All timestamps on the input path come from `time.monotonic_ns()`
(`input.base.now_ns`). Engine events use `time.perf_counter_ns()`, a
different epoch - only subtract stamps from the same clock.

## Tests

```
python3 -m unittest        # or: python -m pytest
```

No FP2 is needed: the steering state machine is pure with an injectable
clock, the adapter is tested against a scripted fake client, and
`--fake` replays an event file end to end.

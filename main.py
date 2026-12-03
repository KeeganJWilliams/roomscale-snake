"""Room-Scale Snake.

Controls: arrow keys / WASD steer, SPACE starts or restarts,
P pauses, F11 toggles fullscreen, T starts the tutorial (N skips a step,
ESC leaves it), ESC quits. With --camera, C scans the
wall's ArUco markers between rounds and loads them as the level.

User study (facilitator keys): F2 switches between the full game and the
movement-only baseline between rounds; H marks that you helped the player
this round. Every round is logged to telemetry/logs/rounds_*.csv:

    python main.py --fullscreen --input fp2 --camera 1 --participant P03
    python main.py ... --condition baseline

Steering can come from the keyboard, from the Aqara FP2 floor d-pad, or
both at once:

    python main.py --input keyboard
    python main.py --input fp2
    python main.py --input fp2 --fake config/fp2_fake_script.json
    python main.py --input both

With --input fp2 the sensor runs on a background thread; if it is
unreachable the game pauses and keeps retrying rather than crashing.

--demo-objects adds sample portals, keys, and gates for play-testing.
"""

import argparse
import logging
import sys

import pygame

from engine import Game, GameState, Layout, Ticker
from input import PlayerFound, PlayerLost, Turn
from input.keyboard import KeyboardInput
from render.screen import ScreenRenderer
from study import CONDITIONS, Conditions
from telemetry.round_log import RoundLog
from telemetry.tutorial_log import write_tutorial_log

FPS = 60
# Wider than the 20x15 play area needs, so the d-pad has dead space to sit
# in. The play area itself is unchanged: at 1280x760 the cell size is still
# 48px (height-limited), exactly as it was in a 960x760 window.
WINDOW_SIZE = (1280, 760)

log = logging.getLogger("main")

# Hand-placed objects for play-testing before marker detection is wired in.
# Fits the default 20x15 grid; the snake starts at (10, 7) heading right.
DEMO_LAYOUT = Layout(
    portals=[((3, 3), (16, 11)), ((16, 3), (3, 11))],
    keys={(10, 2): 1, (6, 13): 2},
    gates={(18, 6): 1, (18, 7): 1, (18, 8): 1,
           (12, 12): 2, (12, 13): 2, (12, 14): 2},
)


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cols", type=int, default=20, help="grid width in cells")
    parser.add_argument("--rows", type=int, default=15, help="grid height in cells")
    parser.add_argument("--speed", type=float, default=0.85,
                        help="snake speed in cells per second (default 0.85, about "
                             "1.2 s per cell: slow enough that FP2 latency and "
                             "the debounce still leave time to react). The "
                             "tutorial uses the same speed")
    parser.add_argument("--fullscreen", action="store_true")
    parser.add_argument("--input", choices=("keyboard", "fp2", "both"),
                        default="keyboard",
                        help="steering source (default keyboard, so the game "
                             "runs with no sensor present)")
    parser.add_argument("--fp2-config", default=None,
                        help="FP2 zone config (default config/fp2_zones.json)")
    parser.add_argument("--fake", metavar="SCRIPT",
                        help="replay a scripted FP2 event file instead of the sensor")
    parser.add_argument("--no-telemetry", action="store_true",
                        help="write no logs to telemetry/logs/ (FP2 zone events, "
                             "rounds, tutorial runs)")
    parser.add_argument("--condition", choices=CONDITIONS, default="full",
                        help="study condition: full (physical objects) or baseline "
                             "(movement only, empty board). F2 switches between rounds")
    parser.add_argument("--participant", default="",
                        help="participant ID for the logs, e.g. P03")
    parser.add_argument("--demo-objects", action="store_true",
                        help="add sample portals, keys, and gates (needs at least 20x15)")
    parser.add_argument("--camera", metavar="SOURCE",
                        help="camera index or RTSP URL for scanning markers; "
                             "press C between rounds to scan")
    parser.add_argument("--tutorial", action="store_true",
                        help="start in the tutorial (it's also on T between rounds)")
    return parser.parse_args()


def start_tutorial(game, pad, speed):
    from tutorial import Tutorial

    log.info("tutorial started (%s)", "FP2 pad" if pad is not None else "keyboard")
    return Tutorial(game.width, game.height, has_pad=pad is not None,
                    pad_zones=(lambda: pad.zone_state().occupied) if pad is not None
                    else None, speed=speed)


def scan_objects(game, renderer, screen, scanner, conditions):
    """Show the calibration screen, scan the wall, and load what was found.
    Only called between rounds, so the map stays frozen during play."""
    from objects.layout_builder import summarize
    from objects.scanner import ScanError

    renderer.draw_calibration(screen)
    pygame.display.flip()
    try:
        result = scanner.scan(game.width, game.height, reserved=game.start_cells(),
                              tick=pygame.event.pump)
    except ScanError as exc:
        log.warning("scan failed: %s", exc)
        renderer.show_notice([f"Scan failed: {exc}"])
        return
    conditions.full_layout = result.layout
    game.load_layout(conditions.layout())
    log.info("scan loaded %s (calibration error %.2f cells)",
             summarize(result.layout), result.calibration.rms_error_cells)
    for warning in result.warnings:
        log.warning("scan: %s", warning)
    renderer.show_notice([f"Scanned: {summarize(result.layout)}"] + result.warnings)


def set_caption(conditions, participant):
    """Window title shows the session setup, for the facilitator."""
    who = f"  {participant}" if participant else ""
    pygame.display.set_caption(f"Room-Scale Snake [{conditions.current}]{who}")


def build_fp2_source(args):
    """Create the FP2 input source. Raises ConfigError on a bad config."""
    from input.fp2 import Fp2Input
    from input.fp2.config import DEFAULT_PATH, load
    from input.fp2.__main__ import make_client_factory

    config = load(args.fp2_config or DEFAULT_PATH)
    telemetry = None
    if not args.no_telemetry:
        from telemetry import ZoneEventLog

        telemetry = ZoneEventLog(config.zones)
    return Fp2Input(config, client_factory=make_client_factory(args.fake),
                    telemetry=telemetry).start()


def build_sources(args):
    """Return (sources, keyboard). keyboard is None unless it is enabled."""
    sources, keyboard = [], None
    if args.input in ("keyboard", "both"):
        keyboard = KeyboardInput()
        sources.append(keyboard)
    if args.input in ("fp2", "both"):
        sources.append(build_fp2_source(args))
    return sources, keyboard


def apply_command(game, command):
    """Feed one input Command to the Engine."""
    if isinstance(command, Turn):
        # Reversing into itself is the Engine's rule to enforce, not the
        # adapter's, so just hand the direction over.
        game.set_direction(command.direction)
    elif isinstance(command, PlayerLost):
        log.info("player left the pad: pausing")
        game.pause(reason="player_lost")
    elif isinstance(command, PlayerFound):
        log.info("player back on the pad: resuming")
        game.resume()


def main():
    args = parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    try:
        sources, keyboard = build_sources(args)
    except Exception as exc:
        # A bad zone config is a setup mistake worth failing fast on; a
        # sensor that merely cannot be reached is handled at runtime.
        print(f"input setup failed: {exc}", file=sys.stderr)
        return 2

    pygame.init()
    flags = pygame.FULLSCREEN if args.fullscreen else pygame.RESIZABLE
    screen = pygame.display.set_mode(WINDOW_SIZE, flags)
    clock = pygame.time.Clock()

    conditions = Conditions(args.condition,
                            full_layout=DEMO_LAYOUT if args.demo_objects else None)
    game = Game(width=args.cols, height=args.rows, layout=conditions.layout())
    set_caption(conditions, args.participant)
    rounds = None
    if not args.no_telemetry:
        rounds = RoundLog(game, condition=lambda: conditions.current,
                          participant=args.participant, input_name=args.input,
                          speed=args.speed)
    ticker = Ticker(cells_per_second=args.speed)
    # `pad` is the floor pad itself (the FP2), which the tutorial needs for its
    # center and step-off lessons. The panel shows the FP2 when there is one,
    # otherwise the arrow keys, so it reacts to input either way.
    pad = next((s for s in sources if s is not keyboard), None)
    shown = pad or keyboard
    renderer = ScreenRenderer(game, pad_state=shown.zone_state if shown is not None else None)
    scanner = None
    if args.camera is not None:
        from objects.scanner import Scanner

        scanner = Scanner(args.camera)
    renderer.placement_grid = scanner is not None and conditions.scanning_allowed
    renderer.show_notice([conditions.describe()], seconds=5)
    log.info("%s, participant %r", conditions.describe(), args.participant)

    tutorial = start_tutorial(game, pad, args.speed) if args.tutorial else None

    running = True
    try:
        while running:
            dt = clock.tick(FPS) / 1000.0

            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    running = False
                elif event.type == pygame.KEYDOWN and tutorial is not None:
                    # Tutorial keys: ESC leaves it, N skips a step (facilitator).
                    if event.key == pygame.K_ESCAPE:
                        tutorial.abort()
                    elif event.key == pygame.K_n:
                        tutorial.skip()
                    elif event.key == pygame.K_F11:
                        pygame.display.toggle_fullscreen()
                elif event.type == pygame.KEYDOWN:
                    if event.key == pygame.K_ESCAPE:
                        running = False
                    elif event.key == pygame.K_t and game.state in (
                            GameState.READY, GameState.GAME_OVER):
                        tutorial = start_tutorial(game, pad, args.speed)
                    elif event.key == pygame.K_SPACE and game.state in (
                            GameState.READY, GameState.GAME_OVER):
                        game.start()
                    elif event.key == pygame.K_p:
                        if game.state is GameState.PLAYING:
                            game.pause(reason="player")
                        else:
                            game.resume()
                    elif event.key == pygame.K_F11:
                        pygame.display.toggle_fullscreen()
                    elif event.key == pygame.K_F2 and game.state in (
                            GameState.READY, GameState.GAME_OVER):
                        conditions.toggle()
                        game.load_layout(conditions.layout())
                        renderer.placement_grid = (scanner is not None
                                                   and conditions.scanning_allowed)
                        set_caption(conditions, args.participant)
                        log.info("switched to %s", conditions.describe())
                        renderer.show_notice([conditions.describe()], seconds=5)
                    elif event.key == pygame.K_h:
                        if rounds is not None and rounds.assist():
                            log.info("facilitator assist logged")
                            renderer.show_notice(["Assist logged"], seconds=2)
                    elif event.key == pygame.K_c and game.state in (
                            GameState.READY, GameState.GAME_OVER):
                        if not conditions.scanning_allowed:
                            renderer.show_notice(
                                ["Baseline condition has no objects: F2 for full"])
                        elif scanner is None:
                            renderer.show_notice(
                                ["No camera: start with --camera N to scan markers"])
                        else:
                            scan_objects(game, renderer, screen, scanner, conditions)
                            clock.tick()   # don't count the scan as frame time
                if keyboard is not None:
                    keyboard.handle_event(event)

            commands = [c for source in sources for c in source.poll()]

            if tutorial is not None:
                for command in commands:
                    tutorial.handle(command)
                tutorial.update(dt)
                if tutorial.finished:
                    if not args.no_telemetry:
                        write_tutorial_log(tutorial, participant=args.participant)
                    tutorial = None
                    ticker.reset()
                else:
                    renderer.draw_tutorial(screen, tutorial)
                    pygame.display.flip()
                    continue

            for command in commands:
                apply_command(game, command)

            if game.state is GameState.PLAYING:
                for _ in range(ticker.update(dt)):
                    game.step()
            else:
                # Don't bank time while paused or between rounds, or the snake
                # would lurch forward when play resumes.
                ticker.reset()

            renderer.draw(screen)
            pygame.display.flip()
    finally:
        if rounds is not None:
            rounds.close()
        for source in sources:
            source.close()
        if scanner is not None:
            scanner.close()
        pygame.quit()
    return 0


if __name__ == "__main__":
    sys.exit(main())

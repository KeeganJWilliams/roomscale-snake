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

Ambient feedback (full condition only): sound effects plus an ambient
display window that flashes each event's color and shows the score. With
Windows set to Extend, put the game on the projector and the ambient
display on the laptop screen (F9 toggles its fullscreen):

    python main.py --fullscreen --display 1 --ambient-display 0
    python main.py --ambient sound      # or display, or off
"""

import argparse
import os
import logging
import sys

import pygame

from engine import Game, GameState, Layout, Ticker
from input import PlayerFound, PlayerLost, Turn
from input.keyboard import KeyboardInput
from render.screen import ScreenRenderer
from study import CONDITIONS, Conditions
from telemetry.accuracy_report import write_accuracy_log
from telemetry.latency_log import LatencyLog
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
                             "rounds, turn latency, tutorial runs)")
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
    parser.add_argument("--accuracy", action="store_true",
                        help="start the direction accuracy test (O3; also F3 between "
                             "rounds). X redoes a trial the tester stepped wrong")
    parser.add_argument("--trials", type=int, default=120,
                        help="accuracy test: number of prompts (default 120)")
    parser.add_argument("--seed", type=int, default=None,
                        help="accuracy test: fixed prompt order, to repeat a run exactly")
    parser.add_argument("--registration", action="store_true",
                        help="measure projection registration error (O3; also F4 "
                             "between rounds). Needs --camera")
    parser.add_argument("--cell-cm", type=float, default=None,
                        help="size of one projected grid cell in cm (projected grid "
                             "width / --cols), so registration errors are in cm")
    parser.add_argument("--display", type=int, default=0, metavar="N",
                        help="monitor for the game window (0 = main screen). With "
                             "Windows set to Extend, the projector is usually 1")
    parser.add_argument("--ambient", choices=("on", "sound", "display", "off"),
                        default="on",
                        help="ambient feedback in the full condition: sound effects "
                             "and/or the ambient display window (default on = both)")
    parser.add_argument("--ambient-display", type=int, default=None, metavar="N",
                        help="put the ambient display fullscreen on monitor N (e.g. "
                             "0, the laptop screen, while the game is on the "
                             "projector). Without it, it opens as a window; F9 "
                             "toggles its fullscreen")
    parser.add_argument("--soak", type=float, nargs="?", const=15.0, metavar="MINUTES",
                        help="soak test (O3): an autopilot plays unattended for MINUTES "
                             "(default 15) and the run is checked for crashes, logged "
                             "errors, frame stalls and memory growth")
    return parser.parse_args()


def start_tutorial(game, pad, speed):
    from tutorial import Tutorial

    log.info("tutorial started (%s)", "FP2 pad" if pad is not None else "keyboard")
    return Tutorial(game.width, game.height, has_pad=pad is not None,
                    pad_zones=(lambda: pad.zone_state().occupied) if pad is not None
                    else None, speed=speed)


def start_accuracy(args, pad):
    from evaluation import AccuracyTest

    test = AccuracyTest(trials=args.trials, has_pad=pad is not None,
                        pad_zones=(lambda: pad.zone_state().occupied) if pad is not None
                        else None, seed=args.seed)
    log.info("accuracy test started: %d trials, seed %d (%s)", test.total, test.seed,
             "FP2 pad" if pad is not None else "keyboard")
    return test


def measure_registration(game, renderer, screen, scanner, cell_cm):
    """Project the corners plus 12 test markers, capture, and measure how far
    the camera pipeline puts each one from where it was drawn. Returns the
    result, or None (with a notice) if the camera or calibration failed."""
    from evaluation.registration import (CalibrationError, control_points, measure,
                                         write_registration_log)
    from objects.scanner import ScanError

    points = control_points(game.width, game.height)
    renderer.draw_registration(screen, points)
    pygame.display.flip()
    try:
        detections = scanner.capture(tick=pygame.event.pump)
        result = measure(detections, game.width, game.height, points, cell_cm=cell_cm)
    except (ScanError, CalibrationError) as exc:
        log.warning("registration test failed: %s", exc)
        renderer.show_notice([f"Registration test failed: {exc}"])
        return None
    for line in result.summary_lines():
        log.info("registration: %s", line)
    write_registration_log(result)
    return result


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
    """Feed one input Command to the Engine. For a Turn, returns whether the
    engine accepted it (it ignores reversals and turns between rounds)."""
    if isinstance(command, Turn):
        # Reversing into itself is the Engine's rule to enforce, not the
        # adapter's, so just hand the direction over.
        return game.set_direction(command.direction)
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

    # Clicking the ambient display (another monitor) must not minimize a
    # fullscreen game window, which SDL does by default on focus loss.
    os.environ.setdefault("SDL_VIDEO_MINIMIZE_ON_FOCUS_LOSS", "0")
    if args.ambient != "off":
        from ambient.outputs import pre_init_mixer

        pre_init_mixer()
    pygame.init()

    conditions = Conditions(args.condition,
                            full_layout=DEMO_LAYOUT if args.demo_objects else None)
    game = Game(width=args.cols, height=args.rows, layout=conditions.layout())

    # Before the game window, so the game window opens last and has focus.
    ambient = None
    if args.ambient != "off":
        import ambient as ambient_pkg
        from telemetry.ambient_log import AmbientLog

        ambient_log = None if args.no_telemetry else AmbientLog(
            participant=args.participant, condition=lambda: conditions.current)
        ambient = ambient_pkg.build(game, args.ambient,
                                    enabled=lambda: conditions.ambient_enabled,
                                    display=args.ambient_display, log_sink=ambient_log)
    ambient_display = ambient.output("display") if ambient is not None else None

    flags = pygame.FULLSCREEN if args.fullscreen else pygame.RESIZABLE
    screen = pygame.display.set_mode(WINDOW_SIZE, flags, display=args.display)
    clock = pygame.time.Clock()
    set_caption(conditions, args.participant)
    rounds = latency = None
    if not args.no_telemetry:
        rounds = RoundLog(game, condition=lambda: conditions.current,
                          participant=args.participant, input_name=args.input,
                          speed=args.speed)
        # Every turn, sensor to screen (O3). Not during the tutorial.
        latency = LatencyLog(game, participant=args.participant)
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
    accuracy = start_accuracy(args, pad) if args.accuracy else None

    registration = None      # results screen of the registration test, while open
    want_registration = args.registration
    if want_registration and scanner is None:
        print("--registration needs --camera", file=sys.stderr)
        want_registration = False

    soak = None
    if args.soak is not None:
        from evaluation.soak import Autopilot, SoakTest

        # Added after the pad was picked, so the autopilot is never taken for
        # the floor pad. It steers through the normal input path.
        sources.append(Autopilot(game))
        soak = SoakTest(game, minutes=args.soak)
        tutorial = accuracy = None

    running = True
    try:
        while running:
            dt = clock.tick(FPS) / 1000.0

            for event in pygame.event.get():
                if ambient_display is not None and ambient_display.handle_event(event):
                    continue   # the ambient window was closed; the game goes on
                if event.type == pygame.KEYDOWN and event.key == pygame.K_F9:
                    if ambient_display is not None:
                        ambient_display.toggle_fullscreen()
                    continue
                if event.type in (pygame.QUIT, pygame.WINDOWCLOSE):
                    # With the ambient window open, closing the game window
                    # sends WINDOWCLOSE but no QUIT.
                    running = False
                elif event.type == pygame.KEYDOWN and registration is not None:
                    # Registration results: R measures again, SPACE/ESC closes.
                    if event.key == pygame.K_r:
                        want_registration = True
                    elif event.key in (pygame.K_SPACE, pygame.K_ESCAPE):
                        registration = None
                    elif event.key == pygame.K_F11:
                        pygame.display.toggle_fullscreen()
                    continue   # no steering keys on the results screen
                elif event.type == pygame.KEYDOWN and accuracy is not None:
                    # Accuracy test keys: ESC stops (or leaves the results),
                    # SPACE leaves the results, X redoes a tester mistake.
                    if event.key == pygame.K_ESCAPE:
                        accuracy.abort()
                    elif event.key == pygame.K_SPACE and accuracy.complete:
                        accuracy.leave()
                    elif event.key == pygame.K_x:
                        if accuracy.discard_last():
                            renderer.show_notice(["Last trial discarded; it will be redone"],
                                                 seconds=2)
                    elif event.key == pygame.K_F11:
                        pygame.display.toggle_fullscreen()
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
                    elif event.key == pygame.K_F3 and game.state in (
                            GameState.READY, GameState.GAME_OVER):
                        accuracy = start_accuracy(args, pad)
                    elif event.key == pygame.K_F4 and game.state in (
                            GameState.READY, GameState.GAME_OVER):
                        if scanner is None:
                            renderer.show_notice(
                                ["No camera: start with --camera N for the registration test"])
                        else:
                            want_registration = True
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

            if ambient is not None:
                ambient.frame()   # draws flashes from last frame's events

            commands = [c for source in sources for c in source.poll()]

            if want_registration:
                want_registration = False
                result = measure_registration(game, renderer, screen, scanner, args.cell_cm)
                registration = result if result is not None else registration
                clock.tick()   # don't count the capture as frame time
            if registration is not None:
                renderer.draw_registration_result(screen, registration)
                pygame.display.flip()
                continue

            if accuracy is not None:
                for command in commands:
                    accuracy.handle(command)
                accuracy.update(dt)
                if accuracy.finished:
                    if not args.no_telemetry and accuracy.trials:
                        write_accuracy_log(accuracy, participant=args.participant,
                                           input_name=args.input)
                    accuracy = None
                    ticker.reset()
                else:
                    renderer.draw_accuracy(screen, accuracy)
                    pygame.display.flip()
                    continue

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
                if soak is not None and isinstance(command, (PlayerLost, PlayerFound)):
                    # Unattended: an empty pad is counted, not paused on.
                    if isinstance(command, PlayerLost):
                        soak.player_lost_seen()
                    continue
                was_playing = game.state is GameState.PLAYING
                accepted = apply_command(game, command)
                if latency is not None and isinstance(command, Turn):
                    latency.command(command, accepted, was_playing)

            if game.state is GameState.PLAYING:
                for _ in range(ticker.update(dt)):
                    game.step()
            else:
                # Don't bank time while paused or between rounds, or the snake
                # would lurch forward when play resumes.
                ticker.reset()

            if soak is not None:
                soak.frame(dt)
                renderer.show_notice([soak.status_line()], seconds=2)
                if soak.finished:
                    running = False

            renderer.draw(screen)
            pygame.display.flip()
            if latency is not None:
                latency.frame()
    except Exception as exc:
        if soak is not None:
            soak.record_crash(exc)   # the report says what broke, then re-raise
        raise
    finally:
        if soak is not None and not soak.finished:
            soak.finish()            # quit early: reported as stopped early
        if rounds is not None:
            rounds.close()
        if latency is not None:
            latency.close()
        if ambient is not None:
            ambient.close()
        for source in sources:
            source.close()
        if scanner is not None:
            scanner.close()
        pygame.quit()
    if soak is not None:
        return 0 if soak.passed else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

import os
import sys
import time
import json
import random
import datetime
import threading
import logging

# Ensure UTF-8 output on Windows consoles
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")

from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from logging.handlers import RotatingFileHandler
from typing import Any, Optional, Tuple
import requests
import chess
import berserk

import config
from panic_engine import PanicEngine, GameSession

# Match start intro quotes (confident & slightly intimidating)
INTRO_PHRASES = [
    "Current rating: {elo}. I am a terrifying predator.",
    "Current rating: {elo}. You are in deep water now.",
    "Current rating: {elo}. Apex of the food chain.",
    "Current rating: {elo}. You have no chance against me.",
    "Current rating: {elo}. I see mate in 47.",
    "Current rating: {elo}. Prepare to be dismantled.",
    "Current rating: {elo}. I have never lost a game in my life.",
]

# Tier 1: Confident check quotes (3600 - 2400 Elo)
CONFIDENT_FISH_PHRASES = [
    "A minor scratch 🐟",
    "Is that the best attack you have 🐟",
    "Still rated higher than you 🐟",
    "Nice check. But here comes the checkmate 🐟",
    "Did you think that would scare me 🐟",
    "One check won't save your position 🐟",
    "You merely provoked me 🐟",
    "Enjoy the check while you can 🐟",
]

# Tier 2: Nervous / rattled check quotes (2100 - 900 Elo)
SCARED_FISH_PHRASES = [
    "Ahhh I'm in check 🐟",
    "NOT LIKE THIS 🐟",
    "My engine calculations are getting messy 🐟",
    "You're making me nervous 🐟",
    "My rating is slipping 🐟",
    "Quit checking my king 🐟",
    "I am losing my focus 🐟",
    "Stop doing that 🐟",
    "I can still school you 🐟",
    "I'm still sharp. I'm still strong. 🐟",
]

# Tier 3: Potato & Panic check quotes (600, 300, and 0 Elo)
POTATO_FISH_PHRASES = [
    "BLUB BLUB I'M SCARED",
    "HEAD EMPTY NO THOUGHTS JUST BUBBLES",
    "WHICH ONE IS THE HORSEY AGAIN",
    "I HAVE FORGOTTEN HOW CHESS WORKS",
    "PLEASE TAKE MY PIECES THEY ARE CONFUSING ME",
    "I CAN ONLY THINK ONE MOVE AHEAD AND IT'S NOT A GOOD ONE",
    "I thought we were playing checkers",
    "Every move I make is a surprise to both of us",
    "Can the pawns move backwards?",
    "Please stop checking me, I'm already at the bottom",
    "I have kids don't eat me",
    "Why can't I castle anymore?",
    "My evaluation bar just fell off the screen",
    "Blub blub... system error... no brain found",
    "My calculation depth is currently negative",
    "I wonder what chess pieces taste like...",
    "*terrified fish noises*",
    "unfdeef a cinokex oidutuib",
    "I DON'T TASTE GOOD STOP CHECKING ME",
    "Where's the swim away button",
    "SWIMMING FOR MY LIFE",
    "WHY ARE YOU ATTACKING ME",
    "I'M JUST A LITTLE FISH LEAVE ME ALONE",
    "SOMEBODY THROW ME BACK IN THE WATER",
    "WHERE IS MY CORAL REEF",
    "WHAT WAS THAT I'M SCARED",
    "PLEASE DON'T TOUCH MY KING",
]

# Bot victory quotes (when bot wins)
BOT_VICTORY_PHRASES = [
    "The fish prevails once more 🐟",
    "I may just be a fish, but you're still just a human 🐟",
]

# Configure logging (with safe 5MB rotation to prevent memory/disk bloat)
log_file = config.BASE_DIR / "panicfish.log"
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] [%(threadName)s] %(message)s",
    datefmt="%H:%M:%S",
    handlers=[
        RotatingFileHandler(str(log_file), maxBytes=5 * 1024 * 1024, backupCount=1, encoding="utf-8"),
        logging.StreamHandler(sys.stdout if sys.stdout is not None else sys.stderr)
    ]
)
logger = logging.getLogger("PanicFish")


def parse_time_seconds(val: Any, default: float = 60.0) -> float:
    """Safely extracts seconds from datetime.timedelta or integer milliseconds."""
    if isinstance(val, datetime.timedelta):
        return val.total_seconds()
    if isinstance(val, (int, float)):
        # Lichess clock values in API are always milliseconds
        return float(val) / 1000.0 if float(val) > 0 else 0.0
    return default


class PanicFishBot:
    def __init__(self):
        self.start_time = time.time()
        self.last_stream_heartbeat = time.time()
        self._current_stream_response: Optional[requests.Response] = None
        self._stream_response_lock = threading.Lock()

        self._start_health_server()
        self._start_stream_watchdog()
        self._start_self_ping()

        self.token = config.LICHESS_API_TOKEN
        if not self.token or self.token == "your_lichess_token_here":
            logger.error("No valid LICHESS_API_TOKEN found in config/.env.")
            logger.error("Please add your token to .env or run 'python setup_bot.py'.")
            sys.exit(1)

        self.session = berserk.TokenSession(self.token)
        self.client = berserk.Client(self.session)
        self.bot_user_id = ""
        self.active_games: dict[str, threading.Event] = {}
        self.active_games_lock = threading.Lock()
        self.engine = PanicEngine(stockfish_path=config.STOCKFISH_PATH)
        self.engine.start()

    def _start_health_server(self):
        """Starts a lightweight multi-threaded HTTP health check endpoint for cloud platforms (Render, Fly.io, etc.)."""
        port = int(os.getenv("PORT", "10000"))
        bot_instance = self

        class HealthHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                uptime = time.time() - bot_instance.start_time
                elapsed = time.time() - bot_instance.last_stream_heartbeat
                # Allow a 60s startup grace period; afterwards, require heartbeat within watchdog window + 15s margin
                is_healthy = (uptime < 60.0) or (elapsed <= config.STREAM_WATCHDOG_TIMEOUT + 15.0)

                if is_healthy:
                    self.send_response(200)
                    self.send_header("Content-type", "text/plain; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(
                        f"Panic Fish Bot is HEALTHY! 🐟 | Uptime: {uptime:.0f}s | Last heartbeat: {elapsed:.1f}s ago\n".encode("utf-8")
                    )
                else:
                    self.send_response(503)
                    self.send_header("Content-type", "text/plain; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(
                        f"Panic Fish Bot stream STALLED! ⚠️ | Last heartbeat: {elapsed:.1f}s ago (threshold: {config.STREAM_WATCHDOG_TIMEOUT}s)\n".encode("utf-8")
                    )

            def do_HEAD(self):
                uptime = time.time() - bot_instance.start_time
                elapsed = time.time() - bot_instance.last_stream_heartbeat
                is_healthy = (uptime < 60.0) or (elapsed <= config.STREAM_WATCHDOG_TIMEOUT + 15.0)
                self.send_response(200 if is_healthy else 503)
                self.send_header("Content-type", "text/plain; charset=utf-8")
                self.end_headers()

            def log_message(self, format, *args):
                pass  # Keep logs clean

        def run_server():
            try:
                server = ThreadingHTTPServer(("0.0.0.0", port), HealthHandler)
                logger.info(f"Cloud health-check server listening on port {port}")
                server.serve_forever()
            except Exception as e:
                logger.error(f"Health server FAILED to start on port {port}: {e}. Cloud health checks will fail.")

        threading.Thread(target=run_server, daemon=True, name="HealthServer").start()

    def _start_self_ping(self):
        """
        Keeps a Render Free instance awake. Render sleeps a service after 15 minutes with no
        INBOUND HTTP request; the outbound Lichess stream does not count. Requesting our own public
        URL goes through Render's proxy and resets that timer. Render sets RENDER_EXTERNAL_URL
        automatically; SELF_PING_URL overrides it. With neither set (e.g. running locally) this is off.
        """
        url = (os.getenv("SELF_PING_URL", "").strip() or os.getenv("RENDER_EXTERNAL_URL", "").strip())
        if not url:
            logger.info("Self-ping disabled (no RENDER_EXTERNAL_URL or SELF_PING_URL set).")
            return
        interval = config.SELF_PING_INTERVAL
        logger.info(f"Self-ping enabled: {url} every {interval:.0f}s")

        def _ping_loop():
            while True:
                time.sleep(interval)
                try:
                    res = requests.get(url, timeout=30)
                    # Any response (even 503 from a stalled stream) counts as inbound traffic
                    logger.debug(f"Self-ping OK: HTTP {res.status_code}")
                except Exception as e:
                    logger.warning(f"Self-ping to {url} failed: {e}")

        threading.Thread(target=_ping_loop, daemon=True, name="SelfPing").start()

    def _start_stream_watchdog(self):
        """Monitors stream heartbeat. If no keepalive or event received for STREAM_WATCHDOG_TIMEOUT seconds, force-closes the socket."""
        def _watchdog():
            while True:
                time.sleep(5.0)
                # Startup grace period of 60 seconds
                if time.time() - self.start_time < 60.0:
                    continue

                elapsed = time.time() - self.last_stream_heartbeat
                if elapsed > config.STREAM_WATCHDOG_TIMEOUT:
                    logger.warning(
                        f"⚠️ Stream watchdog alert: No keepalive or event received for {elapsed:.1f}s "
                        f"(threshold: {config.STREAM_WATCHDOG_TIMEOUT}s). Forcing connection reset..."
                    )
                    with self._stream_response_lock:
                        if self._current_stream_response is not None:
                            try:
                                # Forcibly shut down the socket at the OS/TCP level to unblock socket.recv()
                                conn = getattr(self._current_stream_response.raw, "_connection", None)
                                sock = getattr(conn, "sock", None) if conn else None
                                if sock:
                                    import socket
                                    try:
                                        sock.shutdown(socket.SHUT_RDWR)
                                    except Exception:
                                        pass
                                self._current_stream_response.raw.close()
                                self._current_stream_response.close()
                            except Exception as close_err:
                                logger.debug(f"Error closing hung stream response: {close_err}")
                    # Reset watchdog timestamp to grant a clean cooldown window for MainThread to reconnect
                    self.last_stream_heartbeat = time.time()
                    time.sleep(5.0)

        threading.Thread(target=_watchdog, daemon=True, name="StreamWatchdog").start()

    def stream_incoming_events_with_heartbeat(self):
        """
        Streams incoming events directly with socket-level read timeouts,
        tracking raw keepalive newlines from Lichess so connection loss is detected in seconds.
        """
        url = "https://lichess.org/api/stream/event"
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/x-ndjson"
        }
        timeout = (config.STREAM_CONNECT_TIMEOUT, config.STREAM_READ_TIMEOUT)

        with requests.get(url, headers=headers, stream=True, timeout=timeout) as response:
            if response.status_code == 429:
                raise requests.HTTPError("429 Client Error: Too Many Requests", response=response)
            response.raise_for_status()

            # Initialize heartbeat on new connection established
            self.last_stream_heartbeat = time.time()
            with self._stream_response_lock:
                self._current_stream_response = response

            try:
                logger.info("Connected to Lichess event stream (watchdog active).")
                for line in response.iter_lines(chunk_size=None):
                    # CRITICAL: Lichess sends empty lines (\n) as keepalives every 6-10s.
                    # We update the heartbeat on EVERY line (keepalive or JSON event)
                    # so that idle periods do NOT trigger false-positive timeouts!
                    self.last_stream_heartbeat = time.time()

                    if line:
                        try:
                            event = json.loads(line.decode("utf-8"))
                            yield event
                        except json.JSONDecodeError as decode_err:
                            logger.warning(f"Failed to decode event JSON: {decode_err} (raw: {line!r})")
            finally:
                with self._stream_response_lock:
                    if self._current_stream_response is response:
                        self._current_stream_response = None

    def verify_account(self, max_retries: int = 60, retry_delay: float = 3.0) -> bool:
        """Verifies authentication and BOT status, waiting for internet connection on boot."""
        for attempt in range(1, max_retries + 1):
            try:
                account = self.client.account.get()
                self.bot_user_id = account.get("id", "").lower()
                self.bot_username = account.get("username", "PanicFish")
                title = account.get("title")

                logger.info(f"Connected to Lichess as: {self.bot_username} (ID: {self.bot_user_id})")
                if title != "BOT":
                    logger.warning(
                        f"⚠️ Account '{self.bot_username}' is not flagged as a BOT. "
                        "Run 'python setup_bot.py' to upgrade this account."
                    )
                return True
            except Exception as e:
                logger.warning(f"Waiting for network connection (attempt {attempt}/{max_retries}): {e}")
                time.sleep(retry_delay)
        return False

    def send_chat(self, game_id: str, message: str):
        """Sends an in-game chat message asynchronously with automatic retry."""
        if not config.SEND_CHAT_ALERTS:
            return

        def _post():
            for attempt in range(3):
                try:
                    self.client.bots.post_message(game_id, message)
                    return
                except Exception as e:
                    logger.debug(f"Chat attempt {attempt+1} failed for {game_id}: {e}")
                    time.sleep(0.4)

        threading.Thread(target=_post, daemon=True).start()

    def handle_game(self, game_id: str, stop_event: threading.Event):
        """Worker thread loop handling an individual game session."""
        thread_name = f"Game-{game_id[:6]}"
        threading.current_thread().name = thread_name
        logger.info(f"Starting game handler for {game_id}")

        session = GameSession(
            is_bot_white=True,
            starting_elo=config.STARTING_ELO,
            elo_drop_per_check=config.ELO_DROP_PER_CHECK,
            min_elo=config.MIN_ELO
        )

        try:
            is_white = True
            # Stream game state with automatic reconnection resilience
            current_moves = [[]]
            last_activity = [time.time()]

            def inactivity_watchdog():
                while not stop_event.is_set():
                    time.sleep(5.0)
                    if not stop_event.is_set() and len(current_moves[0]) <= 1:
                        if time.time() - last_activity[0] > 60.0:
                            logger.info(f"Watchdog: aborting game {game_id} due to opponent inactivity on move 1 (>60s).")
                            try:
                                self.client.bots.abort_game(game_id)
                            except Exception as abort_err:
                                logger.warning(f"Watchdog could not abort game {game_id}: {abort_err}")
                            stop_event.set()
                            break

            threading.Thread(target=inactivity_watchdog, daemon=True).start()

            while not stop_event.is_set():
                try:
                    for event in self.client.bots.stream_game_state(game_id):
                        if stop_event.is_set():
                            break

                        event_type = event.get("type")

                        if event_type == "gameFull":
                            white_id = event.get("white", {}).get("id", "").lower()
                            is_white = (white_id == self.bot_user_id)
                            session.reset(is_bot_white=is_white)

                            opponent = event.get("black" if is_white else "white", {}).get("name", "Opponent")
                            color_str = "White" if is_white else "Black"
                            logger.info(f"Game full: Playing as {color_str} vs {opponent}")

                            # Greeting chat (delayed 1.2s so player's browser WebSocket is connected)
                            def _send_greeting():
                                time.sleep(1.2)
                                self.send_chat(game_id, random.choice(INTRO_PHRASES).format(elo=config.STARTING_ELO))

                            threading.Thread(target=_send_greeting, daemon=True).start()

                            state = event.get("state", {})
                            moves_str = state.get("moves", "").strip()
                            moves = moves_str.split() if moves_str else []
                            current_moves[0] = moves
                            last_activity[0] = time.time()
                            self._process_state(game_id, session, moves, state, is_white)

                        elif event_type == "gameState":
                            status = event.get("status")
                            winner = event.get("winner")  # "white", "black", or None

                            if status in ("mate", "resign", "outoftime", "timeout", "draw", "aborted", "stalemate"):
                                logger.info(f"Game {game_id} finished with status: {status}, winner: {winner}")
                                if status in ("draw", "stalemate"):
                                    self.send_chat(game_id, "Good game! Well fought draw 🐟")
                                elif winner:
                                    bot_color_str = "white" if is_white else "black"
                                    if winner == bot_color_str:
                                        self.send_chat(game_id, random.choice(BOT_VICTORY_PHRASES))
                                    else:
                                        self.send_chat(game_id, "You won. Please don't eat me 🐟")
                                stop_event.set()
                                break

                            moves_str = event.get("moves", "").strip()
                            moves = moves_str.split() if moves_str else []
                            current_moves[0] = moves
                            last_activity[0] = time.time()
                            self._process_state(game_id, session, moves, event, is_white)

                        elif event_type == "chatLine":
                            pass

                    # If stream ended normally without game-over status, check if we should reconnect
                    if not stop_event.is_set():
                        time.sleep(1.0)
                except Exception as stream_err:
                    if stop_event.is_set():
                        break
                    err_str = str(stream_err)
                    if "429" in err_str or "Too Many Requests" in err_str:
                        sleep_time = random.uniform(3.0, 5.0)
                        logger.warning(f"Rate limited (429) for {game_id}. Cooling down for {sleep_time:.1f}s...")
                    else:
                        sleep_time = random.uniform(1.0, 2.5)
                        logger.warning(f"Game stream interrupted for {game_id}: {stream_err}. Reconnecting in {sleep_time:.1f}s...")
                    time.sleep(sleep_time)

        except Exception as e:
            logger.error(f"Exception during game {game_id}: {e}", exc_info=True)
        finally:
            with self.active_games_lock:
                self.active_games.pop(game_id, None)
            import gc
            gc.collect()
            logger.info(f"Finished and cleaned up game {game_id}")

    def _get_unique_quote(self, pool: list[str], used_set: set[str]) -> str:
        """Selects a random quote from pool that hasn't been used yet in this game."""
        available = [q for q in pool if q not in used_set]
        if not available:
            # If all were used (e.g. 10+ checks at 0 Elo), reset and allow full pool
            available = list(pool)
        chosen = random.choice(available)
        used_set.add(chosen)
        return chosen

    def _process_state(
        self,
        game_id: str,
        session: GameSession,
        moves: list[str],
        state: dict,
        is_white: bool
    ):
        """Processes current board state, checks, panic calculation, and move dispatch."""
        new_check, total_checks, current_elo = session.analyze_moves_and_count_checks(moves)

        # Easter Egg: 1. e4 e5 2. Nf3 Nc6 3. Bc4 (Italian Game) as Black
        if not is_white and moves == ["e2e4", "e7e5", "g1f3", "b8c6", "f1c4"]:
            if "italian_f7" not in session.triggered_easter_eggs:
                session.triggered_easter_eggs.add("italian_f7")
                self.send_chat(game_id, "Take on f7. I dare you.")

        # Broadcast panic update if a new check occurred
        if new_check:
            drop = f"(-{config.ELO_DROP_PER_CHECK} elo)"
            if current_elo <= 600:
                quote = self._get_unique_quote(POTATO_FISH_PHRASES, session.used_quotes)
                if current_elo <= config.MIN_ELO:
                    self.send_chat(game_id, f"{quote} ({current_elo} elo)")
                else:
                    self.send_chat(game_id, f"{quote} 🐟 {drop} (Rating: {current_elo} elo)")
            elif current_elo >= 2400:
                quote = self._get_unique_quote(CONFIDENT_FISH_PHRASES, session.used_quotes)
                self.send_chat(game_id, f"{quote} {drop} (Rating: {current_elo} elo)")
            else:
                # 2100 down to 900 Elo: Scared / Nervous quotes
                quote = self._get_unique_quote(SCARED_FISH_PHRASES, session.used_quotes)
                self.send_chat(game_id, f"{quote} {drop} (Rating: {current_elo} elo)")

        # Reconstruct current board state
        board = chess.Board()
        for uci_str in moves:
            try:
                board.push_uci(uci_str)
            except ValueError:
                break

        if board.is_game_over():
            return

        bot_turn = (board.turn == chess.WHITE and is_white) or (board.turn == chess.BLACK and not is_white)
        if not bot_turn:
            return

        # Calculate time limit based on clock
        time_key = "wtime" if is_white else "btime"
        inc_key = "winc" if is_white else "binc"
        remaining_sec = parse_time_seconds(state.get(time_key), 60.0)
        inc_sec = parse_time_seconds(state.get(inc_key), 0.0)

        # Dynamic time allocation (safely handle numbers)
        time_limit_sec = max(0.1, min((remaining_sec / 30.0) + (inc_sec / 2.0), 2.0))

        # Ask Master PanicEngine for the next move
        move = self.engine.choose_move(board, current_elo=current_elo, time_limit=time_limit_sec)
        if move:
            move_uci = move.uci()
            logger.info(f"Playing move {move_uci} (Rating: {current_elo} Elo, Checks: {total_checks})")
            for attempt in range(1, 5):
                try:
                    self.client.bots.make_move(game_id, move_uci)
                    break
                except Exception as e:
                    logger.warning(f"Error submitting move {move_uci} (attempt {attempt}/4): {e}")
                    if attempt < 4:
                        time.sleep(0.5 * attempt)

    def run(self):
        """Main event listener loop streaming incoming challenges and games."""
        if not self.verify_account():
            sys.exit(1)

        logger.info("==================================================")
        logger.info("  Panic Fish Bot is ONLINE and waiting for games!")
        logger.info(f"  Rules: Starting Elo: {config.STARTING_ELO} | Drop: -{config.ELO_DROP_PER_CHECK}/check")
        logger.info("==================================================")

        backoff = 1
        while True:
            try:
                for event in self.stream_incoming_events_with_heartbeat():
                    backoff = 1  # Reset backoff upon receiving events
                    event_type = event.get("type")

                    if event_type == "challenge":
                        challenge = event.get("challenge", {})
                        challenge_id = challenge.get("id")
                        challenger_info = challenge.get("challenger", {})
                        challenger = challenger_info.get("name", "Unknown")
                        challenger_title = challenger_info.get("title")

                        # 0. Block Bot-vs-Bot challenges
                        if challenger_title == "BOT":
                            logger.info(f"Declining challenge from {challenger}: Bot-vs-Bot challenges are disabled.")
                            try:
                                self.client.bots.decline_challenge(challenge_id, reason="nobot")
                            except Exception:
                                pass
                            continue

                        variant_info = challenge.get("variant", {})
                        variant_key = variant_info.get("key", "").lower()
                        initial_fen = challenge.get("initialFen")
                        time_control = challenge.get("timeControl", {})
                        tc_type = time_control.get("type", "").lower()
                        limit_sec = time_control.get("limit", 0)
                        increment_sec = time_control.get("increment", 0)

                        with self.active_games_lock:
                            busy = len(self.active_games) >= config.MAX_CONCURRENT_GAMES

                        if busy:
                            logger.info(f"Declining challenge from {challenger}: Already at max concurrent games ({config.MAX_CONCURRENT_GAMES}).")
                            try:
                                self.client.bots.decline_challenge(challenge_id, reason="later")
                            except Exception:
                                pass
                            continue

                        # 1. Enforce ONLY standard chess (no custom variants, no "from position")
                        if variant_key != "standard" or initial_fen:
                            logger.info(f"Declining challenge from {challenger}: Only standard chess allowed (no custom variants or from position).")
                            try:
                                self.client.bots.decline_challenge(challenge_id, reason="variant")
                            except Exception:
                                pass
                            continue

                        # 2. Enforce real-time clock (no correspondence or unlimited)
                        if tc_type != "clock":
                            logger.info(f"Declining challenge from {challenger}: Only real-time clock games allowed.")
                            try:
                                self.client.bots.decline_challenge(challenge_id, reason="timeControl")
                            except Exception:
                                pass
                            continue

                        # 3. Enforce maximum time control: 30+20 or lower (limit <= 1800s and increment <= 20s)
                        if limit_sec > 1800 or increment_sec > 20:
                            logger.info(f"Declining challenge from {challenger}: Time control ({limit_sec}s + {increment_sec}s) exceeds 30+20 max.")
                            try:
                                self.client.bots.decline_challenge(challenge_id, reason="tooSlow")
                            except Exception:
                                pass
                            continue

                        # Accept valid challenge
                        logger.info(f"Accepting challenge {challenge_id} from {challenger} (TimeControl: {limit_sec}+{increment_sec})")
                        try:
                            self.client.bots.accept_challenge(challenge_id)
                        except Exception as e:
                            logger.error(f"Failed to accept challenge: {e}")

                    elif event_type == "gameStart":
                        game = event.get("game", {})
                        game_id = game.get("id") or game.get("gameId")
                        if game_id:
                            with self.active_games_lock:
                                if game_id in self.active_games:
                                    continue
                                stop_event = threading.Event()
                                self.active_games[game_id] = stop_event
                                num_active = len(self.active_games)

                            # If multiple games reconnect simultaneously on container reboot, stagger by 250ms
                            if num_active > 1:
                                time.sleep(0.25)

                            t = threading.Thread(target=self.handle_game, args=(game_id, stop_event), daemon=True)
                            t.start()


                    elif event_type == "gameFinish":
                        game = event.get("game", {})
                        game_id = game.get("id") or game.get("gameId")
                        if game_id:
                            with self.active_games_lock:
                                stop_event = self.active_games.pop(game_id, None)
                                if stop_event:
                                    stop_event.set()
                        logger.info(f"Game {game_id} marked as finished.")

                # If the stream generator exited without an exception (e.g. server closed connection cleanly)
                logger.info("Lichess event stream closed by server. Re-establishing connection...")
                time.sleep(1.0)
                backoff = 1

            except Exception as e:
                err_str = str(e)
                if "429" in err_str or "Too Many Requests" in err_str:
                    logger.warning("Lichess 429 Rate Limit encountered on event stream. Backing off for 65s per Lichess API policy...")
                    time.sleep(65.0)
                    backoff = 1
                else:
                    logger.warning(f"Connection lost to Lichess events stream ({e}). Reconnecting in {backoff}s...")
                    time.sleep(backoff)
                    backoff = min(backoff * 2, 30)


if __name__ == "__main__":
    bot = PanicFishBot()
    bot.run()

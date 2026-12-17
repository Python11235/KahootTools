import asyncio
import random
import string
import sys
import threading
import time

# Windows-specific keypress detection
try:
    import msvcrt
except ImportError:
    msvcrt = None  # fallback to Enter if not on Windows

from kahoot import KahootClient
from kahoot.packets.impl.respond import RespondPacket
from kahoot.packets.server.question_start import QuestionStartPacket


class BotKahootClient(KahootClient):
    """KahootClient that reports the server's login result.

    kahoot-py (1.1.0) has no 'joined' event, no send_answer() and no
    disconnect(); join_game() only returns once the connection ends.  The
    'loginResponse' message is the actual confirmation that the bot is in
    the game, and _handle_message() is the only place to observe it.
    """

    def __init__(self, on_login_message):
        super().__init__()
        self._on_login_message = on_login_message

    async def _handle_message(self, game_pin, message):
        if isinstance(message, dict) and self._on_login_message is not None:
            if message.get("type") == "loginResponse" or message.get("status") == "LOCKED":
                try:
                    self._on_login_message(message)
                except Exception:
                    pass
        await super()._handle_message(game_pin, message)


class KahootSpammer:
    PHASE_ADDING = "adding"
    PHASE_ANSWERING = "answering"
    PHASE_STOPPED = "stopped"

    # How long one bot may take to get a loginResponse before it is given
    # up on (and counted as a failed join).
    JOIN_TIMEOUT = 45.0
    # How long the main thread waits for bot threads to disconnect at exit.
    SHUTDOWN_GRACE = 5.0

    def __init__(self):
        print(r'KahootTools - Remastered by Python/er - Originally made by xeny')

        while True:
            try:
                self.gamepin = int(input('PIN: '))
                break
            except ValueError:
                print("PIN must be a number.")

        while True:
            try:
                self.botamount = int(input('Amount of bots (max 2000): '))
                if self.botamount < 1:
                    print("Amount must be at least 1.")
                    continue
                break
            except ValueError:
                print("Amount must be a number.")

        self.custom_user = input('Enter desired username (5 or less chars) (leave blank if none): ')

        rate_input = input('Max bots per second (default 10, 0 = unlimited): ').strip()
        try:
            self.max_bots_per_second = float(rate_input) if rate_input else 10.0
        except ValueError:
            print(f"Invalid rate '{rate_input}', defaulting to 10.")
            self.max_bots_per_second = 10.0

        self._init_runtime_state()

    def _init_runtime_state(self):
        """(Re)set everything that changes while the tool is running."""
        self.successful_joins = 0
        self.failed_joins = 0
        self.active_bots = 0
        self.answers_sent = 0
        self.answer_failures = 0
        self._failure_counter = 0
        self._consecutive_failures = 0
        self._rate_limit_warned = False
        self._launch_start_time = None
        # Set on the second 's' press: disconnect everything and exit.
        self._stop_event = threading.Event()
        # Set as soon as adding ends (bot limit reached or first 's' press).
        self._adding_done = threading.Event()
        # Set together with _adding_done: bots may now send answers.
        self._answer_mode = threading.Event()
        self._phase = self.PHASE_ADDING
        self._phase_lock = threading.Lock()
        self._lock = threading.Lock()
        self._threads = []

    def randName(self, length):
        return ''.join(random.choice(string.ascii_letters) for _ in range(length))

    def _print_progress(self, force=False):
        if not self._launch_start_time:
            return
        with self._lock:
            total = self.successful_joins + self.failed_joins
            success = self.successful_joins
            failed = self.failed_joins
            active = self.active_bots
            answers = self.answers_sent
            elapsed = time.time() - self._launch_start_time
        if total % 10 == 0 or force:
            rate = total / elapsed if elapsed > 0 else 0
            print(
                f"\r[{total}/{self.botamount}] Joined: {success} | In game: {active} | "
                f"Failed: {failed} | Answers: {answers} | Rate: {rate:.1f}/s   ",
                end='', flush=True,
            )

    def _make_client(self, on_login_message):
        """Factory for the per-bot client (overridden in tests)."""
        return BotKahootClient(on_login_message)

    async def _shutdown_client(self, client):
        """Close a bot's websocket and HTTP session without ever raising."""
        comet = getattr(client, "client", None)
        if comet is not None:
            try:
                await asyncio.wait_for(comet.close(), timeout=2.0)
            except Exception:
                pass
        http = getattr(client, "http_client", None)
        if http is not None:
            try:
                http.close()
            except Exception:
                pass

    def _run_bot_thread(self, username):
        """Run one bot in its own thread + event loop.

        Required because the kahoot library's join_game uses a blocking
        httpx client internally; running bots in parallel threads keeps
        one slow/blocked join from freezing every other bot.
        """
        try:
            asyncio.run(self._bot_coro(username))
        except Exception as e:
            with self._lock:
                self.failed_joins += 1
                self._failure_counter += 1
                n = self._failure_counter
            if n == 1 or n % 25 == 0:
                print(f"\n[Thread error #{n}] {type(e).__name__}: {e}")

    async def _bot_coro(self, username):
        loop = asyncio.get_running_loop()

        # Per-bot dedupe: whichever outcome is counted first wins.
        state = {"counted": False, "joined": False}
        login_state = {"joined": False, "error": None}
        # Active question is remembered so a bot switched to answer mode
        # while a question is already running can still answer it.
        pending_question = {"packet": None, "deadline": 0.0}
        answered_blocks = set()

        def mark_success():
            with self._lock:
                if state["counted"]:
                    return False
                state["counted"] = True
                state["joined"] = True
                self.successful_joins += 1
                self.active_bots += 1
                self._consecutive_failures = 0
            self._print_progress()
            return True

        def mark_failure(reason=None):
            with self._lock:
                if state["counted"]:
                    return None
                state["counted"] = True
                self.failed_joins += 1
                self._failure_counter += 1
                self._consecutive_failures += 1
                n = self._failure_counter
                consecutive = self._consecutive_failures
                warn = False
                if consecutive >= 25 and not self._rate_limit_warned:
                    self._rate_limit_warned = True
                    warn = True
            if reason is not None and (n == 1 or n % 25 == 0):
                print(f"\n[Join error #{n}] {reason}")
            if warn:
                print(
                    "\n[Notice] Many consecutive join failures detected — "
                    "Kahoot is likely rate-limiting this IP or the game is full."
                )
            return n

        def record_answer(ok, detail=None):
            with self._lock:
                if ok:
                    self.answers_sent += 1
                    return
                self.answer_failures += 1
                n = self.answer_failures
            if n == 1 or n % 25 == 0:
                print(f"\n[Answer error #{n}] {detail}")

        def on_login_message(message):
            # loginResponse without an error is the real "joined" signal;
            # a LOCKED status or an explicit error is a failed join.
            if login_state["joined"] or login_state["error"]:
                return
            if message.get("error"):
                detail = message.get("description") or message.get("error")
                login_state["error"] = str(detail)
            elif message.get("status") == "LOCKED":
                login_state["error"] = "Game is locked"
            else:
                login_state["joined"] = True

        client = self._make_client(on_login_message)

        async def answer_packet(packet, check_deadline=False):
            """Send one random answer for *packet*, at most once per question."""
            if not self._answer_mode.is_set():
                return
            block = getattr(packet, "game_block_index", None)
            if block is None or block in answered_blocks:
                return
            if check_deadline and loop.time() > pending_question["deadline"]:
                return
            try:
                num_choices = int(getattr(packet, "number_of_choices", 0) or 0)
            except (TypeError, ValueError):
                num_choices = 0
            if num_choices <= 0:
                return

            # Claim the question before awaiting so the handler and the
            # catch-up path can never answer the same block twice.
            answered_blocks.add(block)
            choice = random.randrange(num_choices)
            try:
                # kahoot-py has no send_answer(); RespondPacket (id 45) is
                # the packet the library's own example uses to answer.
                await client.send_packet(
                    RespondPacket(client.game_pin, choice, block)
                )
            except Exception as e:
                record_answer(False, f"{type(e).__name__}: {e}")
            else:
                record_answer(True)

        async def answer_random(packet: QuestionStartPacket):
            try:
                pending_question["packet"] = packet
                try:
                    remaining = float(getattr(packet, "time_remaining", 0) or 0)
                except (TypeError, ValueError):
                    remaining = 0.0
                pending_question["deadline"] = loop.time() + remaining
                await answer_packet(packet)
            except Exception as e:
                # Never let an answer problem bubble into join_game(), which
                # would silently end this bot's connection.
                record_answer(False, f"{type(e).__name__}: {e}")

        client.on("question_start", answer_random)

        join_task = None
        try:
            join_task = asyncio.create_task(client.join_game(self.gamepin, username))
            started = loop.time()

            # ---- Phase 1: wait for the server's login verdict ----
            while not (login_state["joined"] or login_state["error"] or join_task.done()):
                if self._stop_event.is_set():
                    break
                if loop.time() - started >= self.JOIN_TIMEOUT:
                    login_state["error"] = f"join timed out after {self.JOIN_TIMEOUT:g}s"
                    break
                await asyncio.wait({join_task}, timeout=0.1)

            if login_state["joined"]:
                mark_success()

                # ---- Phase 2: stay connected and pump messages ----
                # join_task *is* the connection's message loop, so it must
                # keep running while the bot is in the game.
                while not self._stop_event.is_set() and not join_task.done():
                    pending = pending_question["packet"]
                    if pending is not None and self._answer_mode.is_set():
                        await answer_packet(pending, check_deadline=True)
                    await asyncio.wait({join_task}, timeout=0.1)
            elif not self._stop_event.is_set():
                # Failed, timed out, or the connection ended before login.
                if login_state["error"]:
                    mark_failure(login_state["error"])
                else:
                    exc = None
                    if join_task.done():
                        try:
                            exc = join_task.exception()
                        except (asyncio.CancelledError, asyncio.InvalidStateError):
                            exc = None
                    if exc is not None:
                        mark_failure(f"{type(exc).__name__}: {exc}")
                    else:
                        mark_failure("connection closed before join completed")
        except Exception as e:
            # Last-resort accounting: never let a bot vanish silently.
            if not state["counted"]:
                mark_failure(f"{type(e).__name__}: {e}")
        finally:
            if join_task is not None and not join_task.done():
                join_task.cancel()
            if join_task is not None:
                try:
                    await asyncio.gather(join_task, return_exceptions=True)
                except Exception:
                    pass
            if state["joined"]:
                with self._lock:
                    self.active_bots = max(0, self.active_bots - 1)
            await self._shutdown_client(client)

    # ------------------------------------------------------------------
    # Two-stage stop handling
    # ------------------------------------------------------------------

    def _begin_answering(self, reason):
        """End the adding phase (once) and switch the bots to answer mode."""
        with self._phase_lock:
            if self._phase != self.PHASE_ADDING:
                return False
            self._phase = self.PHASE_ANSWERING
        self._answer_mode.set()
        self._adding_done.set()

        with self._lock:
            active = self.active_bots
            joined = self.successful_joins
        launched = len(self._threads)
        if reason == "launched":
            print(
                f"\n\nAll {self.botamount} bots have been launched. "
                f"Answer mode is ON ({active} in game, {joined} joined)."
            )
        else:
            print(
                f"\n\nStopped adding bots after {launched} launches. "
                f"Answer mode is ON ({active} in game, {joined} joined)."
            )
        print("Press 's' again to disconnect all bots and exit.\n")
        return True

    def _handle_stop_key(self):
        """First press: stop adding + answer mode. Second press: exit."""
        with self._phase_lock:
            phase = self._phase
        if phase == self.PHASE_ADDING:
            self._begin_answering("key")
        elif phase == self.PHASE_ANSWERING:
            with self._phase_lock:
                if self._phase != self.PHASE_ANSWERING:
                    return
                self._phase = self.PHASE_STOPPED
            self._stop_event.set()
            print("\n\nStop command received. Shutting down...")

    def _listen_for_stop(self):
        """Background thread: wait for the user to press 's'."""
        if msvcrt is None:
            # Non-Windows fallback: 's' + Enter
            while not self._stop_event.is_set():
                try:
                    line = sys.stdin.readline()
                except Exception:
                    break
                if not line:
                    break
                if line.strip().lower() == 's':
                    self._handle_stop_key()
            return

        # Flush any keys left over from the input() prompts so a stray
        # Enter or character doesn't immediately trigger a stop.
        try:
            while msvcrt.kbhit():
                msvcrt.getch()
        except Exception:
            pass

        while not self._stop_event.is_set():
            try:
                if msvcrt.kbhit():
                    ch = msvcrt.getch()
                    if ch in (b'\x00', b'\xe0'):
                        # Function/arrow key: swallow its second byte.
                        msvcrt.getch()
                        continue
                    if ch.lower() == b's':
                        self._handle_stop_key()
                        continue
            except Exception:
                pass
            time.sleep(0.05)

    def start_all_bots(self):
        total = self.botamount
        rate_str = self.max_bots_per_second if self.max_bots_per_second > 0 else 'unlimited'
        print(f"\nStarting {total} bots (rate limit: {rate_str} per second)...")
        print("-" * 40)
        print("Press 's' at any time to stop adding bots and switch the bots in the game to answer mode.")
        print("Press 's' a second time to disconnect all bots and exit.\n")

        # Background listener for the stop key
        listener = threading.Thread(target=self._listen_for_stop, daemon=True)
        listener.start()

        interval = 1.0 / self.max_bots_per_second if self.max_bots_per_second > 0 else 0.0
        self._launch_start_time = time.time()

        try:
            for i in range(total):
                # Check the phase and launch the thread under the same lock
                # the stop key takes, so no bot can be launched after the
                # user pressed 's'.
                with self._phase_lock:
                    if self._phase != self.PHASE_ADDING:
                        break
                    if self.custom_user == "":
                        username = 'xeny' + self.randName(6)
                    else:
                        username = self.custom_user + self.randName(6)

                    t = threading.Thread(
                        target=self._run_bot_thread,
                        args=(username,),
                        daemon=True,
                    )
                    t.start()
                    self._threads.append(t)

                # Space out launches, but don't sit out another full interval
                # after the final bot: answer mode should start right away
                # once the requested amount has been launched.
                if interval > 0 and i < total - 1:
                    # Wakes up immediately when adding is stopped.
                    self._adding_done.wait(interval)

            # Reaching the requested bot count also ends the adding phase:
            # every bot that is in the game (or still joining) answers from
            # now on.  This is a no-op if the user already pressed 's'.
            self._begin_answering("launched")

            # Wait until the second 's' (or Ctrl+C).
            while not self._stop_event.is_set():
                self._stop_event.wait(0.25)

        except KeyboardInterrupt:
            print("\n\nCtrl+C detected. Shutting down...")
            self._stop_event.set()
            self._adding_done.set()
            with self._phase_lock:
                self._phase = self.PHASE_STOPPED

        # Give bots a moment to disconnect cleanly
        deadline = time.time() + self.SHUTDOWN_GRACE
        for t in self._threads:
            remaining = deadline - time.time()
            if remaining <= 0:
                break
            t.join(timeout=remaining)

        self._print_progress(force=True)
        print()
        print(
            f"All bots stopped. Final count - "
            f"Joined: {self.successful_joins} | Failed: {self.failed_joins} | "
            f"Answers sent: {self.answers_sent} | Answer errors: {self.answer_failures}"
        )
        if self._consecutive_failures >= 25:
            print(
                "Tip: The failure spike at the end usually means Kahoot's "
                "per-IP connection limit kicked in. Try fewer bots, or wait "
                "a minute and retry."
            )


if __name__ == '__main__':
    Client = KahootSpammer()
    print(f"\nGame PIN: {Client.gamepin}")
    print(f"Bots: {Client.botamount}")
    print(
        f"Max bots per second: "
        f"{Client.max_bots_per_second if Client.max_bots_per_second > 0 else 'unlimited'}"
    )
    print(f"Username prefix: {'xeny' if Client.custom_user == '' else Client.custom_user}")
    print("\nConfirm? (y/n): ", end="")
    if input().lower() != 'y':
        print("Cancelled.")
        exit()

    try:
        Client.start_all_bots()
    except KeyboardInterrupt:
        print("\nExiting.")

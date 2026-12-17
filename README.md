# KahootTools

A Kahoot bot tool for testing your own Kahoot games: join many bots with configurable rate limits and usernames, then let them all answer every question with a random answer. Built with Python and asyncio.

## Features

* **Configurable join rate** – Set the maximum number of bots joining per second (0 for unlimited).
* **Custom usernames** – Provide a prefix (up to 5 chars) or leave blank for the default `xeny`.
* **Random answering** – Each bot in answer mode picks a random answer for every question.
* **Two-stage stop, built for testing** – Press `S` while bots are being added to stop adding and switch every bot already in the game into answer mode. Press `S` again to disconnect all bots and exit.
* **Automatic answer mode at the bot limit** – If the requested number of bots is reached first, the tool switches to answer mode by itself; the next `S` press then exits.
* **No lost answers** – If answer mode is switched on while a question is already running, bots that are still in time answer that question too. An answer that fails is counted and never breaks the bot's connection.
* **Clear statistics** – Joined, failed, in-game, answers sent and answer errors are shown while running and in the final summary.
* **Join feedback** – Successful joins are taken from Kahoot's actual login response, so the counters reflect bots that really made it into the game. Join attempts that receive no response time out after 45 seconds instead of staying pending forever.

## Requirements

* Python 3.10 or higher (tested with 3.13)
* `kahoot` library, version 1.1.0 (pinned in `requirements.txt`; install via `pip install -r requirements.txt`)

## Installation

1. Clone the repository:

```bash
   git clone https://github.com/Python11235/KahootTools.git
   cd KahootTools
   ```

2. Install dependencies:

```bash
   pip install -r requirements.txt
   ```

3. Run the bot tool:

```bash
   python main.py
   ```

## Usage

When you run `python main.py`, you'll be prompted for:

* **PIN**: The game PIN from your Kahoot game
* **Amount of bots**: How many bots to add (max 2000 recommended)
* **Username prefix**: Custom prefix for bot names (up to 5 chars, or leave blank for default)
* **Rate limit**: Maximum bots to join per second (0 for unlimited, default 10)

Confirm the settings and the bots will start joining. Then:

1. **Adding phase** – bots are launched up to the amount you chose, at the configured rate. Bots that joined wait in the game without answering questions.
2. **Answer mode** – turns on automatically when the bot amount has been launched, or immediately when you press `S` while adding. From then on every connected bot answers each question with a random answer. Pressing `S` during adding also stops any further bots from being launched.
3. **Exit** – press `S` once more to disconnect all bots and exit.

On Windows a single `S` key press is enough (no Enter). On other platforms type `s` and press Enter. `Ctrl+C` also shuts everything down immediately.

### How bots answer

For every `questionStart` message a bot in answer mode sends a `RespondPacket` (message id 45) to Kahoot with a random `choice` between `0` and `numberOfChoices - 1` and the question's block index. Each question is answered at most once per bot. Bots that were not yet in answer mode when a question started, but are switched on before its `timeRemaining` runs out, still answer it.

### Reliability notes

* Each bot runs in its own thread with its own asyncio event loop. The `kahoot` library performs a blocking HTTP request while joining, and this isolation keeps one slow join from freezing the other bots.
* Join success is detected from the server's `loginResponse` (and failures from its error field, a locked game status, an exception, a closed connection or a 45-second timeout). A bot that fails to join is counted as failed and its thread ends.
* Answer errors are counted separately (`Answer errors` in the summary) and do not end the bot's connection.

## Tests

The behaviour is covered by a network-free test suite using a fake Kahoot client:

```bash
python -m unittest discover -s tests -v
```


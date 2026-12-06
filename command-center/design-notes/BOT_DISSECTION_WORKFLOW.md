# Bot Dissection Workflow

The end-to-end process for turning a new compiled bot `.exe` into something operating in the Command Center. Step 1 is scripted (`tools/new_bot.py`); the rest needs a human/AI pass per bot, since it depends on what that specific bot actually does.

## 1. Scaffold + extract (automated)

```
python tools/new_bot.py "New Bot Name" --exe "C:\path\to\NewBot.exe" --category "Payment Sourcing Tasks"
```

This does the mechanical setup only:

- Copies `bots/_template/` → `bots/New Bot Name/`, with `id`/`name`/`category` filled into `bot_manifest.json` and `adapter.py`
- Copies the `.exe` into `bots/New Bot Name/dissection/` and runs `pyinstxtractor.py` against it there (the original `.exe` elsewhere on disk is never touched)
- Prints which extracted top-level `.pyc` files are likely the app's own modules, versus bundled stdlib/deps under `PYZ.pyz_extracted/` — that's where to start reading
- Registers the bot in `bots.json`

If you don't have the `.exe` in hand yet, omit `--exe` and just get the scaffold; run the dissection step manually later with the same script once you do.

## 2. Read the bytecode, reconstruct source

The extracted `.pyc` files are compiled bytecode, not source. Try, in order:

1. **A decompiler first** (`decompyle3`, `pycdc`, etc.) — fast when it works, but these tools often lag behind the newest Python versions and may fail outright on a recent interpreter.
2. **Fall back to manual bytecode reading** when the decompiler can't handle the Python version (this was the case for one of the original bots, built on Python 3.13): disassemble each module with Python's `dis` module and reconstruct readable source by hand, function by function. `recovered_src/dump_instr.py` from the original dissection is a reusable pattern for dumping per-function instructions to text files (`instr_<module>_<function>.txt`) to work through one function at a time instead of the whole module at once.
3. Save the reconstructed `.py` files into `bots/New Bot Name/recovered_src/` (or `source/` once it's clean enough to run). Keep the raw disassembly dumps around alongside it — they're useful scratch notes, but see the `.gitignore` note below before committing.

## 3. Wire it into the Command Center contract

Per `docs/BOT_PLUGIN_CONTRACT.md`:

- Implement `adapter.py`'s `get_info` / `validate` / `start` / `stop` / `status`, reusing the bot's own recovered worker/scrape functions rather than reimplementing them
- Have `start()` spawn real work and push `progress` / `result` / `log` / `done` / `error` events onto the `event_queue` — never block the caller thread
- Fill in `bot_manifest.json`'s real `inputs` (what the Run panel should show — CSV picker, worker count, anything bot-specific) and `outputs` (what file(s) it produces)
- Decide the real `category` now that you understand what the bot does — this determines which Command Center zone it groups under

## 4. Handle secrets and output data

Every scrape/payment bot so far has produced two kinds of sensitive file: a plaintext credential file (`config.txt`/`.env`/etc.) and unmasked output data (card numbers, account numbers, names). Before this bot's files ever sit in the repo:

- Check whether the root `.gitignore`'s existing patterns already cover this bot's credential and output filenames (it has broad ones like `config.txt`, `*Scrape*.csv`, `bots/*/source/runs/`)
- If this bot invents new ad-hoc filenames (it will — every bot so far has), add a bot-specific pattern rather than assuming the existing ones catch it
- Before any commit: `git status` + spot-check the diff for anything that looks like a card number, account number, or password

## 5. Test before wiring into the UI

- Smoke-test the adapter standalone first — instantiate `BotAdapter()`, call `validate()` against a real small test CSV, and (if safe to do without hitting production data) a short `start()`/`status()` cycle
- Only then launch `Launch Command Center.bat` and confirm the new bot's node appears in its expected category zone, its drawer opens, and Start Run actually kicks off `adapter.start()`

## Reference

- `docs/BOT_PLUGIN_CONTRACT.md` — the adapter API contract
- `docs/COMMAND_CENTER_SPEC.md` — the hub/UI spec
- `bots/_template/` — what `tools/new_bot.py` copies from

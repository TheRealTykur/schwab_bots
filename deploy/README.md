# Running the bots in a container (Podman or Docker)

The container is **one-shot**: a timer on the host starts it, the bot runs, and
the container exits and is removed. Nothing is running between jobs.

The image holds **code only**. Your credentials, the Schwab token, the bot
config files and the logs all stay on the host and are mounted in, so the image
can be rebuilt or rolled back without touching any of them, and nothing secret
is ever baked into a layer.

```
HOST  ~/schwab-bots/                          CONTAINER
├── schwab.env          (chmod 600)  ─────►   environment variables
├── config/
│   ├── dca_config.py               ─────►   /app/bots/dca/config.py       (read-only)
│   └── balance_config.py           ─────►   /app/bots/balance/config.py   (read-only)
├── data/
│   ├── tokens/         (chmod 700)  ─────►   /data/tokens/   token file (read-write: refreshed in place)
│   └── logs/                        ─────►   /data/logs/     (read-write)
├── tools/                           run on the HOST, never in the container:
│   ├── setup_schwab_auth_token.py     weekly login
│   └── list_accounts.py               find your ACCOUNT_HASH
├── venv/  requirements-runtime.txt  the Python the host tools use
└── systemd/                         your copies of the timer + service files
```

Only `dca` and `balance` exist as container commands. Logging in is deliberately
a host-side job: the container only ever *loads* the token, so a missing or
expired token fails immediately with a clear message instead of trying to open a
login nobody can answer.

## Requirements

- Podman (rootless is fine) **or** Docker on the machine that will run the bots.
- Python 3 on a machine with a browser *or* SSH access, for the weekly login
  tools. This can be the same host or your laptop (the token is just a file).
- systemd (for the timers) or cron.

## 1. Build the image

From the repository root. On a Raspberry Pi, build on the Pi so you get an
arm64 image.

```bash
podman build -t schwab-bots .          # Docker: docker build -t schwab-bots .

# optional: run the unit tests inside the image's toolchain
podman build --target test .
```

## 2. Create the host layout

```bash
mkdir -p ~/schwab-bots/{config,tools,systemd,data/tokens,data/logs}
chmod 700 ~/schwab-bots/data/tokens

cp deploy/schwab.env.example   ~/schwab-bots/schwab.env
chmod 600 ~/schwab-bots/schwab.env
cp deploy/config/*.py          ~/schwab-bots/config/
cp deploy/tools/*.py           ~/schwab-bots/tools/
cp deploy/systemd/*            ~/schwab-bots/systemd/
cp requirements-runtime.txt    ~/schwab-bots/

# Python for the host tools: the SAME pinned schwab-py the image uses
python3 -m venv ~/schwab-bots/venv
~/schwab-bots/venv/bin/pip install -r ~/schwab-bots/requirements-runtime.txt
```

Edit `~/schwab-bots/schwab.env` with your app key and secret (plain
`KEY=VALUE` lines, no `export`, no quotes).

> **Already running schwab-py on the host?** Check `pip show schwab-py`. The
> host tools write the token and the container refreshes it, so both should be
> the same version. `requirements-runtime.txt` pins an exact version on purpose:
> schwab-py 2.0 will change its interface.

## 3. Log in, then find your account hash

```bash
~/schwab-bots/venv/bin/python ~/schwab-bots/tools/setup_schwab_auth_token.py
```

Over SSH, or on a machine with no browser, add `--manual`: it prints a URL,
you open it on **any** device, log in, and paste the final URL back into the
terminal. (That final page will show an error; that is expected. Copy the URL
from the address bar.)

Your existing token is replaced only after the new login has worked, so an
abandoned login never leaves you without one.

```bash
~/schwab-bots/venv/bin/python ~/schwab-bots/tools/list_accounts.py
```

Paste the right `ACCOUNT_HASH` into `~/schwab-bots/config/dca_config.py` and/or
`balance_config.py`, and set `SYMBOL` / `TARGETS`. **Leave `DRY_RUN = True`.**

## 4. Dry-run it by hand

```bash
podman run --rm --userns=keep-id --user "$(id -u):$(id -g)" \
  --env-file ~/schwab-bots/schwab.env \
  -v ~/schwab-bots/config/dca_config.py:/app/bots/dca/config.py:ro \
  -v ~/schwab-bots/data/tokens:/data/tokens \
  -v ~/schwab-bots/data/logs:/data/logs \
  schwab-bots dca
```

(Docker: use `docker run` and drop `--userns=keep-id`.)

What success looks like, with the market open:

- `=== Run start <date> (DRY_RUN=True) ===`
- the current price of your symbol
- `[DRY RUN] Would place market order for <n> shares of <symbol>`
- `=== Run complete ===`, exit code `0`, and the same lines in
  `~/schwab-bots/data/logs/dca_bot.log`

No order is placed. Check `echo $?` right after. If it prints anything else,
see Troubleshooting below. Do the same for `balance` if you use it.

## 5. Schedule it

systemd user units (rootless Podman). The templates run the DCA bot at 09:35 and
the rebalance bot at 10:00, weekdays, New York time. Adjust the times in the
`.timer` files. Keep the two well apart: they share one token file, so their
containers must never run at the same moment.

Each bot has a pair of files: `schwab-dca.service` + `schwab-dca.timer`, and
`schwab-balance.service` + `schwab-balance.timer`. systemd reads them from
`~/.config/systemd/user/`:

```bash
mkdir -p ~/.config/systemd/user
cp ~/schwab-bots/systemd/schwab-*.service ~/schwab-bots/systemd/schwab-*.timer \
   ~/.config/systemd/user/
systemctl --user daemon-reload

systemctl --user enable --now schwab-dca.timer
systemctl --user enable --now schwab-balance.timer     # only if you use it

loginctl enable-linger "$USER"      # lets the timers fire while you're logged out
systemctl --user list-timers        # shows the next run of each
```

Try one run through systemd before trusting the clock:

```bash
systemctl --user start schwab-dca.service
journalctl --user -u schwab-dca.service -n 40
```

A missed run (machine off at 09:35) is **not** made up later: a buy at a
surprise hour is worse than no buy. Set `Persistent=true` in the timer if you
would rather have catch-up runs.

**Docker + cron instead:** see `cron.docker.example`.

## 6. The weekly login

Schwab tokens last 7 days and cannot be extended, so repeat step 3 (the
`setup_schwab_auth_token.py` line) about once a week. The script prints when the
new token expires. No restart is needed: the next scheduled run picks up the
new file.

## 7. Going live

Edit `DRY_RUN = False` in `~/schwab-bots/config/dca_config.py` (or
`balance_config.py`). That is the whole change: no rebuild. Set it back to
`True` to stop placing orders.

## 8. Updating the code

Pull the new code, then rebuild (`podman build -t schwab-bots .`). Your config,
token and logs are untouched, and the units use `schwab-bots:latest`, so the next
run uses the new image. If a new version adds a setting to a bot's config, compare
your host config file with the one in `deploy/config/` (the tests check that the
template always matches the bots).

## Troubleshooting

| What you see | What to do |
|---|---|
| `Permission denied` on `/data/tokens` or `/data/logs` | The container must run as **you**: keep `--userns=keep-id --user ...` (Podman) or `--user "$(id -u):$(id -g)"` (Docker), and make sure `~/schwab-bots/data` is owned by your user. On an SELinux host (Fedora, RHEL) add `:Z` to the three `-v` mounts. |
| `No Schwab token found at /data/tokens/...` | Run the login (step 3) and check the `data/tokens` mount path. |
| `Schwab rejected the stored token. It has most likely expired` | Run the login (step 3) again. |
| `Read-only file system` | Remove `--read-only --tmpfs /tmp` from the unit; it is optional hardening. |
| Container will not start after a flag change | The `--cap-drop=all` / `--security-opt` flags are also optional hardening; remove them one at a time. |
| Timer never fires | `systemctl --user list-timers`; run `loginctl enable-linger "$USER"`; read `journalctl --user -u schwab-dca.service`. |
| `SCHWAB_API_KEY / SCHWAB_APP_SECRET are not set` | Check `schwab.env` has plain `KEY=VALUE` lines (no `export`, no quotes) and is passed with `--env-file`. |

## Not changed by containerizing

The bots' trading logic is untouched, and market holidays are still not
handled: on a holiday a run may log an error or act on a stale quote. The
container needs no published ports; it only makes outbound HTTPS calls to
Schwab.

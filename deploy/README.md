# Running the bots in a container (Podman or Docker)

The container is **one-shot**: a timer on the host starts it, the bot runs, and
the container exits and is removed. Nothing is running between jobs.

The image holds **code only**. Your credentials, the Schwab token, your own
`bots/*/config.py` files and the logs stay on the host and are mounted in, so
the image can be rebuilt or rolled back without touching any of them, and
nothing personal is ever baked into a layer.

There is **one copy of everything**: the repo. Your settings live where they
always have, in `bots/<bot>/config.py` (a gitignored copy of
`config.py.example`), and the weekly login is the same
`python3 -m config.setup_schwab_auth_token` command.

```
HOST  ~/schwab-bots/                              CONTAINER
├── repo/                  (this git clone)
│   └── bots/
│       ├── dca/config.py       YOUR settings ──►  /app/bots/dca/config.py       (read-only)
│       └── balance/config.py   YOUR settings ──►  /app/bots/balance/config.py   (read-only)
├── schwab.env             (chmod 600)  ────────►  environment variables
├── data/
│   ├── tokens/            (chmod 700)  ────────►  /data/tokens/  token (read-write: refreshed in place)
│   └── logs/                           ────────►  /data/logs/    (read-write)
└── systemd/               your copies of the timer + service files (optional)
```

Only `dca` and `balance` exist as container commands. Logging in is
deliberately a host-side job: the container only ever *loads* the token, so a
missing or expired token fails immediately with a clear message instead of
trying to open a login nobody can answer.

## Requirements

- Podman (rootless is fine) **or** Docker on the machine that will run the bots.
- Python 3 on a machine with a browser *or* SSH access, for the weekly login.
  This can be the same host or your laptop (the token is just a file).
- systemd (for the timers) or cron.

## 1. Build the image

From the repository root. On a Raspberry Pi, build on the Pi so you get an
arm64 image.

```bash
podman build -t schwab-bots .          # Docker: docker build -t schwab-bots .

# optional: run the unit tests inside the image's toolchain
podman build --target test .
```

The real `bots/*/config.py` files are excluded from the build (`.dockerignore`),
so your settings never end up in an image layer.

## 2. Create the folders and your settings

```bash
mkdir -p ~/schwab-bots/data/{tokens,logs} ~/schwab-bots/systemd
chmod 700 ~/schwab-bots/data/tokens

git clone <your repo url> ~/schwab-bots/repo      # or move / symlink the clone you already have there
cd ~/schwab-bots/repo

cp bots/dca/config.py.example     bots/dca/config.py
cp bots/balance/config.py.example bots/balance/config.py
cp deploy/schwab.env.example      ~/schwab-bots/schwab.env
chmod 600 ~/schwab-bots/schwab.env
cp deploy/systemd/*               ~/schwab-bots/systemd/
```

`bots/*/config.py` is gitignored, so your real `ACCOUNT_HASH` and settings can
never be committed by accident. (If your repo already tracks an old
`config.py`, untrack it once and keep your local copy:
`git rm --cached bots/dca/config.py bots/balance/config.py`.)

Edit `~/schwab-bots/schwab.env` with your app key and secret (plain `KEY=VALUE`
lines, no `export`, no quotes).

For the host-side login you need Python with the **same pinned `schwab-py` the
image uses**. Create the virtual environment on a local disk, not on a network
share (symlinks and executables are unreliable there):

```bash
python3 -m venv ~/schwab-venv
~/schwab-venv/bin/pip install -r ~/schwab-bots/repo/requirements-runtime.txt
```

> **Already running schwab-py on the host?** Check `pip show schwab-py`. The
> login script writes the token and the container refreshes it, so both should be
> the same version. `requirements-runtime.txt` pins an exact version on purpose:
> schwab-py 2.0 will change its interface.

## 3. Log in, then find your account hash

```bash
cd ~/schwab-bots/repo
set -a; . ~/schwab-bots/schwab.env; set +a                 # key, secret, callback URL
export SCHWAB_TOKEN_PATH=~/schwab-bots/data/tokens/schwab_token.json

~/schwab-venv/bin/python -m config.setup_schwab_auth_token
~/schwab-venv/bin/python -m config.list_accounts
```

Over SSH, or on a machine with no browser, add `--manual` to the first command:
it prints a URL, you open it on **any** device, log in, and paste the final URL
back into the terminal. (That final page shows an error; that is expected. Copy
the URL from the address bar.)

Your existing token is replaced only after the new login has worked, so an
abandoned login never leaves you without one. Paste the right `ACCOUNT_HASH`
into `bots/dca/config.py` and/or `bots/balance/config.py`, and set `SYMBOL` /
`TARGETS`. **Leave `DRY_RUN = True`.**

## 4. Dry-run it by hand

```bash
podman run --rm --userns=keep-id --user "$(id -u):$(id -g)" \
  --env-file ~/schwab-bots/schwab.env \
  -v ~/schwab-bots/repo/bots/dca/config.py:/app/bots/dca/config.py:ro \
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

No order is placed. Check `echo $?` right after. If it prints anything else, see
Troubleshooting below. Do the same for `balance` if you use it.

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

### UGREEN NAS (UGOS)

UGOS runs **Docker, not Podman**, and has **no task scheduler** for your own
jobs: `crontab -e` is refused for normal users. One third-party write-up of a
UGOS Pro 1.20 box found that a file in `/etc/cron.d`, created once with `sudo`,
works. This has not been run on a UGOS device by the author of these files, so
treat the steps as a starting point.

1. Put the folders under a NAS volume, e.g. `/volume1/docker/schwab-bots/`
   (same layout as above), build the image there with `sudo docker build -t
   schwab-bots .`, and create the data folders as **your own user**, not root.
2. Copy `deploy/ugos/run-bot.sh` into `/volume1/docker/schwab-bots/` and
   `chmod +x` it. It runs a bot as a throwaway container as the owner of
   `data/tokens`, refuses to run as root, and refuses to run if
   `repo/bots/<bot>/config.py` is missing.
3. Dry-run it: `/volume1/docker/schwab-bots/run-bot.sh dca`, then `echo $?`.
4. Schedule it (times are the NAS's local clock, so use New York time if the NAS
   is set to Eastern, or convert):
   ```bash
   sudo tee /etc/cron.d/schwab-bots >/dev/null <<'CRON'
   PATH=/usr/local/bin:/usr/bin:/bin
   35 9 * * 1-5 root /volume1/docker/schwab-bots/run-bot.sh dca >> /volume1/docker/schwab-bots/data/logs/cron.log 2>&1
   CRON
   ```
   Cron starts the container as root, but the container itself runs as your user.
5. After a UGOS firmware update, check that `/etc/cron.d/schwab-bots` still
   exists. UGOS has no mail, so a failed run is only visible in `cron.log`.

## 6. The weekly login

Schwab tokens last 7 days and cannot be extended, so repeat the two login lines
from step 3 about once a week (the `set -a ...` and `export SCHWAB_TOKEN_PATH=...`
lines too if it is a new terminal). The script prints when the new token
expires. No restart is needed: the next scheduled run picks up the new file.
If the token lives on a different machine from the one you logged in on, copy
`schwab_token.json` into `~/schwab-bots/data/tokens/` (on a NAS, also fix its
owner so the container can refresh it).

## 7. Going live

Edit `DRY_RUN = False` in `~/schwab-bots/repo/bots/dca/config.py` (or the
balance one). That is the whole change: no rebuild. Set it back to `True` to
stop placing orders.

## 8. Updating the code

`git pull` in the clone, then rebuild (`podman build -t schwab-bots .`). Your
`config.py` files, token and logs are untouched, and the units use
`schwab-bots:latest`, so the next run uses the new image. If a new version adds a
setting, compare your `config.py` with the updated `config.py.example`.

## Troubleshooting

| What you see | What to do |
|---|---|
| `No config found for the dca bot` | Copy `bots/dca/config.py.example` to `bots/dca/config.py` in the clone and check the mount path in the unit. |
| `Cannot write the dca bot's log file ...` | Your `config.py` is older than `config.py.example` and lacks the `SCHWAB_LOG_DIR` line in `LOG_PATH`. Copy the `LOG_PATH` lines from the template (or re-copy the template and re-enter your settings), and check `data/logs` is writable by your user. |
| `Permission denied` on `/data/tokens` or `/data/logs` | The container must run as **you**: keep `--userns=keep-id --user ...` (Podman) or `--user "$(id -u):$(id -g)"` (Docker), and make sure `~/schwab-bots/data` is owned by your user. On an SELinux host (Fedora, RHEL) add `:Z` to the three `-v` mounts. |
| `No Schwab token found at /data/tokens/...` | Run the login (step 3) and check the `data/tokens` mount path. |
| `Schwab rejected the stored token. It has most likely expired` | Run the login (step 3) again. |
| `Read-only file system` | Remove `--read-only --tmpfs /tmp` from the unit; it is optional hardening. |
| Container will not start after a flag change | The `--cap-drop=all` / `--security-opt` flags are also optional hardening; remove them one at a time. |
| Timer never fires | `systemctl --user list-timers`; run `loginctl enable-linger "$USER"`; read `journalctl --user -u schwab-dca.service`. |
| `SCHWAB_API_KEY / SCHWAB_APP_SECRET are not set` | Check `schwab.env` has plain `KEY=VALUE` lines (no `export`, no quotes), is passed with `--env-file`, and is loaded in your shell for the login (`set -a; . ~/schwab-bots/schwab.env; set +a`). |

## Not changed by containerizing

The bots' trading logic is untouched, and market holidays are still not
handled: on a holiday a run may log an error or act on a stale quote. The
container needs no published ports; it only makes outbound HTTPS calls to
Schwab.

# morning-tickets

A Python 3.12+ one-shot app for a Linux Beelink. It prints a Spanish morning agenda plus one separate, nominally square slip per incomplete Google task due today. It uses Open-Meteo, read-only Google APIs, and native ESC/POS text with monochrome icons and rounded black cards for all-day events. It prints over TCP to the Unnion TP85 Cube (`192.168.1.114:9100`, 80 mm). Intermediate slips use the verified partial cut `1D 56 01`. The final slip uses full cut `1D 56 00` followed by a short feed to leave the roll protruding.

## Try it offline

From the checkout on your Mac or Beelink (use a Python 3.12+ executable):

```sh
python3.12 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/morning-tickets sample
.venv/bin/python -m unittest discover -s tests -v
```

By default, `sample` only previews the tickets and makes no network requests. The tests use a mock printer. To test the real printer at `192.168.1.114:9100`, run:

```sh
.venv/bin/morning-tickets sample --print
```

This sends three sample tickets: an agenda with four entries and two task slips. The first two tickets get partial cuts; the third gets a full cut and a short paper advance. The sample doesn't use Google, check the daily printing window, or read or write print history. Add `--config /path/to/config.toml` to use your printer settings. Omit `--print` for a text preview with icon placeholders. Card styling, font size, and paper length are only reflected in the physical print. Avoid running the sample during a scheduled print. If a send fails, check the physical output before running it again: each invocation starts the sample from the beginning.

## Configure Google and authorize on your Mac

1. In a Google Cloud project, enable **Google Calendar API** and **Google Tasks API** in the API Library.
2. In Google Auth Platform, configure Branding and Audience. For an External app in **Testing**, add your Google account under **Test users**. In Data Access, add `https://www.googleapis.com/auth/calendar.events.readonly` and `https://www.googleapis.com/auth/tasks.readonly`.
3. Under Clients, create an OAuth client of type **Desktop app**. Download the client JSON into a private directory outside the repo. Run `authorize` on the Mac with a browser and sign in as the account whose tickets you want:

   ```sh
   install -d -m 0700 "$HOME/.config/morning-tickets"
   # Move the downloaded JSON to ~/.config/morning-tickets/client_secret.json
   chmod 600 "$HOME/.config/morning-tickets/client_secret.json"
   .venv/bin/morning-tickets authorize \
     --client-secret "$HOME/.config/morning-tickets/client_secret.json" \
     --output "$HOME/.config/morning-tickets/authorized-user.json"
   ```

   The callback listens only on `127.0.0.1` on an ephemeral port. No web server or browser is needed on the Beelink. Keep both JSON files private; transfer **only** `authorized-user.json` to the Beelink via SSH/SCP. The app automatically refreshes access tokens and atomically updates that file, so its parent directory must be writable by the service user.

4. **Testing mode expires refresh tokens after seven days** for these scopes. Automatic access-token refresh does not prevent that expiry. For unattended use, consider publishing the External app to **In production** (follow any Google verification or account requirements) or using an eligible Workspace **Internal** app. Reauthorize after changing publishing status or whenever the grant expires or is revoked, then replace the Beelink copy. Stop the service before replacing the token so an in-flight refresh does not overwrite the new file.

## Configure and install on the Beelink

Install Python 3.12+ with `venv` support and OS timezone data (`tzdata`). From a copy of this checkout on the Beelink:

```sh
sudo useradd --system --user-group --no-create-home \
  --home-dir /var/lib/morning-tickets --shell /usr/sbin/nologin morning-tickets
sudo install -d -m 0755 /opt/morning-tickets
sudo cp -R morning_tickets pyproject.toml README.md /opt/morning-tickets/
sudo python3.12 -m venv /opt/morning-tickets/.venv
sudo /opt/morning-tickets/.venv/bin/pip install /opt/morning-tickets
sudo install -d -m 0750 -o root -g morning-tickets /etc/morning-tickets
sudo install -m 0640 -o root -g morning-tickets config.example.toml /etc/morning-tickets/config.toml
sudo install -d -m 0700 -o morning-tickets -g morning-tickets /var/lib/morning-tickets
sudoedit /etc/morning-tickets/config.toml
```

- Enter your city label, numeric latitude and longitude, and IANA timezone. No city is inferred and the label is not printed. Relative file paths are relative to the config file; the supplied Linux paths keep writable files under the systemd `StateDirectory`.
- The default Calendar selection is `["primary"]`. To select others, get each **Calendar ID** from Google Calendar → Settings → the calendar → **Integrate calendar**. For Tasks, an empty `task_list_ids` discovers all lists; to select just a few, use their IDs from [`tasklists.list`](https://developers.google.com/workspace/tasks/reference/rest/v1/tasklists/list) (you can use the API Explorer with the read-only scope). These are IDs, not display names.
- Recurring events are expanded by Google. All-day event end dates are exclusive. Timed events are shown in the configured timezone, with overnight portions limited to today's `00:00`–`24:00`. Google Tasks due dates are used as written, not timezone-converted. Completed, overdue, undated and future tasks are not printed.
- `columns` is the native text width. `code_page` is the printer's numeric `ESC t` selector; `encoding` is the corresponding Python codec. The example starts with 48 columns and CP858 (`19` on many printers; verify the TP85's table). If accents look wrong, check that **both** settings match the hardware (e.g. CP850 is commonly selector `2`). Supported codecs: `cp437`, `cp850`, `cp852`, `cp858`, `cp860`, `cp863`, `cp865`, `cp1252`, `iso8859-1`. Characters outside the chosen encoding become `?` in both preview and print. Raw port 9100 is unauthenticated; keep it on your trusted LAN.
- `task_ticket_dots` defaults to `640` (roughly 80 mm at 203 dpi). The circled check mark, title, and optional Google Tasks description are centered as a group. Descriptions print in smaller text below the title. Long titles and descriptions extend the slip instead of clipping. `task_cutter_offset_dots` compensates for the distance between the printhead and blade (default `96`, an estimate). If a test slip has more blank space above than below the group, increase the offset by about 4 dots per mm of difference; if it has less, decrease it.
- `feed_lines` controls the advance before each cut and `post_cut_feed_lines` controls the advance after the final full cut. Use the sample to verify the raster icons and cards (`GS v 0`), compact Font B, and full cut on your hardware.

On the Mac, replace `beelink` with your SSH host (or `user@host`):

```sh
ssh beelink 'install -d -m 0700 ~/.morning-tickets-transfer'
scp -p "$HOME/.config/morning-tickets/authorized-user.json" beelink:.morning-tickets-transfer/
```

On the Beelink, install and remove the staging copy:

```sh
sudo install -m 0600 -o morning-tickets -g morning-tickets \
  "$HOME/.morning-tickets-transfer/authorized-user.json" /var/lib/morning-tickets/authorized-user.json
rm "$HOME/.morning-tickets-transfer/authorized-user.json"
sudo -u morning-tickets /opt/morning-tickets/.venv/bin/morning-tickets run \
  --config /etc/morning-tickets/config.toml --dry-run
```

Dry-run uses live data and may refresh credentials. It shows **all** tickets regardless of prior sends, never connects to the printer, and never opens the SQLite history. If either Google fetch fails, the app exits nonzero without printing anything. If only the weather fetch fails, the agenda says **Pronóstico no disponible**.

## Schedule with systemd

The supplied timer uses the host's timezone. **Match it to `[location].timezone`**: check with `timedatectl`, then, if acceptable for the whole Beelink, set it with `sudo timedatectl set-timezone Area/City` (replace `Area/City` with your actual zone). Alternatively keep the host timezone and create `/etc/systemd/system/morning-tickets.timer.d/timezone.conf` with:

```ini
[Timer]
OnCalendar=
OnCalendar=*-*-* 08:00:00 Area/City
```

Replace `Area/City` and verify the expression with `systemd-analyze calendar '*-*-* 08:00:00 Area/City'`. Install and enable only when you're ready for live printing; a persistent timer can run immediately to catch up:

```sh
sudo install -m 0644 systemd/morning-tickets.service systemd/morning-tickets.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now morning-tickets.timer
systemctl list-timers morning-tickets.timer
sudo journalctl -u morning-tickets.service -n 100 --no-pager
```

The timer is persistent; scheduled runs print **today's** batch only from 08:00 until the configured local cutoff (exclusive, noon by default). A missed run before 08:00 or after cutoff is skipped, and nothing backfills yesterday. The app checks the window again before each send. For a manual retry during the window, use `sudo systemctl start morning-tickets.service`. There are no automatic service restarts.

### Manually print at any hour

On your Mac, run this from the checkout with your Mac-local config:

```sh
.venv/bin/morning-tickets run --config config.toml --ignore-window
```

This bypasses the time window and intentionally reprints tickets already sent when you rerun it. It still uses today's date in your configured timezone, stops if the local date changes mid-run, and does not resend tickets with an ambiguous send. It does not change the timer. The Mac and Beelink have separate print histories.

## Print history and recovery

The SQLite database and its sibling `.lock` file belong in private local storage. Keep the database between runs, and don't delete the lock file while the app could be running. The key is local date plus `morning` or an identity derived from the task list ID and task ID. Scheduled runs and plain `run` skip tickets already sent. Manual `run --ignore-window` can deliberately reprint them. The app serializes senders and commits `sending` before writing printer bytes. The full cut is assigned to the last ticket selected for printing. If a batch stops early, no extra cut command is sent on its own.

| State | Meaning |
| --- | --- |
| `ready` | Not attempted, or the TCP connection failed before any write. A rerun can try again if the ticket is still in today's batch and the window is open or manually bypassed. |
| `sent` | TCP `sendall` returned and the app saved that result. This does **not** prove a physical print or cut. |
| `sending` | An active or interrupted send. If a process died, the next live run or acknowledgement converts this to `review`. Treat it as ambiguous. |
| `review` | Send failed or was interrupted after the durable `sending` marker. No automatic resend; it blocks further printing for that date until acknowledged. |
| `acknowledged` | You inspected the printer and closed the review. This ticket still won't be reprinted. |

Inspect history (it includes task titles; don't paste it into public logs), then check the physical output and clear any partial slip before resuming. A missing slip alone does not prove no bytes were sent. Acknowledge the ambiguous ticket using the date and exact `identity` from the output:

```sh
# On the Beelink; replace the date and identity below with the affected ticket.
sudo -u morning-tickets /opt/morning-tickets/.venv/bin/morning-tickets \
  history --config /etc/morning-tickets/config.toml
sudo -u morning-tickets /opt/morning-tickets/.venv/bin/morning-tickets \
  acknowledge --config /etc/morning-tickets/config.toml --date YYYY-MM-DD --ticket IDENTITY
sudo systemctl start morning-tickets.service  # only sends within the configured window
```

Don't commit the real config, OAuth files, or print history. `.gitignore` covers the default names; keep secrets outside the checkout even if you rename them.

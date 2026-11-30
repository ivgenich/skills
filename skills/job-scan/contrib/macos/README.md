# Run job-scan from launchd on a Mac

The supported way to schedule job-scan is a cloud scheduled task ([docs/cloud.md](../../docs/cloud.md)):
it runs while your laptop is closed and needs nothing installed locally. This folder is for people
who would rather run the scan on their own Mac.

A local run needs the Mac awake (or waking) at the scheduled time, Claude Code signed in to the
claude.ai account that has the Gmail connector, and the skill installed for that user.

## Which copy of the skill to schedule

launchd starts `scripts/run.sh` from the path written into the plist, so that path must never
change. Schedule a **personal-skill copy** at `$HOME/.claude/skills/job-scan` (the README's
"As a personal skill" install), which stays where it is until you replace it yourself.

The plugin install (`/plugin install job-scan@ivgenich-skills`) is fine for running job-scan by
hand, but it lives in a versioned cache folder (`plugins/cache/<marketplace>/job-scan/<version>`
under your Claude Code config folder) that every `/plugin update` swaps for a new one. A plist
pointed there stops at the next update. If you schedule the plugin copy anyway, render and load
the plist again after every update, with `__SKILL_DIR__` set to the new version's folder. You can
keep both: the plugin for interactive use and a personal copy for the schedule. With both
installed, plain `/job-scan` runs the personal copy.

## Render the template

`job-scan.plist.template` has six placeholders:

| Placeholder | Put in | Example |
|---|---|---|
| `__LABEL__` | a reverse-DNS label of your own | `com.example.job-scan` |
| `__SKILL_DIR__` | the personal-skill folder (the one holding `SKILL.md`; see above) | `$HOME/.claude/skills/job-scan` |
| `__CONFIG_DIR__` | your config folder (`JOBSCAN_CONFIG_DIR`, see docs/CONFIG.md) | `$HOME/.config/job-scan` |
| `__STATE_DIR__` | your state folder (`JOBSCAN_STATE_DIR`) | `$HOME/.local/state/job-scan` |
| `__HOUR__`, `__MINUTE__` | the local time to run | `7`, `37` |

launchd does not expand `$HOME` or `~`, so write absolute paths. Then edit the five `Weekday`
entries to your work week (0 = Sunday … 6 = Saturday).

`run.sh run` checks profile.json before it starts a scan, so the plist has to agree with it:

- the `Weekday` entries must be days in `work_week` (default Monday-Friday);
- `__HOUR__:__MINUTE__` must be at or after `schedule_time` (default `07:30`) and before 14:00.

run.sh reads the day and time in profile.json `tz`, while launchd fires in the Mac's own time
zone; if the two differ, convert. A fire outside that window, including a slot missed while
asleep that fires at a wake after 14:00, starts nothing: it only writes a `skip:` line to
`logs/run-*.log` in your state folder. No `MISSED` file, no notification.

```bash
LABEL=com.example.job-scan
sed -e "s#__LABEL__#$LABEL#" \
    -e "s#__SKILL_DIR__#$HOME/.claude/skills/job-scan#" \
    -e "s#__CONFIG_DIR__#$HOME/.config/job-scan#" \
    -e "s#__STATE_DIR__#$HOME/.local/state/job-scan#" \
    -e "s#__HOUR__#7#" -e "s#__MINUTE__#37#" \
    job-scan.plist.template > "$HOME/Library/LaunchAgents/$LABEL.plist"
mkdir -p "$HOME/.local/state/job-scan/logs"
plutil -lint "$HOME/Library/LaunchAgents/$LABEL.plist"
```

## Load, check, remove

```bash
launchctl bootstrap "gui/$(id -u)" "$HOME/Library/LaunchAgents/$LABEL.plist"   # load
launchctl print "gui/$(id -u)/$LABEL" | grep -E 'state|last exit code'          # check
launchctl kickstart "gui/$(id -u)/$LABEL"                                      # run once now
launchctl bootout "gui/$(id -u)/$LABEL"                                        # unload
rm "$HOME/Library/LaunchAgents/$LABEL.plist"                                   # remove
```

## Never run both schedulers

Run either this LaunchAgent or a cloud scheduled task, never both: two schedulers send two digests
and write two diverging copies of the state. Before you switch to the cloud, unload the agent
(`launchctl bootout …` above) and copy your state into the data repository as docs/cloud.md
describes.

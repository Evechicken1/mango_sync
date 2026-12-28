# ManGO Sync

Move lab data between your PC, ManGO and the scratch drive, without a terminal.

![Upload page](docs/upload.png)

## Install

1. Get the code: open **Code > Download ZIP** on this page and unpack it, or
   `git clone` it. Both can be updated from the app.
2. Double-click **Install.bat**. It offers to install Python if the PC has none.
3. The setup opens. Next time, use the **ManGO Sync** shortcut on your desktop.

Keep the folder where it is: the shortcut points to it.

## First start

The setup asks, in this order:

1. **Your u-number**, and lets you log in through the browser.
2. **What the PC is for** (rig, facecam, analysis, custom). This only fills in suggestions.
3. **Which folder goes where on ManGO.** Browse on both sides.
4. **The scratch drive and where downloads go.** Both optional.
5. **A check** that everything exists.

![Setup](docs/setup.png)

Setting up a second PC the same way? Use **Settings > Save settings for another PC**, then
**Copy the settings of another PC** in its setup.

Off campus, or if the bottom left says *ManGO cannot be reached*: log in at
<https://access.kuleuven.be/> first.

## What each page does

They work separately; use only what you need.

| Page | What it does | Needs ManGO login |
|---|---|---|
| Upload | Sends new files from this PC or the scratch drive and checks each one | yes |
| Download | Gets sessions you tick, or those in an `exp_info` CSV | yes |
| Scratch copy | Copies recording days to the scratch drive | no |
| Clean up | Deletes what is safely on ManGO, from this PC or from scratch | yes |

**Preview** shows what would happen and changes nothing.

**Upload from the scratch drive:** set *From* to *Scratch drive* and tick the folders to
send. `raw_data\<folder>` goes to `raw/<folder>` on ManGO and `preprocessed_data\<folder>`
to `preprocessed/<folder>`, the same places Clean up checks. Nothing is ticked at first,
because the scratch drive is shared: use **Preview** to see what would be sent.

**Tick many at once** in Clean up: type part of a name or date in the filter and press
*Tick all shown*, or select rows with Shift or Ctrl and press Space. Only sessions that are
safe on ManGO can be ticked.

Make the scratch copy before you clean up: once a session is deleted from this PC, it can
only come from ManGO.

## What you can count on

- **Nothing on ManGO is replaced unless you tick it.** A file that differs is listed with
  both sizes and dates. If you do replace it, the old copy goes to the ManGO trash.
- **Files that do not belong are pointed out.** If a session folder on ManGO has files that
  the same folder on this PC does not have (for example, another animal's files that were
  first saved in the wrong folder), Upload and Preview list them and ask what to do. It shows
  whether ManGO has the same file elsewhere. Nothing is removed unless you tick it and
  confirm. The ticked files are then deleted from ManGO for good, and the session folder is
  compared and uploaded again. A file with no other copy asks you to type DELETE. Sessions that are no longer on this PC are not judged.
- **A half-uploaded file never has the real name.** It is called `….mango-part` until ManGO
  has re-read it and the checksum matches.
- **Connection lost?** The app waits (30 minutes; see Settings) and continues within the
  file. Stopped, crashed or rebooted? Start it and press **Continue**.
- **Deleting checks every file again**, with ManGO re-reading its own copy. If one file of a
  session fails, the whole session stays. This PC's disks use the Recycle Bin. The scratch
  drive has none, so there you type DELETE.
- **Files changed in the last two minutes are skipped**, because they may still be recording.
- **`.phy` folders (phy's cache) are never uploaded.** phy rebuilds them; they are listed
  as *Skipped*. Clean up leaves them on disk.

Checking makes ManGO read every uploaded file back, so a large upload takes somewhat longer.

## Update

Press **Update ManGO Sync** at the bottom left; it reads **Update available** when there is a
new version. Your settings and login stay. Wait until no transfer is running.

## If something goes wrong

| You see | Do this |
|---|---|
| ManGO cannot be reached | Log in at <https://access.kuleuven.be/> |
| Please log in to ManGO | Press *Log in*; a login lasts about a week |
| Some files failed | Press the button again; only those are retried |
| Another transfer is already running | Another window, or another Windows session, is busy |

Details of every run are under **History**. Logs: **Settings > Open the log folder**.

## Command line

For scheduled tasks, after the setup was completed once:

```
.venv\Scripts\mango-sync upload --preview
.venv\Scripts\mango-sync upload
.venv\Scripts\mango-sync upload --from scratch --preview Z:\haesler_scratch\preprocessed_data\kilosort
.venv\Scripts\mango-sync scratch 261101 261102
.venv\Scripts\mango-sync download D:\exp_info.csv --target D:\raw_data
.venv\Scripts\mango-sync check local
```

Deleting is only possible in the window.

## For developers

Design and the rules the code must keep: [docs/design.md](docs/design.md).
Tests: `pip install -e .[test]`, then `pytest` ([tests/README.md](tests/README.md)).
The lab's presets are at the top of `src/mango_sync/core/config.py`.

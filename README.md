# ManGO Sync

Move lab data between your PC, ManGO and the scratch drive, without a terminal.

![Upload page](docs/upload.png)

## Install

1. Get the code: open **Code > Download ZIP** on this page and unpack it, or
   `git clone` it (needed for the Update button).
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
| Download | Gets sessions from ManGO, or copies them from this PC to the scratch drive; tick them one by one, per animal, per day, or from an `exp_info` CSV | from ManGO: yes |
| Clean up | Deletes what is safely on ManGO, from this PC or from scratch | yes |

**Preview** shows what would happen and changes nothing.

**Overview** (Download page) shows what is on ManGO at a glance: a row per day, a column per
animal, and in each cell a mark per file type (green = there, grey = missing). Click a cell, a
day or an animal to tick it; the filter narrows rows and columns. Ephys runs such as
`250123_KK152_1_g0` count for animal KK152 on day 250123. Choose the file types to download
under the overview; the app remembers them.

**Upload from the scratch drive:** set *From* to *Scratch drive* and tick the folders to
send. `raw_data\<folder>` goes to `raw/<folder>` on ManGO and `preprocessed_data\<folder>`
to `preprocessed/<folder>`, the same places Clean up checks. Nothing is ticked at first,
because the scratch drive is shared: use **Preview** to see what would be sent.

**Run on hlsort:** jobs on the scratch drive (upload from it, download to it, clean it up)
can run on the lab's sorting machine instead of this PC. Tick *Run on hlsort*: the data then
goes between the scratch drive and ManGO without passing through this PC, and the job keeps
running when you close the window or the laptop. When you open ManGO Sync again, a bar shows
the jobs running there; *Show* follows one again. The first time, the app sets itself up on
hlsort (`~/mango_sync_app`, Python environment `mango-sync`); after that it copies itself there
whenever this PC has a newer version. It needs SSH access to `hlsort` with a key (no
password prompt), and a ManGO login on hlsort itself.

Make the copy to the scratch drive (Download, *From: This PC*) before you clean up: once a session is deleted from this PC, it can
only come from ManGO.

## What you can count on

- **Nothing on ManGO is replaced unless you tick it.** A file that differs is listed with
  both sizes and dates. If you do replace it, the old copy goes to the ManGO trash.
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

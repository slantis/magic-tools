# Install Magic Tools

A step-by-step guide to install Magic Tools in Revit, turn on automatic updates, and fix
the usual problems. It takes about five minutes. The pictures are screenshots of a real
install.

**In short**, with pyRevit already installed, run these two lines in PowerShell and
restart Revit:

```
pyrevit extend ui magic-tools https://github.com/slantis/magic-tools.git --branch=main
pyrevit configs autoupdate enable
```

## Contents

1. [What you need](#1-what-you-need)
2. [Install pyRevit](#2-install-pyrevit)
3. [Open PowerShell and check pyRevit](#3-open-powershell-and-check-pyrevit)
4. [Install Magic Tools](#4-install-magic-tools)
5. [Turn on automatic updates](#5-turn-on-automatic-updates)
6. [Open Revit](#6-open-revit)
7. [Updates](#7-updates)
8. [Without git: the ZIP](#8-without-git-the-zip)
9. [Common problems](#9-common-problems)

## 1. What you need

- **Revit 2022 or later.**
- **pyRevit**, the free add-in Magic Tools runs on. If the **pyRevit** tab already shows in
  your Revit ribbon, you have it: go to step 3.
- Internet access to `github.com`, for the install and for updates. If your network blocks
  it, use the [ZIP](#8-without-git-the-zip).

You do not need administrator rights for Magic Tools itself: it installs in your own
Windows user folder.

## 2. Install pyRevit

1. Download the latest installer from the
   [pyRevit releases](https://github.com/pyrevitlabs/pyRevit/releases) page (the `.exe`
   under **Assets**).
2. Run it and follow the steps. It adds pyRevit to every installed Revit version and
   installs the `pyrevit` command used below.
3. Close Revit while you install, if it is open.

## 3. Open PowerShell and check pyRevit

1. Press the **Windows** key, type `PowerShell` and open **Windows PowerShell**. A normal
   window is enough; you do not need *Run as administrator*.
2. Type this line and press **Enter**:

   ```
   pyrevit --version
   ```

   You should see the pyRevit version:

   ![PowerShell showing the pyRevit version after running pyrevit --version](readme/install/powershell-version.png)

If PowerShell answers that `pyrevit` *is not recognized*, see
[Common problems](#pyrevit-is-not-recognized).

## 4. Install Magic Tools

In the same PowerShell window, paste this line and press **Enter**:

```
pyrevit extend ui magic-tools https://github.com/slantis/magic-tools.git --branch=main
```

pyRevit downloads Magic Tools from GitHub into
`%APPDATA%\pyRevit\Extensions\magic-tools.extension`. Because it is installed from git,
pyRevit can update it later (step 5).

Run it only once. Updates come through step 5, not by running this line again.

## 5. Turn on automatic updates

Still in PowerShell, paste this line and press **Enter**:

```
pyrevit configs autoupdate enable
```

The install in step 4 does **not** turn on automatic updates by itself; this line does.
From now on, pyRevit checks for a new version of its extensions, Magic Tools included,
every time Revit starts, and installs it.

To check that it is on, run `pyrevit configs autoupdate`. It answers
**Auto Update is Enabled**:

![PowerShell turning on pyRevit automatic updates and confirming Auto Update is Enabled](readme/install/powershell-autoupdate.png)

You can close PowerShell now.

## 6. Open Revit

Start Revit (or, if it was already open, click **Reload** on the **pyRevit** tab). A new
tab called **Magic-tools** appears in the ribbon, with two panels:

- **Tools**: All Magic Tools, the sheet navigation buttons (Next, Parent, Prev.) and the
  selection tools. These are always there.
- **Favorites**: the tools you starred. It starts with five: View Template Manager,
  Goodbye Filter, Rename Families, Inspect Element Graphics and Print Set Manager.

![The Magic-tools tab in Revit: the Tools panel and a Favorites panel with starred tools](readme/install/ribbon-tab.png)

*Above, a Favorites panel where more tools were starred.*

**All Magic Tools** opens a searchable window with all fourteen Favorites tools and a
description of each one. Click the star next to a tool to put it on the Favorites panel,
click it again to take it off. Your stars are saved for your Windows user.

**Usage data.** The first time you click a Magic Tools button, a window asks whether you
want to share usage data (which tool ran, how long it took, whether it worked; never
names of people, files or models). Answer either way: the tools work the same. You can
change it later with **Share usage data** at the bottom of All Magic Tools, and an IT team
can turn it off for a whole office with the `DO_NOT_TRACK=1` environment variable.
Details in [TELEMETRY.md](../TELEMETRY.md).

## 7. Updates

- **With automatic updates on (step 5):** nothing to do. Restart Revit now and then and
  you are on the latest version.
- **Without them:** click **Update** on the **pyRevit** tab, or run
  `pyrevit extensions update --all` in PowerShell, then restart Revit.

What changed in each version is in the [CHANGELOG](../CHANGELOG.md).

## 8. Without git: the ZIP

Use this only if your network blocks GitHub downloads through pyRevit. A ZIP install
**does not update itself**.

1. Download `magic-tools.zip` from the
   [latest release](https://github.com/slantis/magic-tools/releases/latest).
2. Unzip it into `%APPDATA%\pyRevit\Extensions` (paste that path in the File Explorer
   address bar). You should end up with
   `%APPDATA%\pyRevit\Extensions\magic-tools.extension\`.
3. Start Revit, or click **Reload** on the **pyRevit** tab.

To update, delete that folder and repeat with the newer ZIP.

## 9. Common problems

### `pyrevit` is not recognized

PowerShell cannot find the pyRevit command.

- pyRevit is not installed yet: do [step 2](#2-install-pyrevit).
- You opened PowerShell before installing pyRevit: close PowerShell, open a new one and
  try again.

### The Magic-tools tab does not appear

- Restart Revit, or click **Reload** on the **pyRevit** tab.
- Check your Revit version: Magic Tools needs Revit 2022 or later.
- Run `pyrevit extensions` in PowerShell: Magic Tools should be on the list. If it is not,
  repeat [step 4](#4-install-magic-tools).

### Two Magic-tools tabs, or every tool shows twice

pyRevit loads every copy of an extension it finds, so two copies show everything twice.
This happens after installing both with git and with the ZIP, or over an older copy.

1. Run `pyrevit extensions` to see where each copy is installed.
2. Close Revit.
3. Keep one copy (the git one, so it keeps updating) and delete the other folder.
4. Start Revit.

### Automatic updates do not seem to work

- Run `pyrevit configs autoupdate`. If it says *Disabled*, run
  `pyrevit configs autoupdate enable`.
- Updates happen when Revit **starts**: restart Revit.
- A ZIP install never updates itself. Reinstall with git (step 4) to get updates.

### Something else

[Open an issue](https://github.com/slantis/magic-tools/issues/new/choose) with the tool,
what happened, and your Magic Tools, Revit and pyRevit versions.

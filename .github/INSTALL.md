# Install Magic Tools

A step-by-step guide to install Magic Tools in Revit, turn on automatic updates, and fix
the usual problems. It takes about five minutes. Every picture is a screenshot of a real
install.

![Three steps: install pyRevit, run two lines in PowerShell, open Revit and find the Magic-tools tab](readme/install/overview.png)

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
9. [For IT: every computer in the office](#9-for-it-every-computer-in-the-office)
10. [Common problems](#10-common-problems)
11. [Good to know: Replace In-Place and dimensions](#good-to-know-replace-in-place-and-dimensions)
12. [Tell us](#tell-us)

## 1. What you need

- **Revit 2022 or later.**
- **pyRevit**, the free add-in Magic Tools runs on. If the **pyRevit** tab already shows in
  your Revit ribbon, you have it: go to step 3.
- Internet access to `github.com`, for the install and for updates. If your network blocks
  it, use the [ZIP](#8-without-git-the-zip).

You do not need administrator rights for Magic Tools itself: it installs in your own
Windows user folder.

## 2. Install pyRevit

1. Open the [latest pyRevit release](https://github.com/pyrevitlabs/pyRevit/releases/latest).
2. Scroll down past the release notes to **Downloads** and click **pyRevit ... Installer**,
   the one marked *Per-user*. The version number changes with each release; the place on
   the page does not.

   ![The Downloads section of the pyRevit release page, with the per-user pyRevit Installer highlighted](readme/install/pyrevit-download.png)

   The *Admin Installer* below it installs pyRevit for every user of the computer: that one
   is for IT (see [For IT](#9-for-it-every-computer-in-the-office)).
3. Close Revit, run the downloaded `.exe` and follow the steps. It adds pyRevit to every
   installed Revit version.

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

It takes a few seconds and, when it works, prints nothing: PowerShell just shows the
prompt again. pyRevit has downloaded Magic Tools from GitHub into
`%APPDATA%\pyRevit\Extensions\magic-tools.extension`. Because it is installed from git,
pyRevit can update it later (step 5).

Run it only once. Running it again does not update Magic Tools: pyRevit stops with an
error that the folder already exists, and changes nothing. That message is harmless; to
get a newer version see [Updates](#7-updates).

![PowerShell after running the install line a second time: an error that magic-tools.extension already exists](readme/install/powershell-reinstall.png)

## 5. Turn on automatic updates

Still in PowerShell, paste this line and press **Enter**:

```
pyrevit configs autoupdate enable
```

The install in step 4 does **not** turn on automatic updates by itself; this line does.
**Installed Magic Tools before, without this line?** Run just this line once: there is no
need to install again.
From now on, pyRevit checks for a new version of its extensions, Magic Tools included,
every time Revit starts, and installs it.

To check that it is on, run `pyrevit configs autoupdate`. It answers
**Auto Update is Enabled**:

![PowerShell turning on pyRevit automatic updates and confirming Auto Update is Enabled](readme/install/powershell-autoupdate.png)

You can close PowerShell now.

## 6. Open Revit

Start Revit. If it was already open, click **Reload** on the **pyRevit** tab instead:

![The pyRevit tab in Revit, with the Reload button highlighted](readme/install/pyrevit-tab.png)

A new tab called **Magic-tools** appears in the ribbon, with two panels:

- **Tools**: All Magic Tools, the sheet navigation buttons (Next, Parent, Prev.) and the
  selection tools. These are always there.
- **Favorites**: the tools you starred. It starts with five: View Template Manager,
  Goodbye Filter, Rename Families, Inspect Element Graphics and Print Set Manager.

![The Magic-tools tab in Revit: the Tools panel and a Favorites panel with starred tools](readme/install/ribbon-tab.png)

*Above, a Favorites panel where more tools were starred.*

**All Magic Tools** opens a searchable window with all fourteen Favorites tools and a
description of each one. Click the star next to a tool to put it on the Favorites panel,
click it again to take it off. Your stars are saved for your Windows user.

![The All Magic Tools window: tools grouped by use, a star on each tool, and the Share usage data checkbox at the bottom](readme/install/all-magic-tools.png)

**Usage data.** The first time you click a Magic Tools button, a window asks whether you
want to share usage data (which tool ran, how long it took, whether it worked; never
names of people, files or models). Answer either way: the tools work the same. You can
change it later with **Share usage data** at the bottom of All Magic Tools (marked in the
picture above), and an IT team
can turn it off for a whole office with the `DO_NOT_TRACK=1` environment variable.
Details in [TELEMETRY.md](../TELEMETRY.md).

## 7. Updates

- **With automatic updates on (step 5):** nothing to do. Restart Revit now and then and
  you are on the latest version.
- **Without them, or to get a release right away:** click **Update** on the **pyRevit**
  tab. It updates every pyRevit extension, Magic Tools included. The same from
  PowerShell: `pyrevit extensions update --all`, then restart Revit.

Do not run the install line of step 4 again to update: it stops because Magic Tools is
already there.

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

## 9. For IT: every computer in the office

- **pyRevit for everyone:** use the **Admin Installer** from the
  [pyRevit release](https://github.com/pyrevitlabs/pyRevit/releases/latest) (marked
  *All users* in the picture of [step 2](#2-install-pyrevit)). It is the one to put in a
  standard computer image.
- **Magic Tools is per Windows user.** The two lines of steps 4 and 5 write to the
  user's own folder and pyRevit settings (`%APPDATA%\pyRevit`), so each user runs them
  once, signed in as themselves, for example from a logon script. No administrator
  rights needed.
- **Usage data off for the whole office:** set the `DO_NOT_TRACK=1` (or
  `MAGIC_TOOLS_TELEMETRY=0`) environment variable; nobody is asked. Details in
  [TELEMETRY.md](../TELEMETRY.md).

## 10. Common problems

### `pyrevit` is not recognized

PowerShell cannot find the pyRevit command.

- pyRevit is not installed yet: do [step 2](#2-install-pyrevit).
- You opened PowerShell before installing pyRevit: close PowerShell, open a new one and
  try again.
- Still not found: install **pyRevit CLI ... Installer** (*Per-user*) from the same
  Downloads section of the [pyRevit release](https://github.com/pyrevitlabs/pyRevit/releases/latest),
  and open a new PowerShell.

### I installed Magic Tools a while ago and do not see the newest tools

Automatic updates were not on. Click **Update** on the **pyRevit** tab (or restart Revit
after turning them on with step 5).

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

## Good to know: Replace In-Place and dimensions

When **Replace In-Place** deletes the original in-place family, the dimensions attached to
it go too (Revit warns you first). They are not moved to the new family: dimension it
again by hand.

## Tell us

Magic Tools is open source and gets new tools often, so your feedback shapes it: bugs,
an install step that was not clear, automatic updates that did not arrive.
[Open an issue](https://github.com/slantis/magic-tools/issues/new/choose) with the tool,
what happened, and your Magic Tools, Revit and pyRevit versions.

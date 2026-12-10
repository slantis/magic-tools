# -*- coding: utf-8 -*-
__title__ = "Clean Up\nTools"
__doc__ = "Open the clean up tools in a movable window: purge, merge and line cleanup, searchable, with a description of each one before you run it. Revit keeps working while the window is open."
__author__ = 'slantis'
# THE ONE LINE THAT MAKES THIS TOOL WORK, and it has to be here rather than in
# lib/toolwindow.py because pyRevit reads it off the script it runs. Without it
# the engine is torn down the moment this script returns, taking every global and
# every event handler with it: the window stays on screen and no click does
# anything at all. Same flag, same Show() as every other modeless tool.
__persistentengine__ = True

# THE DOOR to the clean up tools. They are hidden buttons of the Favorites
# panel, like every other tool (lib/favbar.py veils the panel); this window and
# All Magic Tools are how they are reached, and any of them can be starred onto
# the bar.
#
# This button does one thing: open the window. It does NOT build it, and it does
# not hold the tool list, the groups or the order -- all of that is read off
# toolpane.CleanUpPane, so a door cannot drift from what it opens.
import traceback

import toolpane
import toolwindow
import usage


with usage.tool_run(__file__) as run:
    try:
        toolwindow.open_window(toolpane.CleanUpPane)
    except Exception:
        run.error()
        traceback.print_exc()

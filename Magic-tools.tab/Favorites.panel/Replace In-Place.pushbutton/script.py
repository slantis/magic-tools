# -*- coding: utf-8 -*-
__title__ = "Replace\nIn-Place"
__author__ = 'slantis'
# One line, one literal: the pyRevit 6.x loader shows only the first string of the __doc__ line.
__doc__ = "Replaces Model In-Place families with loadable ones, either a NEW family rebuilt from the in-place geometry (an .rfa, free-form solids: the shape comes across, parameters, per-face materials, voids and hosting do not) or a family ALREADY LOADED, placed at the bounding-box center of each original. In-place copies of one shape ('Casework 1', 'Casework 2'...) are found by comparing their geometry and shown as ONE row; each shape gets one family and, for a loaded family, one rotation angle that the turned copies follow on their own. Select in-place elements first, or run with nothing selected to tick them in a tree of category > shape > copy (search, tri-state ticks, a 3D preview of the highlighted copy, Paste IDs); unticked copies stay out of that shape's run. The window stays open while you work in Revit. The originals are deleted only if you confirm. The model is modified but NOT saved."
# The picking window is modeless: Revit stays usable (orbit, pan, select) while
# it is open, so the engine has to outlive the click. Every model change goes
# through lib/modeless.py's ExternalEvent; see _open_window.
__persistentengine__ = True

import os
import re
import time
import traceback

from pyrevit import DB, HOST_APP, revit
from slantisui import ui
import inplace
import modeless
# A persistent engine keeps modules from an earlier click; read the engine
# again so an updated lib/inplace.py is the one that runs.
try:
    inplace = reload(inplace)
except Exception:
    pass
import usage
import working

import clr
clr.AddReference("System.Windows.Forms")
from System.Collections.Generic import List
from System.Collections.ObjectModel import ObservableCollection
from System.ComponentModel import INotifyPropertyChanged, PropertyChangedEventArgs
from System import TimeSpan
from System.Windows import (Clipboard, CornerRadius, FontWeights, GridLength,
                            GridUnitType, RoutedEventHandler, TextWrapping,
                            Thickness, VerticalAlignment, Visibility)
from System.Windows.Threading import DispatcherTimer
from System.Windows.Controls import (Border, Button, CheckBox, ColumnDefinition,
                                     DataGridEditingUnit, DataGridRow, Expander,
                                     Grid, Orientation, StackPanel, TextBlock)
from System.Windows.Media import BrushConverter, VisualTreeHelper
from System.Windows.Forms import (FolderBrowserDialog, OpenFileDialog,
                                  DialogResult)

clr.AddReference("RevitAPIUI")
try:
    from Autodesk.Revit.UI import PreviewControl
except Exception:       # a Revit without it: the tree still works
    PreviewControl = None

doc = revit.doc
uidoc = revit.uidoc
app = revit.HOST_APP.app

TOOL = u"Replace In-Place"
KEY = TOOL                     # the modeless registry key: one window at a time
DOT = u"\u00b7"


# -- Text helpers ------------------------------------------------------------

def _natural(text):
    """Sort key that reads 'Casework 8' before 'Casework 10'."""
    return [int(p) if p.isdigit() else p.lower()
            for p in re.split(r'(\d+)', text or u'')]


def _progress_title(text):
    """pyRevit only takes a byte str as a progress title, and formats it, so
    braces from the model are escaped."""
    safe = text.replace(u"{", u"{{").replace(u"}", u"}}")
    return safe.encode('ascii', 'replace')


MAX_PARTS = 6


def _row_text(unit):
    """What a shape is called in the grids and the report: 'Casework 1 -
    Casework' for one family, 'Casework . 5 copies (8, 10, 12, 14, 16) -
    Casework' for several, the part in brackets being what differs between the
    names, trimmed when long."""
    entries = unit.entries
    lead = unit.lead
    if len(entries) == 1:
        text = u"{} - {}".format(lead.name, lead.category_name)
    else:
        names = sorted([e.name for e in entries], key=_natural)
        stems = set(inplace.stem(n) for n in names)
        if len(stems) == 1:
            head = stems.pop()
            parts = []
            for n in names:
                tail = n[len(head):].strip(u" _-")
                parts.append(tail or n)
        else:
            head = lead.name
            parts = names
        shown = u", ".join(parts[:MAX_PARTS])
        if len(parts) > MAX_PARTS:
            shown += u", ... +{}".format(len(parts) - MAX_PARTS)
        text = u"{} {} {} copies ({}) - {}".format(
            head, DOT, len(entries), shown, lead.category_name)
    if unit.skip:
        text += u"  [{}]".format(unit.skip)
    return text


def _unit_sort_key(unit):
    return (unit.rep.category_name.lower(), _natural(inplace.stem(unit.rep.name)),
            _natural(unit.rep.name))


# -- Reading and grouping ------------------------------------------------------

def _read_and_group(entries):
    """Read every family's geometry, then compare the ones that share a
    signature, behind the Working panel. Returns the units, sorted."""
    total = len(entries)
    with working.Working(title=_progress_title(u"Reading geometry"),
                         cancellable=False, pose="inspect", tool=TOOL) as pb:
        for i, entry in enumerate(entries):
            pb.update_progress(i, total)
            inplace.sign(entry)
        pb.update_progress(total, total)
        pb.title = _progress_title(u"Comparing shapes")
        n = max(1, sum(1 for e in entries if not e.skip))
        done = [0]

        def _tick(_entry):
            done[0] += 1
            pb.update_progress(min(done[0], n), n)

        units = inplace.build_units(entries, _tick)
    units.sort(key=_unit_sort_key)
    return units


# -- The picking tree ----------------------------------------------------------
#
# slantisui's pick_list cannot leave the list for a moment and come back with
# the same ticks, so the picker is built here with ui.parse. It is a tree,
# category > shape > copy, drawn as a flat DataGrid the way lib/vtm.py draws its
# view template tree: one row per visible node, a chevron and a tri-state tick
# on each, nodes that tell the grid when they change (INotifyPropertyChanged)
# so a tick repaints its parents without rebinding and losing the scroll.

CHEV_OPEN = u"\u25be"
CHEV_SHUT = u"\u25b8"
STEP = 22                      # indent per level, in pixels

_PICK_BODY = u'''
  <Grid>
    <Grid.ColumnDefinitions>
      <ColumnDefinition Width="11*"/>
      <ColumnDefinition Width="14"/>
      <ColumnDefinition Width="9*"/>
    </Grid.ColumnDefinitions>
    <Grid Grid.Column="0">
      <Grid.RowDefinitions>
        <RowDefinition Height="Auto"/>
        <RowDefinition Height="*"/>
      </Grid.RowDefinitions>
      <TextBox x:Name="txtFilter" Grid.Row="0" Height="34" Margin="0,0,0,12"
               ToolTip="Type to filter by category, shape or copy name. The branches with a match open."/>
      <Border Grid.Row="1" CornerRadius="8" Background="__CARD_BG__"
              BorderBrush="__CARD_BD__" BorderThickness="1" ClipToBounds="True">
        <DataGrid x:Name="grid" AutoGenerateColumns="False"
                  HeadersVisibility="None" SelectionMode="Single"
                  CanUserAddRows="False" CanUserDeleteRows="False"
                  CanUserSortColumns="False"
                  CanUserResizeRows="False" CanUserResizeColumns="False">
          <DataGrid.Columns>
            <DataGridTemplateColumn Width="*">
              <DataGridTemplateColumn.CellTemplate>
                <DataTemplate>
                  <DockPanel Margin="{Binding Pad}" LastChildFill="True">
                    <Border Tag="chev" DockPanel.Dock="Left" Width="22"
                            Background="Transparent" Cursor="Hand">
                      <TextBlock Text="{Binding Chevron}" FontSize="11"
                                 Foreground="__DIM__" HorizontalAlignment="Center"
                                 VerticalAlignment="Center"/>
                    </Border>
                    <CheckBox DockPanel.Dock="Left" Style="{StaticResource BrandCheck}"
                              IsThreeState="False" IsEnabled="{Binding Pickable}"
                              IsChecked="{Binding Checked, Mode=TwoWay, UpdateSourceTrigger=PropertyChanged}"
                              VerticalAlignment="Center" Margin="2,0,10,0"/>
                    <TextBlock Text="{Binding Name}" FontWeight="{Binding NameWeight}"
                               VerticalAlignment="Center" TextTrimming="CharacterEllipsis"/>
                  </DockPanel>
                </DataTemplate>
              </DataGridTemplateColumn.CellTemplate>
            </DataGridTemplateColumn>
          </DataGrid.Columns>
        </DataGrid>
      </Border>
    </Grid>
    <Grid Grid.Column="2">
      <Grid.RowDefinitions>
        <RowDefinition Height="*"/>
        <RowDefinition Height="Auto"/>
        <RowDefinition Height="Auto"/>
      </Grid.RowDefinitions>
      <Border Grid.Row="0" CornerRadius="8" Background="__CARD_BG__"
              BorderBrush="__CARD_BD__" BorderThickness="1" ClipToBounds="True">
        <Grid>
          <TextBlock x:Name="pvMsg" Text="Pick a shape to preview it" TextWrapping="Wrap"
                     TextAlignment="Center" VerticalAlignment="Center"
                     HorizontalAlignment="Center" Margin="24" FontSize="13"
                     Foreground="__DIM__"/>
          <Border x:Name="pvHost" Visibility="Collapsed"/>
        </Grid>
      </Border>
      <Grid x:Name="pvStep" Grid.Row="1" Margin="0,10,0,0" Visibility="Collapsed">
        <Grid.ColumnDefinitions>
          <ColumnDefinition Width="Auto"/>
          <ColumnDefinition Width="*"/>
          <ColumnDefinition Width="Auto"/>
        </Grid.ColumnDefinitions>
        <Button x:Name="btnPrev" Grid.Column="0" Content="&lt;" Width="36"
                Style="{StaticResource BtnGhost}" ToolTip="Previous copy of this shape"/>
        <TextBlock x:Name="lblStep" Grid.Column="1" TextAlignment="Center"
                   VerticalAlignment="Center" FontSize="12" Foreground="__MUTED__"
                   TextTrimming="CharacterEllipsis" Margin="8,0"/>
        <Button x:Name="btnNext" Grid.Column="2" Content="&gt;" Width="36"
                Style="{StaticResource BtnGhost}" ToolTip="Next copy of this shape"/>
      </Grid>
      <Button x:Name="btnSelect" Grid.Row="2" Content="Select in model" Margin="0,8,0,0"
              Style="{StaticResource BtnGhost}" IsEnabled="False"
              ToolTip="Selects the highlighted copy in Revit, or every copy of the highlighted shape. The view does not change."/>
    </Grid>
  </Grid>
'''.replace("__CARD_BG__", ui.CARD_BG).replace("__CARD_BD__", ui.CARD_BD)    .replace("__DIM__", ui.TEXT_DIM).replace("__MUTED__", ui.TEXT_MUTED)

_PICK_FOOTER = u'''
  <Grid>
    <TextBlock x:Name="lblCount" VerticalAlignment="Center" Foreground="__MUTED__"
               FontSize="11.5" TextTrimming="CharacterEllipsis" MaxWidth="420"
               HorizontalAlignment="Left"/>
    <StackPanel HorizontalAlignment="Right" Orientation="Horizontal">
      <Button x:Name="btnAll"    Content="Select all" Style="{StaticResource BtnGhost}" Margin="0,0,8,0"/>
      <Button x:Name="btnIds"    Content="Paste IDs"  Style="{StaticResource BtnGhost}" Margin="0,0,8,0"
              ToolTip="Replace in-place instances you name by element id instead."/>
      <Button x:Name="btnOK"     Content="Continue"   Style="{StaticResource BtnPrimary}" Margin="0,0,8,0"/>
      <Button x:Name="btnCancel" Content="Cancel"     Style="{StaticResource BtnGhost}"/>
    </StackPanel>
  </Grid>
'''.replace("__MUTED__", ui.TEXT_MUTED)


class _Obs(INotifyPropertyChanged):
    """A row that tells the grid when one of its properties changed."""

    def __init__(self):
        self._pc = []

    def add_PropertyChanged(self, value):
        self._pc.append(value)

    def remove_PropertyChanged(self, value):
        if value in self._pc:
            self._pc.remove(value)

    def _raise(self, name):
        args = PropertyChangedEventArgs(name)
        for h in list(self._pc):
            h(self, args)


class _Node(_Obs):
    """One row of the tree. kind: 'cat', 'shape' or 'copy'. A shape with a
    single family is a leaf itself (it carries `entry`); a shape with copies
    has one 'copy' leaf per family. The tick lives in `ticked`, the set of
    entry keys shared by the whole tree, so it survives a rebuild."""

    def __init__(self, kind, key, level, ticked):
        _Obs.__init__(self)
        self.kind = kind
        self.key = key
        self.level = level
        self.ticked = ticked
        self.parent = None
        self.children = []
        self.unit = None
        self.entry = None
        self.expanded = False
        self.Name = u''
        self.Pickable = True
        self.Pad = Thickness(level * STEP, 0, 0, 0)
        self.NameWeight = FontWeights.SemiBold if kind == 'cat' else FontWeights.Normal

    @property
    def Chevron(self):
        if not self.children:
            return u""
        return CHEV_OPEN if self.expanded else CHEV_SHUT

    def is_leaf(self):
        return self.entry is not None

    def leaves(self):
        if self.is_leaf():
            return [self]
        out = []
        for c in self.children:
            out.extend(c.leaves())
        return out

    def pickable_leaves(self):
        return [l for l in self.leaves() if l.Pickable]

    def descendants(self):
        out = []
        for c in self.children:
            out.append(c)
            out.extend(c.descendants())
        return out

    @property
    def Checked(self):
        if self.is_leaf():
            return self.entry.key in self.ticked
        pick = self.pickable_leaves()
        if not pick:
            return False
        on = sum(1 for l in pick if l.entry.key in self.ticked)
        if on == len(pick):
            return True
        return None if on else False

    @Checked.setter
    def Checked(self, value):
        self.set_checked(bool(value))

    def set_checked(self, value):
        for leaf in self.pickable_leaves():
            if value:
                self.ticked.add(leaf.entry.key)
            else:
                self.ticked.discard(leaf.entry.key)
        self.touch()

    def touch(self):
        """Tell the grid this node, everything under it and its parents may
        have changed their tick."""
        self._raise("Checked")
        for d in self.descendants():
            d._raise("Checked")
        node = self.parent
        while node is not None:
            node._raise("Checked")
            node = node.parent


def _shape_head(unit, entries):
    """The name a shape with copies goes by: the stem the names share
    ('Railings'), else the first name."""
    stems = set(inplace.stem(e.name) for e in entries)
    return stems.pop() if len(stems) == 1 else entries[0].name


def _leaf_text(entry):
    text = entry.name
    if len(entry.instances) > 1:
        text += u"  [{} instances]".format(len(entry.instances))
    if entry.skip:
        text += u"  [{}]".format(entry.skip)
    return text


def _build_tree(units, ticked, query, expanded):
    """The category nodes for these units under the search text. Matching a
    category or a shape keeps all of it; matching only a copy keeps that copy
    (and opens its shape). Nothing matches -> no nodes."""
    q = (query or u'').strip().lower()
    cats = {}
    order = []
    for unit in units:
        entries = [p[0] for p in unit.placements]
        cname = unit.rep.category_name
        multi = len(entries) > 1
        head = _shape_head(unit, entries) if multi else entries[0].name
        label = u"{} {}".format(head, cname).lower()
        hit_all = (not q) or q in cname.lower() or q in label
        if hit_all:
            shown = entries
        else:
            shown = [e for e in entries if q in e.name.lower()]
            if not shown:
                continue
        if cname not in cats:
            cats[cname] = _Node('cat', u"c:" + cname, 0, ticked)
            cats[cname].shapes = 0
            cats[cname].families = 0
            order.append(cname)
        cat = cats[cname]
        shape = _Node('shape', u"s:{}".format(unit.rep.key), 1, ticked)
        shape.unit = unit
        shape.parent = cat
        cat.children.append(shape)
        cat.shapes += 1
        cat.families += len(shown)
        if not multi:
            shape.entry = entries[0]
            shape.Pickable = not unit.skip
            shape.Name = _leaf_text(entries[0])
            continue
        if len(shown) == len(entries):
            shape.Name = u"{} {} {} copies".format(head, DOT, len(entries))
        else:
            shape.Name = u"{} {} {} of {} copies".format(head, DOT, len(shown),
                                                       len(entries))
        shape.expanded = (shape.key in expanded) or (bool(q) and not hit_all)
        for e in shown:
            leaf = _Node('copy', u"e:{}".format(e.key), 2, ticked)
            leaf.unit = unit
            leaf.entry = e
            leaf.parent = shape
            leaf.Name = _leaf_text(e)
            shape.children.append(leaf)
    roots = []
    for cname in order:
        cat = cats[cname]
        cat.Name = u"{}  ({} shape{} {} {} famil{})".format(
            cname, cat.shapes, u"" if cat.shapes == 1 else u"s", DOT,
            cat.families, u"y" if cat.families == 1 else u"ies")
        cat.expanded = (cat.key in expanded) or bool(q)
        roots.append(cat)
    return roots


def _flatten(nodes):
    """The rows to show: each node, then its children when it is open."""
    out = []
    for n in nodes:
        out.append(n)
        if n.expanded:
            out.extend(_flatten(n.children))
    return out


def _chevron_hit(src):
    """The node whose chevron a click landed on, or None."""
    node = src
    while node is not None:
        if getattr(node, "Tag", None) == u"chev":
            return getattr(node, "DataContext", None)
        if isinstance(node, DataGridRow):
            return None
        try:
            node = VisualTreeHelper.GetParent(node)
        except Exception:
            return None
    return None


def _log(text):
    """One line in the modeless log (%APPDATA%\\pyRevit\\_magictools_modeless.log),
    the same place the ExternalEvent plumbing writes to."""
    try:
        modeless._trace(u"[Replace In-Place] " + text)
    except Exception:
        pass


def _active(uiapp):
    """True while the model this window was built for is the active one."""
    try:
        return uiapp.ActiveUIDocument.Document.Equals(doc)
    except Exception:
        return False


def _revalidate(units):
    """The units that can still run, after the model may have changed while the
    picking window was open: copies and instances that are gone are dropped.
    Returns (units, what was left out)."""
    kept = []
    lost = []
    for unit in units:
        if not inplace.alive(doc, unit.rep.source):
            lost.append(unit.lead.name)
            continue
        keys = set()
        for entry in unit.entries:
            live = [fi for fi in entry.instances if inplace.alive(doc, fi)]
            if not live or not inplace.alive(doc, entry.source):
                lost.append(entry.name)
                continue
            missing = len(entry.instances) - len(live)
            if missing:
                entry.instances = live
                entry.all_count = max(len(live), entry.all_count - missing)
                lost.append(u"{} ({} instance{})".format(
                    entry.name, missing, u"" if missing == 1 else u"s"))
            keys.add(entry.key)
        if keys:
            unit.included = keys
            kept.append(unit)
    return kept, lost


def _open_window(units):
    """Show the picking tree, modeless, and return at once.

    Left, the tree; right, a PreviewControl of a 3D view called Replace
    In-Place showing the highlighted copy (a shape shows its representative,
    with arrows to step through its copies). Revit stays usable: orbit, pan or
    select in the model while the window is open.

    Everything that writes to the model goes through modeless.run, which hands
    the job to an ExternalEvent (a click handler of a modeless window has no
    valid API context): the preview update is one short transaction ("Preview
    in-place copy"); when the window closes, one job takes the preview view and
    preview paint and view away and, if Continue was pressed, runs the replacement.
    """
    win = ui.parse(TOOL, u"Nothing was selected - tick the shapes or copies to "
                   u"replace", _PICK_BODY, _PICK_FOOTER, width=1120, height=640,
                   context=doc.Title)
    grid = win.FindName("grid")
    txt_filter = win.FindName("txtFilter")
    lbl_count = win.FindName("lblCount")
    btn_all = win.FindName("btnAll")
    btn_ids = win.FindName("btnIds")
    btn_ok = win.FindName("btnOK")
    btn_cancel = win.FindName("btnCancel")
    pv_msg = win.FindName("pvMsg")
    pv_host = win.FindName("pvHost")
    pv_step = win.FindName("pvStep")
    lbl_step = win.FindName("lblStep")
    btn_prev = win.FindName("btnPrev")
    btn_next = win.FindName("btnNext")
    btn_select = win.FindName("btnSelect")

    review = inplace.Review(doc)
    memory = {'ticked': set(), 'expanded': set(), 'shown': {}}
    ticked = memory['ticked']
    state = {'go': None, 'roots': [], 'col': None, 'rebuilding': False,
             'sel_key': None, 'cur': None, 'want': None, 'shown': None,
             'closed': False, 'pc': None, 'sel_ids': None,
             't_req': None, 'attempted': None, 't_raise': 0.0, 'raised': False, 'idling': False,
             'uiapp': HOST_APP.uiapp, 'targets': []}
    total_shapes = len(units)
    total_fams = sum(len(u.placements) for u in units)

    # -- the tree -----------------------------------------------------------

    def _visible_leaves():
        out = []
        for r in state['roots']:
            out.extend(r.pickable_leaves())
        return out

    def _update_count():
        vis_shapes = sum(r.shapes for r in state['roots'])
        vis_fams = sum(r.families for r in state['roots'])
        if vis_shapes == total_shapes and vis_fams == total_fams:
            body = u"{} shapes ({} families)".format(total_shapes, total_fams)
        else:
            body = u"{} of {} shapes ({} families)".format(
                vis_shapes, total_shapes, vis_fams)
        lbl_count.Text = u"{} ticked   |   {}".format(len(ticked), body)
        leaves = _visible_leaves()
        btn_all.Content = u"Clear all" if (leaves and all(
            l.entry.key in ticked for l in leaves)) else u"Select all"
        btn_ok.IsEnabled = len(ticked) > 0

    def _selected_key():
        item = grid.SelectedItem
        return item.key if item is not None else None

    def _set_busy(busy):
        for b in (btn_all, btn_ids, btn_cancel, btn_prev, btn_next):
            b.IsEnabled = not busy
        if busy:
            btn_ok.IsEnabled = False
        else:
            _update_count()

    # -- the preview pane ---------------------------------------------------

    def _pane(message=None, keep_step=False):
        """Text in the pane, or (message None) the preview itself. keep_step
        leaves the "< n of N >" row on screen (the loading text)."""
        if message is None:
            pv_msg.Visibility = Visibility.Collapsed
            pv_host.Visibility = Visibility.Visible
        else:
            pv_msg.Text = message
            pv_msg.Visibility = Visibility.Visible
            pv_host.Visibility = Visibility.Collapsed
            if not keep_step:
                pv_step.Visibility = Visibility.Collapsed

    def _dispose_pc():
        pc = state['pc']
        state['pc'] = None
        if pc is None:
            return
        try:
            pv_host.Child = None
        except Exception:
            pass
        try:
            pc.Dispose()
        except Exception:
            pass

    def _mount():
        """A fresh PreviewControl on the review view. It is recreated after
        every update instead of trusting it to repaint by itself."""
        _dispose_pc()
        pc = PreviewControl(doc, review.view.Id)
        pv_host.Child = pc
        state['pc'] = pc
        _zoom(pc)
        # The view of a PreviewControl may only exist once it is loaded.
        try:
            pc.Loaded += lambda s, e: _zoom(pc)
        except Exception:
            pass

    def _zoom(pc):
        """Zoom the preview to the copy, when this Revit's PreviewControl has
        a UIView to do it with (not every version does)."""
        try:
            uiview = getattr(pc, 'UIView', None)
            if uiview is not None:
                uiview.ZoomToFit()
        except Exception:
            pass

    def _select(uiapp, live):
        """Select the previewed copy in Revit so it reads as "this one". The
        ids are remembered to undo this on close."""
        try:
            ids = List[DB.ElementId]()
            for fi in live:
                ids.Add(fi.Id)
            uiapp.ActiveUIDocument.Selection.SetElementIds(ids)
            state['sel_ids'] = set(inplace.id_val(fi.Id) for fi in live)
        except Exception as err:
            _log(u"select in Revit failed: {}".format(inplace.err_text(err)))

    def _unselect(uiapp):
        """On close: drop the selection only while it is still exactly the last
        previewed copy; anything the person picked since is left alone."""
        mine = state['sel_ids']
        state['sel_ids'] = None
        if not mine:
            return
        try:
            sel = uiapp.ActiveUIDocument.Selection
            now = set(inplace.id_val(i) for i in sel.GetElementIds())
            if now == mine:
                sel.SetElementIds(List[DB.ElementId]())
        except Exception:
            pass

    def _preview_job(uiapp, via):
        """Runs in a valid API context (Idling or ExternalEvent): frame and
        paint the LATEST wanted copy in one short transaction, then mount the
        preview. Always leaves one line in the modeless log, with how long the
        copy waited since it was highlighted."""
        entry = state['want']
        outcome = u"?"
        t0 = time.time()
        waited = int((t0 - state['t_req']) * 1000) if state['t_req'] else -1
        try:
            if state['closed']:
                outcome = u"skipped: window closed"
            elif entry is None:
                outcome = u"skipped: nothing wanted"
            elif entry is state['shown'] and state['pc'] is not None:
                outcome = u"skipped: already shown"
            else:
                state['attempted'] = entry
                outcome = _preview(uiapp, entry)
        except Exception as err:
            outcome = u"job raised: {}".format(inplace.err_text(err))
        finally:
            shown = state['shown']
            _log(u"preview job via {}: waited {} ms, worked {} ms, wanted={} "
                 u"shown={} -> {}".format(
                     via, waited, int((time.time() - t0) * 1000),
                     entry.name if entry is not None else None,
                     shown.name if shown is not None else None, outcome))

    def _preview(uiapp, entry):
        if not _active(uiapp):
            _pane(u"Switch back to this model to preview.")
            return u"another model is active"
        live = [fi for fi in entry.instances if inplace.alive(doc, fi)]
        if not live:
            state['shown'] = None
            _pane(u"This copy is no longer in the model.")
            return u"copy gone"
        if PreviewControl is None:
            _pane(u"The 3D preview is not available in this version of Revit. "
                  u"The list works as usual.")
            return u"no PreviewControl in this Revit"
        try:
            changes = review.show(live)
            _log(u"preview made visible: {}".format(
                u", ".join(changes) if changes else u"nothing to change"))
        except inplace.PreviewNote as note:
            state['shown'] = None
            _pane(inplace.err_text(note))
            return u"not previewable: {}".format(note)
        except Exception as err:
            state['shown'] = None
            _pane(u"The preview could not be prepared: {}".format(
                inplace.err_text(err)))
            return u"show failed: {}".format(inplace.err_text(err))
        _select(uiapp, live)
        try:
            _mount()
        except Exception as err:
            state['shown'] = None
            _dispose_pc()
            _pane(u"The 3D preview could not be created: {}".format(
                inplace.err_text(err)))
            return u"mount failed: {}".format(inplace.err_text(err))
        state['shown'] = entry
        _pane(None)
        if state['want'] is entry:
            pv_step.Visibility = Visibility.Visible
        return u"previewed"

    def _event_job(uiapp):
        state['raised'] = False        # the pending raise was served
        _preview_job(uiapp, u"event")

    def _on_idle(sender, args):
        """Idling, subscribed ONCE from the click (a valid API context: from a
        WPF handler Revit refuses the subscription) and kept for the life of
        the window. Cheap when nothing is pending. While a copy is wanted and
        not yet shown it asks Revit to keep the event coming
        (SetRaiseWithoutDelay) and previews in the first callback, which is
        what an ExternalEvent could not do with the focus in this window. No
        prints in here."""
        if state['closed']:
            _idle_off()
            return
        entry = state['want']
        if (entry is None or entry is state['shown']
                or entry is state['attempted']):
            return
        try:
            args.SetRaiseWithoutDelay()
        except Exception:
            pass
        _preview_job(sender, u"idling")

    def _idle_on():
        """From the click context, before the window shows."""
        try:
            state['uiapp'].Idling += _on_idle
            state['idling'] = True
        except Exception as err:
            _log(u"could not subscribe to Idling: {}".format(inplace.err_text(err)))

    def _idle_off():
        """From an API context (the close job, or the Idling callback itself)."""
        if not state['idling']:
            return
        state['idling'] = False
        try:
            state['uiapp'].Idling -= _on_idle
        except Exception:
            pass

    def _raise():
        """At most ONE ExternalEvent raise pending: a new one only when the last
        was served (or failed), or has waited over 5 s with no answer. The job
        reads `want` when it runs, so one job serves every highlight made
        meanwhile."""
        now = time.time()
        if state['raised'] and now - state['t_raise'] < 5.0:
            return
        state['raised'] = True
        state['t_raise'] = now
        try:
            modeless.run(_event_job, doc=None, title=TOOL)
            try:
                size = len(modeless._HANDLER.queue)
            except Exception:
                size = -1
            _log(u"raise: queue {}".format(size))
        except Exception as err:
            state['raised'] = False
            _log(u"preview request failed: {}".format(inplace.err_text(err)))

    def _request():
        """A copy is wanted. Idling picks it up; the ExternalEvent is raised as
        well, and again by the timer below when nothing has served it."""
        state['t_req'] = time.time()
        state['attempted'] = None
        _raise()

    def _tick(_s, _e):
        """Every 400 ms: a request still unserved after a second is raised
        again (some requests never produced a job)."""
        if state['closed']:
            timer.Stop()
            return
        entry = state['want']
        if (entry is None or entry is state['shown']
                or entry is state['attempted']):
            return
        now = time.time()
        if now - state['t_req'] > 1.0 and not state['raised']:
            _log(u"unserved for {} ms: raising again".format(
                int((now - state['t_req']) * 1000)))
            _raise()

    timer = DispatcherTimer()
    timer.Interval = TimeSpan.FromMilliseconds(400)
    timer.Tick += _tick

    def _sync_selection():
        try:
            _sync_selection_inner()
        except Exception as err:
            _log(u"sync raised: {}".format(inplace.err_text(err)))
            traceback.print_exc()

    def _sync_selection_inner():
        """Point the preview at what the tree highlights."""
        node = grid.SelectedItem
        state['sel_key'] = node.key if node is not None else None
        state['cur'] = None
        state['targets'] = []
        btn_select.IsEnabled = False
        if node is None or node.kind == 'cat':
            state['want'] = None
            _pane(u"Pick a shape to preview it")
            _log(u"select: nothing to preview (category or none)")
            return
        if node.unit.skip:
            state['want'] = None
            _pane(u"Nothing to preview: this one has no solid geometry.")
            _log(u"select: no geometry")
            return
        unit = node.unit
        steppable = False
        if node.is_leaf():
            entry = node.entry
            label = entry.name
        else:
            entries = [p[0] for p in unit.placements]
            idx = memory['shown'].get(unit.rep.key, 0) % len(entries)
            entry = entries[idx]
            steppable = len(entries) > 1
            label = u"{} {} {} of {}".format(entry.name, DOT, idx + 1, len(entries))
            state['cur'] = (unit, len(entries))
        lbl_step.Text = label
        if node.is_leaf():
            state['targets'] = [node.entry]
        else:
            state['targets'] = [p[0] for p in unit.placements]
        btn_select.IsEnabled = True
        btn_select.Content = (u"Select in model" if node.is_leaf() else
                              u"Select all {} copies in model".format(
                                  len(state['targets'])))
        arrows = Visibility.Visible if steppable else Visibility.Collapsed
        btn_prev.Visibility = arrows
        btn_next.Visibility = arrows
        state['want'] = entry
        if entry is state['shown'] and state['pc'] is not None:
            _pane(None)
            pv_step.Visibility = Visibility.Visible
            _log(u"select: {} (already shown)".format(entry.name))
            return
        # Hypothesis to measure: a mounted PreviewControl (a live Revit view)
        # keeps Revit from reaching idle, so neither Idling nor the ExternalEvent
        # runs. Take it down now; the job mounts the new one.
        _dispose_pc()
        state['shown'] = None
        _pane(u"Loading {}...".format(entry.name), keep_step=True)
        pv_step.Visibility = Visibility.Visible
        _log(u"select: {} -> request".format(entry.name))
        _request()

    def _step(delta):
        cur = state['cur']
        if not cur:
            return
        unit, n = cur
        idx = (memory['shown'].get(unit.rep.key, 0) + delta) % n
        memory['shown'][unit.rep.key] = idx
        _sync_selection()

    def _rebuild():
        """New nodes for the current search, rebound; the highlighted node is
        kept when it is still there."""
        keep = _selected_key() or state['sel_key']
        state['rebuilding'] = True
        try:
            state['roots'] = _build_tree(units, ticked, txt_filter.Text,
                                         memory['expanded'])
            col = ObservableCollection[object]()
            pick = None
            for n in _flatten(state['roots']):
                col.Add(n)
                if n.key == keep:
                    pick = n
            state['col'] = col
            grid.ItemsSource = col
            if pick is not None:
                grid.SelectedItem = pick
                grid.ScrollIntoView(pick)
        finally:
            state['rebuilding'] = False
        _update_count()
        if _selected_key() != state['sel_key']:
            _sync_selection()

    def _toggle(node):
        col = state['col']
        idx = col.IndexOf(node)
        if idx < 0 or not node.children:
            return
        node.expanded = not node.expanded
        if node.expanded:
            memory['expanded'].add(node.key)
            for i, n in enumerate(_flatten(node.children)):
                col.Insert(idx + 1 + i, n)
        else:
            memory['expanded'].discard(node.key)
            while idx + 1 < col.Count and col[idx + 1].level > node.level:
                col.RemoveAt(idx + 1)
        node._raise("Chevron")

    def on_mouse_down(_s, e):
        node = _chevron_hit(e.OriginalSource)
        if node is not None:
            e.Handled = True
            _toggle(node)

    def on_select(_s, _e):
        if not state['rebuilding']:
            _sync_selection()

    def on_all(_s, _e):
        # Over what is on screen after the search, and never the rows that
        # cannot be converted.
        leaves = _visible_leaves()
        turn_on = not (leaves and all(l.entry.key in ticked for l in leaves))
        for l in leaves:
            if turn_on:
                ticked.add(l.entry.key)
            else:
                ticked.discard(l.entry.key)
        for r in state['roots']:
            r.touch()
        _update_count()

    def on_check(_s, _e):
        # CheckBox.ClickEvent and not Checked/Unchecked: those also fire while
        # WPF draws virtualized rows, which would miscount on scroll.
        _update_count()

    # -- the ways out -------------------------------------------------------

    def on_select_model(_s, _e):
        entries = list(state['targets'])
        if not entries:
            return

        def job(uiapp):
            if not _active(uiapp):
                return
            ids = List[DB.ElementId]()
            for entry in entries:
                for fi in entry.instances:
                    if inplace.alive(doc, fi):
                        ids.Add(fi.Id)
            uiapp.ActiveUIDocument.Selection.SetElementIds(ids)
            state['sel_ids'] = None      # the person asked for it: closing keeps it
            _log(u"select in model: {} element(s)".format(ids.Count))
        modeless.run(job, doc=None, title=TOOL)

    def on_ok(_s, _e):
        picked = []
        for unit in units:
            if unit.skip:
                continue
            part = inplace.restrict(unit, ticked)
            if part is not None:
                picked.append(part)
        if not picked:
            return
        state['go'] = picked
        _set_busy(True)
        win.Close()             # the run starts once the window is gone

    def _ids_job(text):
        def job(uiapp):
            try:
                if not _active(uiapp):
                    ui.alert(u"Switch back to the model the list was opened in.",
                             title=TOOL)
                    return
                found, skipped = inplace.instances_from_ids(doc, text)
                if not found:
                    msg = u"No valid in-place family instances to replace."
                    if skipped:
                        msg += u"\n\nSkipped:\n" + u"\n".join(
                            u"  {} - {}".format(i, r) for i, r in skipped)
                    ui.alert(msg, title=TOOL, context=doc.Title)
                    return
                catalogue = inplace.all_in_place(doc)
                by_ids = _read_and_group(
                    inplace.entries_from_instances(found, catalogue))
                if skipped:
                    ui.alert(u"{} id(s) skipped: {}".format(
                        len(skipped), u"; ".join(
                            u"{} ({})".format(i, r) for i, r in skipped[:8])),
                        title=TOOL, context=doc.Title)
                state['go'] = by_ids
                win.Close()
            finally:
                if not state['closed']:
                    _set_busy(False)
        return job

    def on_ids(_s, _e):
        text = ui.ask_for_string(
            prompt=u"Paste the in-place instance Element IDs "
                   u"(separated by comma or space):",
            title=TOOL, context=doc.Title)
        if text is None or not text.strip():
            return
        _set_busy(True)
        modeless.run(_ids_job(text), doc=None, title=TOOL)

    def _after_close(uiapp):
        """Once the window is gone: take the preview out of the model, then,
        if Continue was pressed, run the replacement."""
        _idle_off()
        _log(u"close job: start")
        if _active(uiapp):
            _unselect(uiapp)
        try:
            review.finish()
        except Exception:
            traceback.print_exc()
        picked = state['go']
        state['go'] = None
        if not picked:
            return
        if not _active(uiapp):
            ui.alert(u"Switch back to the model the list was opened in and run "
                     u"the tool again.", title=TOOL)
            return
        _log(u"close job: cleaned, running the replacement")
        _run_chosen(picked)
        _log(u"close job: replacement finished")

    def on_closed(_s, _e):
        # The X, Cancel, Continue and Paste IDs all end here; only the last two
        # leave a `go` behind, so the X is a Cancel.
        state['closed'] = True
        timer.Stop()
        _dispose_pc()          # before the view goes
        modeless.run(_after_close, doc=None, title=TOOL)

    txt_filter.TextChanged += lambda s, e: _rebuild()
    btn_all.Click += on_all
    btn_ids.Click += on_ids
    btn_ok.Click += on_ok
    btn_cancel.Click += lambda s, e: win.Close()
    btn_prev.Click += lambda s, e: _step(-1)
    btn_select.Click += on_select_model
    btn_next.Click += lambda s, e: _step(1)
    grid.AddHandler(CheckBox.ClickEvent, RoutedEventHandler(on_check), True)
    grid.PreviewMouseLeftButtonDown += on_mouse_down
    grid.SelectionChanged += on_select

    _rebuild()
    _sync_selection()
    txt_filter.Focus()
    _idle_on()
    timer.Start()
    modeless.show(win, KEY, doc=doc, on_closed=on_closed)


# -- The one question -----------------------------------------------------------

_MODE_BODY = u'''
  <StackPanel>
    <Button x:Name="btnNew" Content="Make a new family from its geometry"
            Style="{StaticResource BtnPrimary}" Height="40"/>
    <TextBlock Text="Rebuilds each shape as a loadable family (.rfa), loads it and places it where the originals are. Parameters, per-face materials, voids and hosting do not come across."
               TextWrapping="Wrap" FontSize="12" Foreground="__DIM__" Margin="2,8,2,20"/>
    <Button x:Name="btnExisting" Content="Use a family already loaded"
            Style="{StaticResource BtnPrimary}" Height="40"/>
    <TextBlock Text="You pick the family and type, and one rotation per shape. It goes at the bounding-box center of each original; turned copies follow on their own."
               TextWrapping="Wrap" FontSize="12" Foreground="__DIM__" Margin="2,8,2,0"/>
  </StackPanel>
'''.replace("__DIM__", ui.TEXT_DIM)

_MODE_FOOTER = u'''
  <Grid>
    <StackPanel HorizontalAlignment="Right" Orientation="Horizontal">
      <Button x:Name="btnCancel" Content="Cancel" Style="{StaticResource BtnGhost}"/>
    </StackPanel>
  </Grid>
'''


def _ask_mode(units):
    """'new', 'existing' or None."""
    fams = sum(len(u.entries) for u in units)
    insts = sum(u.instance_count() for u in units)
    win = ui.parse(TOOL,
                   u"{} shape(s) - {} famil{}, {} instance(s). What goes in their place?"
                   .format(len(units), fams, u"y" if fams == 1 else u"ies", insts),
                   _MODE_BODY, _MODE_FOOTER, width=540, context=doc.Title)
    state = {'mode': None}

    def choose(mode):
        def handler(_s, _e):
            state['mode'] = mode
            win.Close()
        return handler

    win.FindName("btnNew").Click += choose('new')
    win.FindName("btnExisting").Click += choose('existing')
    win.FindName("btnCancel").Click += lambda s, e: win.Close()
    ui.show_modal(win)
    return state['mode']


# -- Path A: options for the new families ---------------------------------------------

_BODY = u'''
  <Grid>
    <Grid.RowDefinitions>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="*"/>
    </Grid.RowDefinitions>

    <TextBlock Grid.Row="0" Style="{StaticResource SectionHead}" Text="SOURCE IN-PLACE FAMILY"/>
    <Border Grid.Row="1" CornerRadius="8" Background="__CARD_BG__" BorderBrush="__CARD_BD__"
            BorderThickness="1" Padding="12,10" Margin="0,6,0,16">
      <StackPanel>
        <TextBlock x:Name="lblFamily" FontSize="13" TextWrapping="Wrap"/>
        <TextBlock x:Name="lblDetail" FontSize="11.5" Foreground="__DIM__"
                   TextWrapping="Wrap" Margin="0,4,0,0"/>
      </StackPanel>
    </Border>

    <TextBlock x:Name="hdrName" Grid.Row="2" Style="{StaticResource SectionHead}" Text="NEW FAMILY NAME"/>
    <TextBox x:Name="txtName" Grid.Row="3" Height="34" Margin="0,6,0,4"/>
    <TextBlock x:Name="lblNameMsg" Grid.Row="4" FontSize="11.5" Margin="0,0,0,14"
               TextWrapping="Wrap" Foreground="__STATUS_BAD__"/>

    <TextBlock Grid.Row="5" Style="{StaticResource SectionHead}" Text="SAVE THE .RFA TO"/>
    <Grid Grid.Row="6" Margin="0,6,0,16">
      <Grid.ColumnDefinitions>
        <ColumnDefinition Width="*"/>
        <ColumnDefinition Width="Auto"/>
      </Grid.ColumnDefinitions>
      <TextBox x:Name="txtFolder" Grid.Column="0" Height="34"/>
      <Button x:Name="btnFolder" Grid.Column="1" Content="Browse"
              Style="{StaticResource BtnGhost}" Margin="8,0,0,0"/>
    </Grid>

    <TextBlock Grid.Row="7" Style="{StaticResource SectionHead}" Text="FAMILY TEMPLATE (.RFT)"/>
    <Grid Grid.Row="8" Margin="0,6,0,0">
      <Grid.ColumnDefinitions>
        <ColumnDefinition Width="*"/>
        <ColumnDefinition Width="Auto"/>
      </Grid.ColumnDefinitions>
      <TextBox x:Name="txtTemplate" Grid.Column="0" Height="34"
               ToolTip="The .rft the new family is built from. A Generic Model template suits almost every case."/>
      <Button x:Name="btnTemplate" Grid.Column="1" Content="Browse"
              Style="{StaticResource BtnGhost}" Margin="8,0,0,0"/>
    </Grid>
  </Grid>
'''.replace("__STATUS_BAD__", ui.STATUS_BAD).replace("__CARD_BG__", ui.CARD_BG) \
   .replace("__CARD_BD__", ui.CARD_BD).replace("__DIM__", ui.TEXT_DIM)

_FOOTER = u'''
  <Grid>
    <Grid.RowDefinitions>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
    </Grid.RowDefinitions>
    <CheckBox x:Name="chkCategory" Grid.Row="0" Margin="0,0,8,14"
              Content="Keep the original category when the template allows it"
              ToolTip="Off, or when the category cannot host a loadable family, the family stays a Generic Model."/>
    <Grid Grid.Row="1">
      <TextBlock x:Name="lblCount" VerticalAlignment="Center" Foreground="__MUTED__"
                 FontSize="11.5" TextWrapping="Wrap" MaxWidth="300"
                 HorizontalAlignment="Left"/>
      <StackPanel HorizontalAlignment="Right" Orientation="Horizontal">
        <Button x:Name="btnOK"     Content="Convert" Style="{StaticResource BtnPrimary}" Margin="0,0,8,0"/>
        <Button x:Name="btnCancel" Content="Cancel"  Style="{StaticResource BtnGhost}"/>
      </StackPanel>
    </Grid>
  </Grid>
'''.replace("__MUTED__", ui.TEXT_MUTED)


def _ask_new(units, taken):
    """Ask once for the whole batch.

    Returns (name, folder, template, keep_category) or None. With one unit the
    family name is asked for; with several each family gets its own generated
    name and `name` comes back None.
    """
    single = len(units) == 1
    win = ui.parse(TOOL,
                   u"Rebuild the in-place geometry as a loadable family"
                   if single else
                   u"Rebuild {} shapes as loadable families".format(len(units)),
                   _BODY, _FOOTER, width=580, height=600, context=doc.Title)

    lbl_family = win.FindName("lblFamily")
    lbl_detail = win.FindName("lblDetail")
    txt_name = win.FindName("txtName")
    lbl_msg = win.FindName("lblNameMsg")
    txt_folder = win.FindName("txtFolder")
    btn_folder = win.FindName("btnFolder")
    txt_template = win.FindName("txtTemplate")
    btn_template = win.FindName("btnTemplate")
    chk_category = win.FindName("chkCategory")
    lbl_count = win.FindName("lblCount")
    btn_ok = win.FindName("btnOK")
    btn_cancel = win.FindName("btnCancel")

    total_instances = sum(u.instance_count() for u in units)
    if single:
        rep = units[0].rep
        lbl_family.Text = units[0].lead.name
        lbl_detail.Text = u"{}   |   {} instance(s) in this model".format(
            rep.category_name, total_instances)
        if len(units[0].entries) > 1:
            lbl_detail.Text += (u"\n{} in-place families have this same shape "
                                u"and become ONE loadable family."
                                .format(len(units[0].entries)))
        lbl_count.Text = u"{} solid(s) will be rebuilt".format(rep.n_solids)
        if rep.meshes:
            lbl_count.Text += (u"   |   {} mesh-only bit(s) cannot be"
                               .format(rep.meshes))
        txt_name.Text = inplace.free_name(inplace.base_name(units[0]), taken)
    else:
        n_fam = sum(len(u.entries) for u in units)
        n_shared = sum(1 for u in units if len(u.entries) > 1)
        lbl_family.Text = u"{} loadable families will be built".format(len(units))
        lbl_detail.Text = (u"From {} in-place families, {} instance(s) in this "
                           u"model.\n{} of the shapes are shared by several "
                           u"families and are built once.\nEach family is named "
                           u"after its in-place one (the common name without its "
                           u"number for shared shapes); the report lists every "
                           u"name.".format(n_fam, total_instances, n_shared))
        lbl_count.Text = u"One .rfa per family, all in the same folder"
        win.FindName("hdrName").Visibility = Visibility.Collapsed
        txt_name.Visibility = Visibility.Collapsed
        txt_name.Text = u"-"
    txt_folder.Text = inplace.default_folder(doc)
    txt_template.Text = inplace.default_template(app)
    chk_category.IsChecked = True

    state = {'result': None}

    def _validate(*_args):
        name = (txt_name.Text or u'').strip()
        folder = (txt_folder.Text or u'').strip()
        template = (txt_template.Text or u'').strip()
        problem = u''
        if not name:
            problem = u"Give the family a name."
        elif name != inplace.sanitize(name) and single:
            problem = u"That name has characters Revit will not accept."
        elif name in taken and single:
            problem = u"A family called '{}' is already in this model.".format(name)
        elif not folder or not os.path.isdir(folder):
            problem = u"That folder does not exist."
        elif not template or not os.path.isfile(template):
            problem = u"Point at a family template (.rft) that exists."
        if single:
            lbl_msg.Text = problem
        else:
            lbl_detail.Text = lbl_detail.Text.split(u"\n\n")[0] + (
                u"\n\n" + problem if problem else u"")
        btn_ok.IsEnabled = not problem

    def on_folder(_s, _e):
        dlg = FolderBrowserDialog()
        dlg.Description = "Where should the .rfa be saved?"
        start = (txt_folder.Text or u'').strip()
        if start and os.path.isdir(start):
            dlg.SelectedPath = start
        if dlg.ShowDialog() == DialogResult.OK:
            txt_folder.Text = dlg.SelectedPath
        _validate()

    def on_template(_s, _e):
        dlg = OpenFileDialog()
        dlg.Title = "Pick a family template"
        dlg.Filter = "Family template (*.rft)|*.rft"
        start = (txt_template.Text or u'').strip()
        if start and os.path.isfile(start):
            dlg.InitialDirectory = os.path.dirname(start)
        if dlg.ShowDialog() == DialogResult.OK:
            txt_template.Text = dlg.FileName
        _validate()

    def on_ok(_s, _e):
        state['result'] = ((txt_name.Text or u'').strip() if single else None,
                           (txt_folder.Text or u'').strip(),
                           (txt_template.Text or u'').strip(),
                           bool(chk_category.IsChecked))
        win.Close()

    txt_name.TextChanged += _validate
    txt_folder.TextChanged += _validate
    txt_template.TextChanged += _validate
    btn_folder.Click += on_folder
    btn_template.Click += on_template
    btn_ok.Click += on_ok
    btn_cancel.Click += lambda s, e: win.Close()

    _validate()
    if single:
        txt_name.Focus()
        txt_name.SelectAll()
    ui.show_modal(win)
    return state['result']


# -- Path B: pick the loaded family and one angle per shape ----------------------------

def _pick_symbol():
    """(family, symbol) or None."""
    fams = inplace.loadable_families(doc)
    if not fams:
        ui.alert(u"No loadable families are loaded in this project.",
                 title=TOOL, context=doc.Title)
        return None
    family = ui.pick_list(
        fams, "Pick the loadable family",
        subtitle="The already-loaded family to place in place of the in-place instances.",
        multiselect=False, name_fn=inplace.name_of, context=doc.Title)
    if family is None:
        return None
    sym_ids = list(family.GetFamilySymbolIds())
    if len(sym_ids) == 1:
        return family, doc.GetElement(sym_ids[0])
    syms = [doc.GetElement(sid) for sid in sym_ids]
    symbol = ui.pick_list(
        syms, "Pick the type",
        subtitle=u"'{}' has several types - pick the one to place."
        .format(inplace.name_of(family)),
        multiselect=False, name_fn=inplace.name_of, context=doc.Title)
    if symbol is None:
        return None
    return family, symbol


_GRID_BODY = u'''
  <Grid>
    <Grid.RowDefinitions>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="*"/>
    </Grid.RowDefinitions>
    <TextBlock Grid.Row="0" Margin="0,0,0,10" TextWrapping="Wrap" Foreground="__MUTED__"
               Text="One row per shape. Set a Rotation (degrees, counter-clockwise) for the shapes the new family has to be turned for, and leave 0 for the rest. Copies of the shape that were turned in the model follow on their own. Double-click the Rotation cell to edit."/>
    <DataGrid x:Name="grid" Grid.Row="1" IsReadOnly="False"
              AutoGenerateColumns="False" CanUserAddRows="False" SelectionMode="Extended">
      <DataGrid.Columns>
        <DataGridTextColumn Header="SHAPE"    Width="*"   Binding="{Binding Name}"   IsReadOnly="True"/>
        <DataGridTextColumn Header="COPIES"   Width="110" Binding="{Binding Copies}" IsReadOnly="True"/>
        <DataGridTextColumn Header="ROTATION" Width="110"
                            Binding="{Binding Angle, Mode=TwoWay, UpdateSourceTrigger=LostFocus}"
                            IsReadOnly="False"/>
      </DataGrid.Columns>
    </DataGrid>
  </Grid>
'''.replace("__MUTED__", ui.TEXT_MUTED)

_GRID_FOOTER = u'''
  <Grid>
    <TextBlock x:Name="lblCount" VerticalAlignment="Center" Foreground="__MUTED__"/>
    <StackPanel HorizontalAlignment="Right" Orientation="Horizontal">
      <Button x:Name="btnPlace"  Content="Place"  Style="{StaticResource BtnPrimary}" Margin="0,0,8,0"/>
      <Button x:Name="btnCancel" Content="Cancel" Style="{StaticResource BtnGhost}"/>
    </StackPanel>
  </Grid>
'''.replace("__MUTED__", ui.TEXT_MUTED)


class _AngleRow(object):
    """One shape in the angle grid. PascalCase properties for WPF binding."""

    def __init__(self, unit):
        self.unit = unit
        self._angle = u"0"
        n = len(unit.entries)
        count = u"{} cop{}".format(n, u"y" if n == 1 else u"ies")
        if unit.instance_count() > n:
            count += u" ({} inst.)".format(unit.instance_count())
        self._copies = count

    @property
    def Name(self):
        return _row_text(self.unit)

    @property
    def Copies(self):
        return self._copies

    @property
    def Angle(self):
        return self._angle

    @Angle.setter
    def Angle(self, value):
        self._angle = value if value is not None else u"0"


def _ask_angles(units, fam_name, type_name):
    """{rep key: degrees} or None."""
    subtitle = u"{} shape(s) -> {} ({})".format(len(units), fam_name, type_name)
    win = ui.parse(TOOL, subtitle, _GRID_BODY, _GRID_FOOTER, width=840,
                   height=560, context=doc.Title)
    grid = win.FindName("grid")
    rows = [_AngleRow(u) for u in units]
    col = ObservableCollection[_AngleRow]()
    for r in rows:
        col.Add(r)
    grid.ItemsSource = col
    win.FindName("lblCount").Text = u"{} instance(s) to replace".format(
        sum(u.instance_count() for u in units))
    state = {'result': None}

    def on_place(_s, _e):
        try:
            grid.CommitEdit(DataGridEditingUnit.Cell, True)
            grid.CommitEdit(DataGridEditingUnit.Row, True)
        except Exception:
            pass
        angles = {}
        for r in rows:
            try:
                angles[r.unit.rep.key] = float((r.Angle or u"0").strip())
            except Exception:
                ui.alert(u"'{}' is not a number. Type the rotation in degrees, "
                         u"for example 90 or -45.".format(r.Angle),
                         title=TOOL, context=doc.Title)
                return
        state['result'] = angles
        win.Close()

    win.FindName("btnPlace").Click += on_place
    win.FindName("btnCancel").Click += lambda s, e: win.Close()
    ui.show_modal(win)
    return state['result']


# -- Report ------------------------------------------------------------------------------

MAX_WARNINGS = 12


def _unit_lines(res, multi, family_label, angle):
    unit = res['unit']
    counts = res['counts']
    lines = []
    if len(unit.entries) > 1:
        lines.append(u"IN-PLACE   {} (+ {} identical in-place famil{})".format(
            unit.lead.name, len(unit.entries) - 1,
            u"y" if len(unit.entries) == 2 else u"ies"))
    else:
        lines.append(u"IN-PLACE   {}".format(unit.lead.name))
    if res['mode'] == 'new':
        lines.append(u"LOADABLE   {}".format(res['name']))
    else:
        lines.append(u"REPLACED BY {}   (rotation {:g} deg)".format(
            family_label, angle))
    if len(unit.entries) > 1:
        turned = sum(1 for p in unit.placements if abs(p[1]) > 1e-9)
        names = sorted([e.name for e in unit.entries], key=_natural)
        shown = u", ".join(names[:20])
        if len(names) > 20:
            shown += u", ... and {} more".format(len(names) - 20)
        lines.append(u"SAME SHAPE {} in-place families merged ({} of them turned "
                     u"about Z): {}".format(len(names), turned, shown))
    if res['mode'] == 'new' and (res['made'] or res['ok']):
        lines.append(u"SAVED TO   {}".format(res['path']))
    if res['error']:
        lines.append(u"FAILED     {}".format(res['error']))
        if res['trace'] and not multi:
            lines.append(u"")
            lines.extend(u"  " + l for l in res['trace'].splitlines())
    if res['mode'] == 'new':
        lines.append(u"")
        lines.append(u"GEOMETRY")
        lines.append(u"  solids rebuilt as free-form         {}".format(res['made']))
        lines.append(u"  solids left out                     {}".format(res['failed']))
        lines.append(u"  mesh-only pieces skipped            {}".format(res['meshes']))
    given = res['given']
    if given['phases'] or given['worksets'] or given['unjoined'] or given['joined']:
        lines.append(u"")
        lines.append(u"GIVEN      what each new instance took from its original:")
        if given['phases']:
            lines.append(u"  phase                               {}".format(
                u", ".join(sorted(given['phases']))))
        if given['worksets']:
            lines.append(u"  workset                             {}".format(
                u", ".join(sorted(given['worksets']))))
    if given['unjoined'] or given['joined']:
        lines.append(u"  geometry joins                      {} unjoined (Revit "
                     u"joined the new instance to walls or other elements the "
                     u"original was not joined to), {} joined like the "
                     u"original".format(given['unjoined'], given['joined']))
    if res['suppressed']:
        lines.append(u"  Revit warnings dismissed            {}".format(
            u"; ".join(res['suppressed'][:4])))
    if given['unset']:
        lines.append(u"  could not be given                  {}".format(
            u", ".join(sorted(given['unset']))))
    if given['options']:
        lines.append(u"  DESIGN OPTION: the originals were in {}. The new "
                     u"instances are in the main model: the API cannot put an "
                     u"instance into an option.".format(
                         u"; ".join(sorted(given['options']))))
    lines.append(u"")
    lines.append(u"INSTANCES")
    lines.append(u"  new instances placed                {}".format(counts['placed']))
    lines.append(u"  of them turned                      {}".format(counts['rotated']))
    lines.append(u"  could not be replaced               {}".format(counts['failed']))
    lines.append(u"  in-place elements deleted           {}".format(counts['deleted']))
    lines.append(u"  in-place families deleted           {} of {}".format(
        counts['family_purged'], len(unit.entries)))
    if unit.note:
        lines.append(u"")
        lines.append(u"NOTE  " + unit.note)
    if res['notes']:
        lines.append(u"")
        lines.append(u"NOTES ({})".format(len(res['notes'])))
        for n in res['notes']:
            lines.append(u"  - " + n)
    if res['warnings']:
        lines.append(u"")
        lines.append(u"WARNINGS ({})".format(len(res['warnings'])))
        for w in res['warnings'][:MAX_WARNINGS]:
            lines.append(u"  - " + w)
        if len(res['warnings']) > MAX_WARNINGS:
            lines.append(u"  - ... and {} more".format(
                len(res['warnings']) - MAX_WARNINGS))
    return lines


def _report_text(mode, results, skipped, not_run, family_label, angles, asked, deleted):
    """The plain-text report (what Copy as text puts on the clipboard)."""
    total_units = len(results) + len(not_run)
    multi = total_units > 1
    lines = []
    if multi:
        lines.append(u"{} shape{} requested".format(
            total_units, u"" if total_units == 1 else u"s"))
        lines.append(u"")
    for i, res in enumerate(results):
        if multi:
            lines.append(u"=" * 64)
            lines.append(u"SHAPE {} OF {}".format(i + 1, total_units))
            lines.append(u"")
        lines.extend(_unit_lines(res, multi, family_label,
                                 angles.get(res['unit'].rep.key, 0.0)))
        lines.append(u"")
    if not_run:
        lines.append(u"STOPPED BEFORE THESE (cancelled)")
        for unit in not_run:
            lines.append(u"  - {}".format(unit.lead.name))
        lines.append(u"")
    if skipped:
        lines.append(u"SKIPPED ({})".format(len(skipped)))
        for unit in skipped:
            lines.append(u"  - {}: {}".format(unit.rep.name, unit.skip))
        lines.append(u"")
    if any(r['counts']['placed'] for r in results) and not deleted:
        lines.append(u"THE ORIGINALS WERE KEPT" if asked else
                     u"THE ORIGINALS WERE NOT ASKED ABOUT")
        lines.append(u"  The new instances sit on top of the in-place ones.")
        lines.append(u"")
    if mode == 'new':
        lines.extend([
            u"NOT CARRIED OVER",
            u"  Parameters, dimensions, per-face materials, voids that were cutting",
            u"  other elements, and any host relationship. The new family is solid",
            u"  geometry only - the API cannot open an in-place family to get more.",
            u"",
        ])
    else:
        lines.extend([
            u"Positions are matched by bounding-box center. For rotated, asymmetric",
            u"geometry a final manual nudge may rarely be needed - verify against",
            u"the originals.",
            u"",
        ])
    lines.append(u"The model was modified but NOT saved.")
    return u"\n".join(lines)


_REPORT_KEY = TOOL + u" report"

_REPORT_BODY = u'''
  <Grid>
    <Grid.RowDefinitions>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="*"/>
    </Grid.RowDefinitions>
    <UniformGrid x:Name="tiles" Grid.Row="0" Rows="1" Margin="0,0,0,12"/>
    <ScrollViewer Grid.Row="1" VerticalScrollBarVisibility="Auto">
      <StackPanel x:Name="rows"/>
    </ScrollViewer>
  </Grid>
'''

_REPORT_FOOTER = u'''
  <Grid>
    <TextBlock x:Name="lblStatus" VerticalAlignment="Center" Foreground="__MUTED__"
               FontSize="11.5" TextTrimming="CharacterEllipsis" MaxWidth="520"
               HorizontalAlignment="Left"/>
    <StackPanel HorizontalAlignment="Right" Orientation="Horizontal">
      <Button x:Name="btnCopy"  Content="Copy as text" Style="{StaticResource BtnGhost}" Margin="0,0,8,0"/>
      <Button x:Name="btnClose" Content="Close" Style="{StaticResource BtnPrimary}"/>
    </StackPanel>
  </Grid>
'''.replace("__MUTED__", ui.TEXT_MUTED)


def _brush(hex_color):
    return BrushConverter().ConvertFromString(hex_color)


def _text(text, size=12.5, color=None, bold=False, wrap=True):
    tb = TextBlock()
    tb.Text = text
    tb.FontSize = size
    tb.Foreground = _brush(color or ui.TEXT)
    if bold:
        tb.FontWeight = FontWeights.SemiBold
    if wrap:
        tb.TextWrapping = TextWrapping.Wrap
    return tb


def _tile(number, label):
    box = Border()
    box.CornerRadius = CornerRadius(8)
    box.Background = _brush(ui.CARD_BG)
    box.BorderBrush = _brush(ui.CARD_BD)
    box.BorderThickness = Thickness(1)
    box.Padding = Thickness(14, 10, 14, 10)
    box.Margin = Thickness(0, 0, 8, 0)
    stack = StackPanel()
    stack.Children.Add(_text(number, size=22, bold=True, wrap=False))
    stack.Children.Add(_text(label, size=11.5, color=ui.TEXT_DIM, wrap=False))
    box.Child = stack
    return box


def _row_card(win, res, multi, family_label, angle, on_select, on_show, on_path):
    """One shape: mark, what became what, the numbers, Select / Show, and the
    details folded under it."""
    unit = res['unit']
    counts = res['counts']
    ok = res['ok'] and not res['error']
    warn = ok and (res['warnings'] or counts['failed'])

    card = Border()
    card.CornerRadius = CornerRadius(8)
    card.Background = _brush(ui.CARD_BG)
    card.BorderBrush = _brush(ui.CARD_BD)
    card.BorderThickness = Thickness(1)
    card.Padding = Thickness(14, 12, 14, 12)
    card.Margin = Thickness(0, 0, 0, 8)

    grid = Grid()
    for width, kind in ((28, GridUnitType.Pixel), (1, GridUnitType.Star),
                        (1, GridUnitType.Auto)):
        col = ColumnDefinition()
        col.Width = GridLength(width, kind)
        grid.ColumnDefinitions.Add(col)

    if not ok:
        glyph, color = u"\u2715", ui.STATUS_BAD
    elif warn:
        glyph, color = u"!", ui.STATUS_WARN
    else:
        glyph, color = u"\u2713", ui.STATUS_OK
    mark = _text(glyph, size=16, color=color, bold=True, wrap=False)
    mark.VerticalAlignment = VerticalAlignment.Top
    Grid.SetColumn(mark, 0)
    grid.Children.Add(mark)

    names = sorted([e.name for e in unit.entries], key=_natural)
    head = names[0] if len(names) == 1 else u"{} {} {} copies".format(
        _shape_head(unit, unit.entries), DOT, len(names))
    target = res['family_type'] or res['name'] or family_label
    body = StackPanel()
    body.Children.Add(_text(u"{}   \u2192   {}".format(head, target or u"(nothing)"),
                            size=13, bold=True))
    if ok:
        bits = [u"{} placed".format(counts['placed'])]
        if counts['rotated']:
            bits.append(u"{} turned".format(counts['rotated']))
        bits.append(u"{} failed".format(counts['failed']))
        if counts['deleted']:
            bits.append(u"{} original{} deleted".format(
                counts['deleted'], u"" if counts['deleted'] == 1 else u"s"))
        body.Children.Add(_text(u"  {}  ".format(DOT).join(bits), size=12,
                                color=ui.TEXT_DIM))
    else:
        body.Children.Add(_text(res['error'] or u"Nothing was placed.", size=12,
                                color=ui.STATUS_BAD))
    if res['given']['options']:
        body.Children.Add(_text(u"Original was in design option {}; the new "
                                u"instances are in the main model.".format(
                                    u"; ".join(sorted(res['given']['options']))),
                                size=12, color=ui.STATUS_WARN))
    if ok and counts['failed']:
        body.Children.Add(_text(u"{} could not be replaced; their originals stay "
                                u"in the model.".format(counts['failed']),
                                size=12, color=ui.STATUS_WARN))

    detail = StackPanel()
    detail.Margin = Thickness(0, 4, 0, 0)
    if res['mode'] == 'new' and res['path'] and (res['made'] or res['ok']):
        line = Grid()
        c0 = ColumnDefinition()
        c0.Width = GridLength(1, GridUnitType.Star)
        c1 = ColumnDefinition()
        c1.Width = GridLength(1, GridUnitType.Auto)
        line.ColumnDefinitions.Add(c0)
        line.ColumnDefinitions.Add(c1)
        path_text = _text(u"Saved to {}".format(res['path']), size=11.5,
                          color=ui.TEXT_DIM)
        Grid.SetColumn(path_text, 0)
        line.Children.Add(path_text)
        folder_btn = Button()
        folder_btn.Content = u"Copy path"
        folder_btn.ToolTip = u"Copies the path of the saved .rfa."
        folder_btn.Style = win.TryFindResource("BtnGhost")
        folder_btn.Margin = Thickness(8, 0, 0, 0)
        folder_btn.Click += lambda s, e, p=res['path']: on_path(p)
        Grid.SetColumn(folder_btn, 1)
        line.Children.Add(folder_btn)
        detail.Children.Add(line)
    detail.Children.Add(_text(u"\n".join(_unit_lines(res, multi, family_label, angle)),
                              size=11, color=ui.TEXT_DIM))
    exp = Expander()
    exp.Header = u"Details"
    exp.Margin = Thickness(0, 6, 0, 0)
    exp.Content = detail
    body.Children.Add(exp)
    Grid.SetColumn(body, 1)
    grid.Children.Add(body)

    if res['new_ids']:
        btns = StackPanel()
        btns.Orientation = Orientation.Horizontal
        btns.VerticalAlignment = VerticalAlignment.Top
        btns.Margin = Thickness(12, 0, 0, 0)
        for label, handler, tip in (
                (u"Select", on_select, u"Selects the new instances in the model."),
                (u"Show", on_show, u"Selects them and zooms the active view to "
                                   u"them, if that view can show them.")):
            b = Button()
            b.Content = label
            b.ToolTip = tip
            b.Style = win.TryFindResource("BtnGhost")
            b.Margin = Thickness(0, 0, 6, 0)
            b.Click += lambda s, e, h=handler, r=res: h(r)
            btns.Children.Add(b)
        Grid.SetColumn(btns, 2)
        grid.Children.Add(btns)
    card.Child = grid
    return card


def _report(mode, results, skipped, not_run, family_label, angles, asked, deleted):
    """The report: summary numbers, one card per shape (Select / Show on the new
    instances, details folded), a copy-as-text. A MODELESS window, so Select and
    Show can reach Revit through the same ExternalEvent path as the picking
    window; a modal one opened in this callback could not."""
    text = _report_text(mode, results, skipped, not_run, family_label, angles,
                        asked, deleted)
    total_units = len(results) + len(not_run)
    multi = total_units > 1
    placed = sum(r['counts']['placed'] for r in results)
    done = sum(1 for r in results if r['ok'] and not r['error'])
    bad_shapes = sum(1 for r in results if not (r['ok'] and not r['error']))
    failed_inst = sum(r['counts']['failed'] for r in results)
    if mode == 'new':
        fams = sum(1 for r in results if r['ok'] and not r['error'])
        fam_label = u"families created"
    else:
        fams = 1 if placed else 0
        fam_label = u"family used"
    subtitle = (u"Done - review before saving" if done else
                u"Nothing was replaced")

    modeless.close(_REPORT_KEY)
    win = ui.parse(TOOL, subtitle, _REPORT_BODY, _REPORT_FOOTER, width=880,
                   height=640, context=doc.Title)
    tiles = win.FindName("tiles")
    rows = win.FindName("rows")
    lbl_status = win.FindName("lblStatus")

    tiles.Children.Add(_tile(u"{} of {}".format(done, total_units), u"shapes converted"))
    tiles.Children.Add(_tile(u"{}".format(fams), fam_label))
    tiles.Children.Add(_tile(u"{}".format(placed), u"instances placed"))
    tiles.Children.Add(_tile(u"{}".format(failed_inst + bad_shapes), u"failed"))

    def _status(message):
        lbl_status.Text = message

    def _ids_job(res, zoom):
        def job(uiapp):
            try:
                uidoc_now = uiapp.ActiveUIDocument
                if uidoc_now is None or not uidoc_now.Document.Equals(doc):
                    _status(u"Switch back to this model first.")
                    return
                ids = List[DB.ElementId]()
                for eid in res['new_ids']:
                    if doc.GetElement(eid) is not None:
                        ids.Add(eid)
                if ids.Count == 0:
                    _status(u"Those instances are no longer in the model.")
                    return
                uidoc_now.Selection.SetElementIds(ids)
                if not zoom:
                    _status(u"Selected {} new instance(s).".format(ids.Count))
                    return
                _status(_zoom_to(uidoc_now, ids))
            except Exception as err:
                _status(u"Could not do that: {}".format(inplace.err_text(err)))
        return job

    def on_select(res):
        modeless.run(_ids_job(res, False), doc=None, title=TOOL)

    def on_show(res):
        modeless.run(_ids_job(res, True), doc=None, title=TOOL)

    def on_path(path):
        try:
            Clipboard.SetText(path)
            _status(u"Path copied.")
        except Exception as err:
            _status(u"Could not copy: {}".format(inplace.err_text(err)))

    for i, res in enumerate(results):
        rows.Children.Add(_row_card(win, res, multi, family_label,
                                    angles.get(res['unit'].rep.key, 0.0),
                                    on_select, on_show, on_path))

    notes = []
    if not_run:
        notes.append(u"Stopped before: " + u"; ".join(u.lead.name for u in not_run))
    if skipped:
        notes.append(u"Skipped: " + u"; ".join(
            u"{} ({})".format(u.rep.name, u.skip) for u in skipped))
    if placed and not deleted:
        notes.append(u"The originals were kept: the new instances sit on top of "
                     u"the in-place ones." if asked else
                     u"The originals were not asked about.")
    if mode == 'new':
        notes.append(u"Not carried over: parameters, dimensions, per-face "
                     u"materials, voids that cut other elements, hosting.")
    else:
        notes.append(u"Positions are matched by bounding-box center; check turned "
                     u"or asymmetric copies against the originals.")
    notes.append(u"The model was modified but NOT saved.")
    for line in notes:
        rows.Children.Add(_text(line, size=11.5, color=ui.TEXT_DIM))

    def on_copy(_s, _e):
        try:
            Clipboard.SetText(text)
            _status(u"Report copied as text.")
        except Exception as err:
            _status(u"Could not copy: {}".format(inplace.err_text(err)))

    win.FindName("btnCopy").Click += on_copy
    win.FindName("btnClose").Click += lambda s, e: win.Close()
    modeless.show(win, _REPORT_KEY, doc=doc)


def _zoom_to(uidoc_now, ids):
    """Select `ids` and zoom the ACTIVE view to them when it can show them;
    returns the status line. The view is never changed."""
    view = uidoc_now.ActiveView
    uidoc_now.Selection.SetElementIds(ids)
    try:
        seen = DB.FilteredElementCollector(doc, view.Id).WherePasses(
            DB.ElementIdSetFilter(ids)).ToElementIds()
    except Exception:
        seen = None
    if seen is None or seen.Count == 0:
        return (u"Selected {}, but the active view ({}) does not show them. "
                u"Open a view that does.".format(ids.Count, inplace.name_of(view)))
    lo = hi = None
    for eid in seen:
        bb = doc.GetElement(eid).get_BoundingBox(None)
        if bb is None:
            continue
        if lo is None:
            lo = [bb.Min.X, bb.Min.Y, bb.Min.Z]
            hi = [bb.Max.X, bb.Max.Y, bb.Max.Z]
        else:
            lo = [min(lo[i], v) for i, v in enumerate((bb.Min.X, bb.Min.Y, bb.Min.Z))]
            hi = [max(hi[i], v) for i, v in enumerate((bb.Max.X, bb.Max.Y, bb.Max.Z))]
    if lo is None:
        return u"Selected {}.".format(ids.Count)
    for uv in uidoc_now.GetOpenUIViews():
        if uv.ViewId.Equals(view.Id):
            pad = 1.0
            uv.ZoomAndCenterRectangle(DB.XYZ(lo[0] - pad, lo[1] - pad, lo[2] - pad),
                                      DB.XYZ(hi[0] + pad, hi[1] + pad, hi[2] + pad))
            return u"Selected {} and zoomed {} to them.".format(
                ids.Count, inplace.name_of(view))
    return u"Selected {}; the active view is not open to zoom.".format(ids.Count)


# -- Run ---------------------------------------------------------------------------------

def _convert(picked):
    """Everything after the list: the one question, the pickers, the conversion,
    the question about the originals. Returns the outcome for the report, or
    None when the run stops."""
    skipped = [u for u in picked if u.skip]
    units = [u for u in picked if not u.skip]
    if not units:
        ui.alert(u"Nothing can be rebuilt or replaced: " + u"; ".join(
            u"{} ({})".format(u.rep.name, u.skip) for u in skipped[:6]) +
            u". An in-place family made only of lines, symbolic geometry or "
            u"meshes has no solid to work from.",
            title=TOOL, width=520, context=doc.Title)
        return None

    inplace.HOOKS['log'] = _log
    _log(u"convert: asking the path")
    mode = _ask_mode(units)
    _log(u"convert: path answer {}".format(mode))
    if mode is None:
        return None

    folder = template = u''
    keep_category = True
    symbol = None
    family_label = u''
    angles = {}
    if mode == 'new':
        taken = inplace.family_names(doc)
        _log(u"convert: asking the family options")
        answer = _ask_new(units, taken)
        _log(u"convert: family options answered: {}".format(bool(answer)))
        if not answer:
            return None
        single_name, folder, template, keep_category = answer
        for unit in units:
            unit.name = (single_name if single_name is not None else
                         inplace.free_name(inplace.base_name(unit), taken))
            taken.add(unit.name)
    else:
        _log(u"convert: asking for the family and type")
        picked_type = _pick_symbol()
        _log(u"convert: family and type answered: {}".format(picked_type is not None))
        if picked_type is None:
            return None
        family, symbol = picked_type
        family_label = u"{} : {}".format(inplace.name_of(family),
                                         inplace.name_of(symbol))
        _log(u"convert: asking the angles")
        angles = _ask_angles(units, inplace.name_of(family),
                             inplace.name_of(symbol))
        _log(u"convert: angles answered: {}".format(angles is not None))
        if angles is None:
            return None

    results = []
    not_run = []
    calib = {'offset': None}
    with working.Working(title=_progress_title(u"Replacing"), cancellable=True,
                         pose="pack", tool=TOOL) as pb:
        inplace.HOOKS['hide'] = pb.hide
        inplace.HOOKS['show'] = pb.show
        _log(u"convert: Replacing panel up, {} shape(s)".format(len(units)))
        for i, unit in enumerate(units):
            if pb.cancelled:
                not_run = units[i:]
                break
            pb.show()
            _log(u"convert: shape {}/{} start: {}".format(i + 1, len(units),
                                                         unit.lead.name))
            pb.title = _progress_title(
                u"{}/{} - {}".format(i + 1, len(units), unit.lead.name))
            pb.update_progress(i, len(units))
            if mode == 'new':
                res = inplace.convert_new(doc, app, unit, unit.name, folder,
                                          template, keep_category)
            else:
                res = inplace.convert_existing(doc, unit, symbol,
                                               angles.get(unit.rep.key, 0.0),
                                               calib)
            results.append(res)
            _log(u"convert: shape {}/{} done: ok={} placed={} failed={}".format(
                i + 1, len(units), res['ok'], res['counts']['placed'],
                res['counts']['failed']))
        pb.update_progress(len(units), len(units))
        inplace.HOOKS['hide'] = inplace.HOOKS['show'] = None
    _log(u"convert: Replacing panel closed")

    # The one question about the originals, asked once, after the new
    # instances exist: a failed one keeps its original.
    placed = sum(r['counts']['placed'] for r in results)
    failed = sum(r['counts']['failed'] for r in results)
    asked = False
    deleted = False
    if placed:
        asked = True
        msg = (u"Placed {} instance(s).\n\nDelete the {} original in-place "
               u"instance(s) they replace? An in-place family left with no "
               u"instance is deleted too.".format(placed, placed))
        if failed:
            msg += (u"\n\n{} could not be replaced; their originals stay in the "
                    u"model (listed in the report).".format(failed))
        _log(u"convert: asking whether to delete the originals")
        answer = ui.confirm(msg, title=TOOL, yes_text="Delete originals",
                            context=doc.Title)
        _log(u"convert: delete originals answered: {}".format(answer))
        if answer:
            deleted = True
            with working.Working(title=_progress_title(u"Deleting originals"),
                                 cancellable=False, pose="tidy", tool=TOOL) as pb:
                inplace.HOOKS['hide'] = pb.hide
                for i, res in enumerate(results):
                    pb.update_progress(i, len(results))
                    inplace.delete_originals(doc, res)
                pb.update_progress(len(results), len(results))
                inplace.HOOKS['hide'] = None
            _log(u"convert: originals deleted")

    if any(not r['ok'] for r in results):
        return ('error', (mode, results, skipped, not_run, family_label, angles,
                          asked, deleted))
    return ('ok', (mode, results, skipped, not_run, family_label, angles,
                   asked, deleted))


def _run_chosen(picked):
    """The replacement for what the modeless list handed over, in the API
    context of its ExternalEvent: re-check that every copy is still there, then
    convert and report."""
    units, lost = _revalidate(picked)
    _log(u"replacement: {} shape(s) after the re-check, {} left out".format(
        len(units), len(lost)))
    if lost:
        ui.alert(u"Left out, they are no longer in the model: {}.".format(
            u"; ".join(lost[:8]) + (u"; ..." if len(lost) > 8 else u"")),
            title=TOOL, context=doc.Title)
    if not units:
        return
    outcome = _convert(units)
    _log(u"replacement: converted, outcome {}".format(
        outcome[0] if outcome is not None else None))
    if outcome is not None:
        _report(*outcome[1])


def _run():
    if doc is None or doc.IsFamilyDocument:
        ui.alert(u"Open the project that holds the in-place family and run the "
                 u"tool from there.", title=TOOL)
        return None
    if doc.IsReadOnly:
        ui.alert(u"This model is read-only, so nothing can be written to it.",
                 title=TOOL, context=doc.Title)
        return None
    # A second click while the list is open brings it to the front.
    if modeless.focus(KEY, doc=doc):
        return None

    catalogue = inplace.all_in_place(doc)
    selected = inplace.selected_in_place(doc, uidoc)
    if selected:
        # Selected instances skip the list: nothing to preview, nothing modeless.
        return _convert(_read_and_group(
            inplace.entries_from_instances(selected, catalogue)))

    if not catalogue:
        ui.alert(u"There is no Model In-Place family in this model.",
                 title=TOOL, context=doc.Title)
        return None
    _open_window(_read_and_group(inplace.entries_from_catalogue(catalogue)))
    return None


with usage.tool_run(__file__) as run:
    try:
        outcome = _run()
        if outcome is not None:
            if outcome[0] == 'error':
                run.error()
            _report(*outcome[1])
    except Exception:
        run.error()
        traceback.print_exc()

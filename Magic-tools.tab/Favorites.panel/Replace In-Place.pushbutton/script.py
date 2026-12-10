# -*- coding: utf-8 -*-
__title__ = "Replace\nIn-Place"
__author__ = 'slantis'
# One line, one literal: the pyRevit 6.x loader shows only the first string of the __doc__ line.
__doc__ = "Replaces Model In-Place families with loadable ones, either a NEW family rebuilt from the in-place geometry (an .rfa, free-form solids: the shape comes across, parameters, per-face materials, voids and hosting do not) or a family ALREADY LOADED, placed at the bounding-box center of each original. In-place copies of one shape ('Casework 1', 'Casework 2'...) are found by comparing their geometry and shown as ONE row; each shape gets one family and, for a loaded family, one rotation angle that the turned copies follow on their own. Select in-place elements first, or run with nothing selected to tick them in a tree of category > shape > copy (search, tri-state ticks, Show in model, Paste IDs); unticked copies stay out of that shape's run. The originals are deleted only if you confirm. The model is modified but NOT saved."

import os
import re
import traceback

from pyrevit import revit
from slantisui import ui
import inplace
import usage
import working

import clr
clr.AddReference("System.Windows.Forms")
from System.Collections.ObjectModel import ObservableCollection
from System.ComponentModel import INotifyPropertyChanged, PropertyChangedEventArgs
from System.Windows import FontWeights, RoutedEventHandler, Thickness, Visibility
from System.Windows.Controls import CheckBox, DataGridEditingUnit, DataGridRow
from System.Windows.Media import VisualTreeHelper
from System.Windows.Forms import (FolderBrowserDialog, OpenFileDialog,
                                  DialogResult)

doc = revit.doc
uidoc = revit.uidoc
app = revit.HOST_APP.app

TOOL = u"Replace In-Place"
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
'''.replace("__CARD_BG__", ui.CARD_BG).replace("__CARD_BD__", ui.CARD_BD) \
   .replace("__DIM__", ui.TEXT_DIM)

_PICK_FOOTER = u'''
  <Grid>
    <TextBlock x:Name="lblCount" VerticalAlignment="Center" Foreground="__MUTED__"
               FontSize="11.5" TextTrimming="CharacterEllipsis" MaxWidth="250"
               HorizontalAlignment="Left"/>
    <StackPanel HorizontalAlignment="Right" Orientation="Horizontal">
      <Button x:Name="btnShow"   Content="Show in model" Style="{StaticResource BtnGhost}" Margin="0,0,8,0"
              ToolTip="Closes this list and shows the highlighted copy in a 3D view called Replace In-Place, isolated. On a shape with copies, shows them one at a time: press again for the next. Then the list comes back as it was."/>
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


def _pick_units(units, memory, subtitle):
    """Show the tree once. `memory` keeps the ticks (entry keys), the search
    text, the open nodes and the highlighted node between openings. Returns
    ('go', units to run), ('show', unit, entry or None), ('ids', None) or None
    when cancelled."""
    win = ui.parse(TOOL, subtitle, _PICK_BODY, _PICK_FOOTER, width=780,
                   height=580, context=doc.Title)
    grid = win.FindName("grid")
    txt_filter = win.FindName("txtFilter")
    lbl_count = win.FindName("lblCount")
    btn_show = win.FindName("btnShow")
    btn_all = win.FindName("btnAll")
    btn_ids = win.FindName("btnIds")
    btn_ok = win.FindName("btnOK")
    btn_cancel = win.FindName("btnCancel")

    ticked = memory['ticked']
    state = {'result': None, 'roots': [], 'col': None}
    txt_filter.Text = memory.get('search', u'')
    total_shapes = len(units)
    total_fams = sum(len(u.placements) for u in units)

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

    def _rebuild():
        """New nodes for the current search, rebound; the highlighted node is
        kept when it is still there."""
        keep = _selected_key() or memory.get('selected')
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
        _update_count()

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

    def _save_memory():
        memory['search'] = txt_filter.Text or u''
        memory['selected'] = _selected_key()

    def on_show(_s, _e):
        node = grid.SelectedItem
        if node is None or node.kind == 'cat':
            lbl_count.Text = u"Pick a shape or a copy to show it."
            return
        _save_memory()
        if node.kind == 'copy':
            state['result'] = ('show', node.unit, node.entry)
        elif node.is_leaf():
            state['result'] = ('show', node.unit, node.entry)
        else:
            state['result'] = ('show', node.unit, None)
        win.Close()

    def on_ids(_s, _e):
        _save_memory()
        state['result'] = ('ids', None)
        win.Close()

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
        _save_memory()
        state['result'] = ('go', picked)
        win.Close()

    txt_filter.TextChanged += lambda s, e: _rebuild()
    btn_all.Click += on_all
    btn_show.Click += on_show
    btn_ids.Click += on_ids
    btn_ok.Click += on_ok
    btn_cancel.Click += lambda s, e: win.Close()
    grid.AddHandler(CheckBox.ClickEvent, RoutedEventHandler(on_check), True)
    grid.PreviewMouseLeftButtonDown += on_mouse_down

    _rebuild()
    txt_filter.Focus()
    win.ShowDialog()
    return state['result']


def _show_copy(review, memory, unit, entry):
    """Show one copy: the one asked for, or, on a shape, the next of its
    copies, one at a time and wrapping around. The list says which one is
    showing in its subtitle when it comes back."""
    entries = [p[0] for p in unit.placements]
    n = len(entries)
    if entry is not None:
        shown = entry
        idx = None
    else:
        idx = (memory['shown'].get(unit.rep.key, -1) + 1) % n
        shown = entries[idx]
    try:
        review.show(shown.instances)
    except Exception as err:
        ui.alert(u"Revit could not show it: {}".format(inplace.err_text(err)),
                 title=TOOL, context=doc.Title)
        return
    if idx is not None:
        memory['shown'][unit.rep.key] = idx
        memory['status'] = u"Showing {} {} {} of {}".format(shown.name, DOT,
                                                            idx + 1, n)
    else:
        memory['status'] = u"Showing {}".format(shown.name)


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
    win.ShowDialog()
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
    win.ShowDialog()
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
    win.ShowDialog()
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


def _report(mode, results, skipped, not_run, family_label, angles, asked, deleted):
    """Show the one report at the end."""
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

    placed = sum(r['counts']['placed'] for r in results)
    done = sum(1 for r in results if r['ok'])
    bad = sum(1 for r in results if not r['ok'])
    warn_n = sum(len(r['warnings']) + len(r['notes']) for r in results)
    if multi:
        summary = (u"{} done   |   {} placed   |   {} failed   |   {} skipped"
                   .format(done, placed, bad, len(skipped)))
        subtitle = u"Done - review before saving"
    elif results and results[0]['ok']:
        summary = u"{} placed   |   {} warning(s)".format(placed, warn_n)
        subtitle = u"Done - review before saving"
    else:
        summary = u"Failed"
        subtitle = u"Nothing was replaced"
    ui.show_report(u"\n".join(lines), title=TOOL, subtitle=subtitle,
                   summary=summary, width=700, context=doc.Title)


# -- Run ---------------------------------------------------------------------------------

def _gather(review):
    """The units to work on, or None to stop. Selected in-place instances skip
    the list; otherwise the list shows one row per shape."""
    catalogue = inplace.all_in_place(doc)
    selected = inplace.selected_in_place(doc, uidoc)
    if selected:
        return _read_and_group(inplace.entries_from_instances(selected, catalogue))

    if not catalogue:
        ui.alert(u"There is no Model In-Place family in this model.",
                 title=TOOL, context=doc.Title)
        return None

    units = _read_and_group(inplace.entries_from_catalogue(catalogue))
    # The list is a modal window, so Revit cannot navigate while it is open:
    # "Show in model" closes it, shows a copy, and opens it again with the same
    # ticks, search and category.
    memory = {'ticked': set(), 'search': u'', 'expanded': set(), 'selected': None,
              'shown': {}, 'status': u''}
    default_sub = u"Nothing was selected - tick the shapes or copies to replace"
    while True:
        answer = _pick_units(units, memory, memory['status'] or default_sub)
        if answer is None:
            return None
        action = answer[0]
        if action == 'show':
            _show_copy(review, memory, answer[1], answer[2])
            continue
        if action == 'ids':
            text = ui.ask_for_string(
                prompt=u"Paste the in-place instance Element IDs "
                       u"(separated by comma or space):",
                title=TOOL, context=doc.Title)
            if text is None or not text.strip():
                continue
            found, skipped = inplace.instances_from_ids(doc, text)
            if not found:
                msg = u"No valid in-place family instances to replace."
                if skipped:
                    msg += u"\n\nSkipped:\n" + u"\n".join(
                        u"  {} - {}".format(i, r) for i, r in skipped)
                ui.alert(msg, title=TOOL, context=doc.Title)
                continue
            by_ids = _read_and_group(inplace.entries_from_instances(found, catalogue))
            if skipped:
                ui.alert(u"{} id(s) skipped: {}".format(
                    len(skipped), u"; ".join(
                        u"{} ({})".format(i, r) for i, r in skipped[:8])),
                    title=TOOL, context=doc.Title)
            return by_ids
        return answer[1]


def _run():
    if doc is None or doc.IsFamilyDocument:
        ui.alert(u"Open the project that holds the in-place family and run the "
                 u"tool from there.", title=TOOL)
        return None
    if doc.IsReadOnly:
        ui.alert(u"This model is read-only, so nothing can be written to it.",
                 title=TOOL, context=doc.Title)
        return None

    review = inplace.Review(doc, uidoc)
    try:
        picked = _gather(review)
    finally:
        # Clear the isolate and go back to the user's view before anything is
        # placed: the new instances would be hidden by it.
        review.finish()
    if not picked:
        return None

    skipped = [u for u in picked if u.skip]
    units = [u for u in picked if not u.skip]
    if not units:
        ui.alert(u"Nothing can be rebuilt or replaced: " + u"; ".join(
            u"{} ({})".format(u.rep.name, u.skip) for u in skipped[:6]) +
            u". An in-place family made only of lines, symbolic geometry or "
            u"meshes has no solid to work from.",
            title=TOOL, width=520, context=doc.Title)
        return None

    mode = _ask_mode(units)
    if mode is None:
        return None

    folder = template = u''
    keep_category = True
    symbol = None
    family_label = u''
    angles = {}
    if mode == 'new':
        taken = inplace.family_names(doc)
        answer = _ask_new(units, taken)
        if not answer:
            return None
        single_name, folder, template, keep_category = answer
        for unit in units:
            unit.name = (single_name if single_name is not None else
                         inplace.free_name(inplace.base_name(unit), taken))
            taken.add(unit.name)
    else:
        picked_type = _pick_symbol()
        if picked_type is None:
            return None
        family, symbol = picked_type
        family_label = u"{} : {}".format(inplace.name_of(family),
                                         inplace.name_of(symbol))
        angles = _ask_angles(units, inplace.name_of(family),
                             inplace.name_of(symbol))
        if angles is None:
            return None

    results = []
    not_run = []
    calib = {'offset': None}
    with working.Working(title=_progress_title(u"Replacing"), cancellable=True,
                         pose="pack", tool=TOOL) as pb:
        for i, unit in enumerate(units):
            if pb.cancelled:
                not_run = units[i:]
                break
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
        pb.update_progress(len(units), len(units))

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
        if ui.confirm(msg, title=TOOL, yes_text="Delete originals",
                      context=doc.Title):
            deleted = True
            with working.Working(title=_progress_title(u"Deleting originals"),
                                 cancellable=False, pose="tidy", tool=TOOL) as pb:
                for i, res in enumerate(results):
                    pb.update_progress(i, len(results))
                    inplace.delete_originals(doc, res)
                pb.update_progress(len(results), len(results))

    if any(not r['ok'] for r in results):
        return ('error', (mode, results, skipped, not_run, family_label, angles,
                          asked, deleted))
    return ('ok', (mode, results, skipped, not_run, family_label, angles,
                   asked, deleted))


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

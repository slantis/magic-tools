# -*- coding: utf-8 -*-
"""Rebuild a Model In-Place family as a loadable family and swap every copy for it."""

__title__ = "In-Place\nto Loadable"
__author__ = "slantis"
__doc__ = (
    "Turns a Model In-Place family into a real loadable family (.rfa) and puts "
    "that family everywhere the in-place one was placed.\n\n"
    "How to use:\n"
    "1. Select one or more Model In-Place elements, or run with nothing "
    "selected and tick families in the list (filter by category or search; "
    "Show in model selects and zooms to the ticked ones).\n"
    "2. Choose where the .rfa files go and hit Convert. The options are asked "
    "once for the whole batch.\n"
    "3. Review the report before saving the model.\n\n"
    "WHAT IT CARRIES OVER - and what it cannot. Revit's API cannot open an "
    "in-place family for editing, so the family is not extracted: its solids "
    "are READ from the model and REBUILT as free-form geometry inside a new "
    "family document. The shape comes across exactly. Nothing else does: no "
    "parameters, no dimensions to flex, no per-face materials, no voids "
    "cutting other elements, no host relationship. The new family is a solid "
    "shape you can load, schedule and place - not a parametric family.\n\n"
    "COPIES. Every instance of the same in-place family is replaced, each one "
    "at the reference point of its own bounding box, so straight copies land "
    "where they were. A copy that was rotated or mirrored has a different "
    "bounding box: it is still replaced, and it is listed in the report as "
    "needing a look.\n\n"
    "SAME SHAPE, ONE FAMILY. Copying an in-place element makes a new in-place "
    "family, so one shape can sit in the model many times under names like "
    "'Casework 1', 'Casework 2'. Ticked families with the same geometry are "
    "checked vertex by vertex (moved or turned about Z is fine) and become ONE "
    "loadable family, placed once per copy at its own position and angle. "
    "Mirrored, tilted or different copies convert as their own family, and the "
    "report says so.\n\n"
    "The in-place family and its instances are deleted only if you tick the "
    "box. The model is modified but NOT saved."
)

import math
import os
import re
import traceback

from pyrevit import revit, DB, script
from slantisui import ui
import usage
import working

import clr
clr.AddReference("System.Windows.Forms")
from System.Collections.Generic import List
from System.Windows import Visibility, RoutedEventHandler
from System.Windows.Controls import CheckBox
from System.Windows.Forms import (FolderBrowserDialog, OpenFileDialog,
                                  DialogResult)

doc = revit.doc
uidoc = revit.uidoc
app = revit.HOST_APP.app

TOOL = u"In-Place to Loadable"

# Two instances count as "the same shape" when their bounding boxes match to
# within this, in feet (1/32").
BOX_TOL = 1.0 / 384.0

# Two in-place families are copies of one shape when their vertices line up
# to within this, in feet (about 3 mm), after a move plus a turn about Z.
MATCH_TOL = 0.01
# A horizontal edge shorter than this, or off level by more than the second
# figure, says nothing about which way a shape is turned.
MIN_EDGE = 0.05
LEVEL_TOL = 1e-4
# Above this many vertices a shape is not compared: it converts on its own.
VERTEX_LIMIT = 6000
# Longest horizontal edges tried as the "same edge" when looking for the turn.
MAX_EDGE_TRIES = 32


# -- Revit helpers -----------------------------------------------------------

def _eid(element_id):
    """ElementId -> int. Revit 2026 dropped IntegerValue in favour of Value."""
    return element_id.Value if hasattr(element_id, 'Value') else element_id.IntegerValue


def _name(el):
    try:
        return el.Name
    except Exception:
        return u''


def _is_in_place(fi):
    try:
        return bool(fi.Symbol.Family.IsInPlace)
    except Exception:
        return False


def _all_in_place():
    """{family id: (family, [instances])} for every in-place family here."""
    found = {}
    collector = (DB.FilteredElementCollector(doc)
                 .OfClass(DB.FamilyInstance)
                 .WhereElementIsNotElementType())
    for fi in collector:
        if not _is_in_place(fi):
            continue
        fam = fi.Symbol.Family
        key = _eid(fam.Id)
        if key not in found:
            found[key] = (fam, [])
        found[key][1].append(fi)
    return found


def _u(text):
    """Text -> unicode, whatever bytes a Revit or Python error carried."""
    if isinstance(text, bytes):
        return text.decode('utf-8', 'replace')
    return text


def _err(exc):
    """The message of an exception as safe unicode."""
    try:
        text = u'{}'.format(exc)
    except Exception:
        text = repr(exc)
    return _u(text)


class _Entry(object):
    """One in-place family and the instance its geometry is read from."""

    def __init__(self, family, instances, source=None):
        self.family = family
        self.instances = instances
        self.source = source if source is not None else instances[0]
        self.key = _eid(family.Id)
        self.name = _name(family)
        try:
            self.category = family.FamilyCategory
        except Exception:
            self.category = None
        try:
            self.category_name = self.category.Name
        except Exception:
            self.category_name = u'No category'
        self.box = _box(self.source)
        self.n_solids = 0
        self.meshes = 0
        self.skip = u''          # why this family cannot be converted
        self.sig = None          # shape signature, None when unreadable
        self.shape_size = 1      # families in the list with the same signature


class _Unit(object):
    """One loadable family to build, and every in-place family it replaces.

    placements: [(entry, angle in radians, placement point)], the first being
    the family the geometry is read from.
    """

    def __init__(self, rep):
        self.rep = rep
        self.placements = [(rep, 0.0, None)]
        self.note = u''
        self.name = u''

    @property
    def entries(self):
        return [p[0] for p in self.placements]

    def instance_count(self):
        return sum(len(e.instances) for e in self.entries)


def _selected_in_place():
    """The in-place instances the user had selected, in selection order."""
    try:
        ids = list(uidoc.Selection.GetElementIds())
    except Exception:
        ids = []
    found = []
    for i in ids:
        el = doc.GetElement(i)
        if isinstance(el, DB.FamilyInstance) and _is_in_place(el):
            found.append(el)
    return found


def _family_names():
    out = set()
    for f in DB.FilteredElementCollector(doc).OfClass(DB.Family):
        out.add(_name(f))
    return out


def _box(el):
    """Model-space bounding box of an element, or None."""
    try:
        return el.get_BoundingBox(None)
    except Exception:
        return None


def _ref_point(bbox):
    """Where the family origin sits: centre in plan, bottom in Z."""
    return DB.XYZ((bbox.Min.X + bbox.Max.X) / 2.0,
                  (bbox.Min.Y + bbox.Max.Y) / 2.0,
                  bbox.Min.Z)


def _extents(bbox):
    return (bbox.Max.X - bbox.Min.X,
            bbox.Max.Y - bbox.Min.Y,
            bbox.Max.Z - bbox.Min.Z)


def _same_extents(a, b):
    return all(abs(x - y) <= BOX_TOL for x, y in zip(_extents(a), _extents(b)))


def _collect_solids(element):
    """Every solid of an element, flattened out of nested geometry instances.

    Returns (solids in model coordinates, count of mesh-only bits skipped).
    """
    opts = DB.Options()
    opts.ComputeReferences = False
    opts.IncludeNonVisibleObjects = False
    opts.DetailLevel = DB.ViewDetailLevel.Fine

    solids = []
    stats = {'meshes': 0}

    def walk(geo):
        if geo is None:
            return
        for g in geo:
            if isinstance(g, DB.Solid):
                try:
                    if g.Volume > 1e-9 and g.Faces.Size > 0:
                        solids.append(g)
                except Exception:
                    pass
            elif isinstance(g, DB.GeometryInstance):
                try:
                    walk(g.GetInstanceGeometry())
                except Exception:
                    pass
            elif isinstance(g, DB.Mesh):
                stats['meshes'] += 1

    try:
        walk(element.get_Geometry(opts))
    except Exception:
        pass
    return solids, stats['meshes']


def _bic_of(category):
    """Category -> BuiltInCategory, or None when it does not map to one."""
    if category is None:
        return None
    try:
        value = _eid(category.Id)
    except Exception:
        return None
    try:
        return DB.BuiltInCategory(value)
    except Exception:
        pass
    try:
        from System import Enum
        return Enum.ToObject(DB.BuiltInCategory, value)
    except Exception:
        return None


def _sanitize(text):
    """A family name Windows and Revit will both accept."""
    clean = re.sub(r'[\\/:*?"<>|{}\[\]]', u' ', text or u'')
    clean = re.sub(r'\s+', u' ', clean).strip()
    return clean[:180] or u'Converted Family'


def _default_folder():
    try:
        folder = os.path.dirname(doc.PathName or u'')
        if folder and os.path.isdir(folder):
            return folder
    except Exception:
        pass
    return os.path.join(os.path.expanduser('~'), 'Documents')


def _default_template():
    """Best guess at a Generic Model .rft on this machine."""
    roots = []
    try:
        if app.FamilyTemplatePath:
            roots.append(app.FamilyTemplatePath)
    except Exception:
        pass
    roots.append(os.path.join(os.environ.get('PROGRAMDATA', r'C:\ProgramData'),
                              'Autodesk'))
    for root in roots:
        if not root or not os.path.isdir(root):
            continue
        hits = []
        for base, _dirs, files in os.walk(root):
            for f in files:
                if f.lower().endswith('generic model.rft'):
                    hits.append(os.path.join(base, f))
            if len(hits) > 8:
                break
        if hits:
            # Prefer the plain imperial one over the metric variant.
            hits.sort(key=lambda p: (0 if os.path.basename(p).lower() ==
                                     'generic model.rft' else 1, len(p)))
            return hits[0]
    return u''


# -- Dialog ------------------------------------------------------------------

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
    <Border Grid.Row="1" CornerRadius="8" Background="#FAF8F5" BorderBrush="#ECE9E4"
            BorderThickness="1" Padding="12,10" Margin="0,6,0,16">
      <StackPanel>
        <TextBlock x:Name="lblFamily" FontSize="13" TextWrapping="Wrap"/>
        <TextBlock x:Name="lblDetail" FontSize="11.5" Foreground="#77736C"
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
'''

_FOOTER = u'''
  <Grid>
    <Grid.RowDefinitions>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
    </Grid.RowDefinitions>
    <CheckBox x:Name="chkCategory" Grid.Row="0" Margin="0,0,8,0"
              Content="Keep the original category when the template allows it"
              ToolTip="Off, or when the category cannot host a loadable family, the family stays a Generic Model."/>
    <CheckBox x:Name="chkDelete" Grid.Row="1" Margin="0,10,8,14"
              Content="Delete the in-place family once its copies are replaced"
              ToolTip="Off leaves the in-place elements in the model, sitting on top of the new instances."/>
    <Grid Grid.Row="2">
      <TextBlock x:Name="lblCount" VerticalAlignment="Center" Foreground="#A6A199"
                 FontSize="11.5" TextWrapping="Wrap" MaxWidth="300"
                 HorizontalAlignment="Left"/>
      <StackPanel HorizontalAlignment="Right" Orientation="Horizontal">
        <Button x:Name="btnOK"     Content="Convert" Style="{StaticResource BtnPrimary}" Margin="0,0,8,0"/>
        <Button x:Name="btnCancel" Content="Cancel"  Style="{StaticResource BtnGhost}"/>
      </StackPanel>
    </Grid>
  </Grid>
'''

_BODY = _BODY.replace("__STATUS_BAD__", ui.STATUS_BAD)


def _stem(name):
    """The name without its trailing number: 'FURNITURE PAD26' -> 'FURNITURE
    PAD', 'Casework 12' -> 'Casework'. Kept as it is when nothing is left."""
    stem = re.sub(r'[\s_\-]*\d+$', u'', name or u'').strip()
    return stem or name


def _base_name(unit):
    """The name a unit's family starts from: the stem when several in-place
    families become one, the in-place name when it is one on its own."""
    return _stem(unit.rep.name) if len(unit.entries) > 1 else unit.rep.name


def _free_name(base, taken):
    """A family name not in `taken`: the base, else '<base> Loadable', else
    '<base> Loadable 2', and so on."""
    proposed = _sanitize(base)
    if proposed in taken:
        proposed = _sanitize(proposed + u' Loadable')
        suffix = 2
        while proposed in taken:
            proposed = _sanitize(base + u' Loadable ' + str(suffix))
            suffix += 1
    return proposed


def _ask(units, taken):
    """Ask once for the whole batch.

    Returns (name, folder, template, keep_category, delete_source) or None.
    With one unit the family name is asked for; with several each family gets
    its own generated name and `name` comes back None.
    """
    single = len(units) == 1
    win = ui.parse(TOOL,
                   u"Rebuild the in-place geometry as a loadable family"
                   if single else
                   u"Rebuild {} shapes as loadable families".format(len(units)),
                   _BODY, _FOOTER, width=580, height=620, context=doc.Title)

    lbl_family = win.FindName("lblFamily")
    lbl_detail = win.FindName("lblDetail")
    txt_name = win.FindName("txtName")
    lbl_msg = win.FindName("lblNameMsg")
    txt_folder = win.FindName("txtFolder")
    btn_folder = win.FindName("btnFolder")
    txt_template = win.FindName("txtTemplate")
    btn_template = win.FindName("btnTemplate")
    chk_category = win.FindName("chkCategory")
    chk_delete = win.FindName("chkDelete")
    lbl_count = win.FindName("lblCount")
    btn_ok = win.FindName("btnOK")
    btn_cancel = win.FindName("btnCancel")

    total_instances = sum(u.instance_count() for u in units)
    if single:
        rep = units[0].rep
        lbl_family.Text = rep.name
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
        txt_name.Text = _free_name(_base_name(units[0]), taken)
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
    txt_folder.Text = _default_folder()
    txt_template.Text = _default_template()
    chk_category.IsChecked = True
    chk_delete.IsChecked = True

    state = {'result': None}

    def _validate(*_args):
        name = (txt_name.Text or u'').strip()
        folder = (txt_folder.Text or u'').strip()
        template = (txt_template.Text or u'').strip()
        problem = u''
        if not name:
            problem = u"Give the family a name."
        elif name != _sanitize(name) and single:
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
                           bool(chk_category.IsChecked),
                           bool(chk_delete.IsChecked))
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


# -- The picking list ---------------------------------------------------------
#
# slantisui's pick_list cannot leave the list for a moment and come back with
# the same ticks, so the list is built here with ui.parse, the way _ask is.

_PICK_BODY = u'''
  <Grid>
    <Grid.RowDefinitions>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="*"/>
    </Grid.RowDefinitions>
    <Grid Grid.Row="0" Margin="0,0,0,12">
      <Grid.ColumnDefinitions>
        <ColumnDefinition Width="230"/>
        <ColumnDefinition Width="*"/>
      </Grid.ColumnDefinitions>
      <ComboBox x:Name="cboCategory" Grid.Column="0" Height="34"
                VerticalContentAlignment="Center" Margin="0,0,8,0"
                ToolTip="Show one category only"/>
      <TextBox x:Name="txtFilter" Grid.Column="1" Height="34"
               ToolTip="Type to filter the list"/>
    </Grid>
    <Border Grid.Row="1" CornerRadius="8" Background="#FFFFFF"
            BorderBrush="#ECE9E4" BorderThickness="1" ClipToBounds="True">
      <DataGrid x:Name="grid" AutoGenerateColumns="False"
                HeadersVisibility="None" SelectionMode="Single"
                CanUserAddRows="False" CanUserDeleteRows="False"
                CanUserSortColumns="False"
                CanUserResizeRows="False" CanUserResizeColumns="False">
        <DataGrid.Columns>
          <DataGridTemplateColumn Width="44">
            <DataGridTemplateColumn.CellTemplate>
              <DataTemplate>
                <CheckBox Style="{StaticResource BrandCheck}"
                          IsChecked="{Binding Checked, Mode=TwoWay, UpdateSourceTrigger=PropertyChanged}"
                          HorizontalAlignment="Center"/>
              </DataTemplate>
            </DataGridTemplateColumn.CellTemplate>
          </DataGridTemplateColumn>
          <DataGridTextColumn Width="*" Binding="{Binding Name}" IsReadOnly="True">
            <DataGridTextColumn.ElementStyle>
              <Style TargetType="TextBlock">
                <Setter Property="VerticalAlignment" Value="Center"/>
                <Setter Property="TextTrimming" Value="CharacterEllipsis"/>
              </Style>
            </DataGridTextColumn.ElementStyle>
          </DataGridTextColumn>
        </DataGrid.Columns>
      </DataGrid>
    </Border>
  </Grid>
'''

_PICK_FOOTER = u'''
  <Grid>
    <TextBlock x:Name="lblCount" VerticalAlignment="Center" Foreground="#A6A199"
               FontSize="11.5"/>
    <StackPanel HorizontalAlignment="Right" Orientation="Horizontal">
      <Button x:Name="btnShow"   Content="Show in model" Style="{StaticResource BtnGhost}" Margin="0,0,8,0"
              ToolTip="Closes this list, selects the ticked families in the model and zooms to them, then brings the list back as it was."/>
      <Button x:Name="btnAll"    Content="Select all" Style="{StaticResource BtnGhost}" Margin="0,0,8,0"/>
      <Button x:Name="btnOK"     Content="Continue"   Style="{StaticResource BtnPrimary}" Margin="0,0,8,0"/>
      <Button x:Name="btnCancel" Content="Cancel"     Style="{StaticResource BtnGhost}"/>
    </StackPanel>
  </Grid>
'''


class _Row(object):
    """One row: `Name` is the text shown and matched, `Checked` is bound
    TwoWay to the tick so it lives on the row."""

    def __init__(self, entry):
        self.entry = entry
        self.Name = _label(entry)
        self.Checked = False


def _pick_entries(entries, memory, subtitle):
    """Show the list once.

    `memory` keeps the ticks and the search text between openings. Returns
    ('go', ticked entries), ('show', entries to show) or None when cancelled.
    """
    from System.Collections.ObjectModel import ObservableCollection

    win = ui.parse(TOOL, subtitle, _PICK_BODY, _PICK_FOOTER, width=700,
                   height=580, context=doc.Title)
    grid = win.FindName("grid")
    txt_filter = win.FindName("txtFilter")
    cbo_category = win.FindName("cboCategory")
    lbl_count = win.FindName("lblCount")
    btn_show = win.FindName("btnShow")
    btn_all = win.FindName("btnAll")
    btn_ok = win.FindName("btnOK")
    btn_cancel = win.FindName("btnCancel")

    rows = [_Row(e) for e in entries]
    for row in rows:
        row.Checked = row.entry.key in memory['ticked']
    state = {'result': None, 'visible': rows}
    txt_filter.Text = memory.get('search', u'')

    # The categories present, with their counts, first one being "all".
    counts = {}
    for e in entries:
        counts[e.category_name] = counts.get(e.category_name, 0) + 1
    names = sorted(counts, key=lambda n: n.lower())
    categories = [None] + names
    cbo_category.Items.Add(u"All categories ({})".format(len(entries)))
    for n in names:
        cbo_category.Items.Add(u"{} ({})".format(n, counts[n]))
    cbo_category.SelectedIndex = (categories.index(memory.get('category'))
                                  if memory.get('category') in categories else 0)

    def _save_memory():
        memory['ticked'] = set(r.entry.key for r in rows if r.Checked)
        memory['search'] = txt_filter.Text or u''
        memory['category'] = categories[max(cbo_category.SelectedIndex, 0)]

    def _update_count():
        ticked = sum(1 for r in rows if r.Checked)
        lbl_count.Text = u"{} selected   |   {} of {} shown".format(
            ticked, len(state['visible']), len(rows))
        pickable = [r for r in state['visible'] if not r.entry.skip]
        btn_all.Content = u"Clear all" if (pickable and all(
            r.Checked for r in pickable)) else u"Select all"

    def _refresh():
        q = (txt_filter.Text or u'').strip().lower()
        cat = categories[max(cbo_category.SelectedIndex, 0)]
        state['visible'] = [r for r in rows
                            if (cat is None or r.entry.category_name == cat)
                            and (not q or q in r.Name.lower())]
        col = ObservableCollection[object]()
        for r in state['visible']:
            col.Add(r)
        grid.ItemsSource = col
        _update_count()

    def on_all(_s, _e):
        pickable = [r for r in state['visible'] if not r.entry.skip]
        turn_on = not (pickable and all(r.Checked for r in pickable))
        for r in pickable:
            r.Checked = turn_on
        _refresh()   # rebinds the rows so the ticks redraw

    def on_check(_s, _e):
        # CheckBox.ClickEvent and not Checked/Unchecked: those also fire while
        # WPF draws virtualized rows, which would miscount on scroll.
        _update_count()

    def on_show(_s, _e):
        picked = [r.entry for r in rows if r.Checked]
        if not picked and grid.SelectedItem is not None:
            picked = [grid.SelectedItem.entry]
        if not picked:
            return
        _save_memory()
        state['result'] = ('show', picked)
        win.Close()

    def on_ok(_s, _e):
        picked = [r.entry for r in rows if r.Checked]
        if not picked:
            return
        _save_memory()
        state['result'] = ('go', picked)
        win.Close()

    txt_filter.TextChanged += lambda s, e: _refresh()
    cbo_category.SelectionChanged += lambda s, e: _refresh()
    btn_all.Click += on_all
    btn_show.Click += on_show
    btn_ok.Click += on_ok
    btn_cancel.Click += lambda s, e: win.Close()
    grid.AddHandler(CheckBox.ClickEvent, RoutedEventHandler(on_check), True)

    _refresh()
    txt_filter.Focus()
    win.ShowDialog()
    return state['result']


def _show_in_model(entries):
    """Select the instances of these families and zoom to them. Returns an
    error text, or u'' when it worked."""
    ids = List[DB.ElementId]()
    for entry in entries:
        for fi in entry.instances:
            ids.Add(fi.Id)
    try:
        uidoc.Selection.SetElementIds(ids)
        uidoc.ShowElements(ids)
    except Exception as err:
        return _err(err)
    return u''


# -- Build the family --------------------------------------------------------

def _build_family(solids, origin, template, rfa_path, category, keep_category):
    """Rebuild the solids in a new family document and save it as an .rfa."""
    notes = []
    made = 0
    failed = 0

    fam_doc = app.NewFamilyDocument(template)
    if fam_doc is None:
        raise Exception(u"Revit could not create a family from:\n" + template)

    try:
        shift = DB.Transform.CreateTranslation(origin.Negate())
        t = DB.Transaction(fam_doc, "Rebuild in-place geometry")
        t.Start()
        try:
            if keep_category:
                bic = _bic_of(category)
                if bic is None:
                    notes.append(u"The original category does not map to a "
                                 u"family category - stayed Generic Model.")
                else:
                    try:
                        target = fam_doc.Settings.Categories.get_Item(bic)
                        fam_doc.OwnerFamily.FamilyCategory = target
                    except Exception:
                        notes.append(u"'{}' cannot host a loadable family - "
                                     u"stayed Generic Model."
                                     .format(_name(category) or u'that category'))

            for solid in solids:
                local = None
                try:
                    local = DB.SolidUtils.CreateTransformed(solid, shift)
                except Exception:
                    try:
                        local = DB.SolidUtils.CreateTransformed(
                            DB.SolidUtils.Clone(solid), shift)
                    except Exception:
                        local = None
                if local is None:
                    failed += 1
                    continue
                try:
                    DB.FreeFormElement.Create(fam_doc, local)
                    made += 1
                except Exception:
                    failed += 1
            t.Commit()
        except Exception:
            if t.HasStarted() and not t.HasEnded():
                t.RollBack()
            raise

        if made == 0:
            raise Exception(u"None of the solids could be rebuilt as free-form "
                            u"geometry, so there is nothing to save.")

        opts = DB.SaveAsOptions()
        opts.OverwriteExistingFile = True
        opts.MaximumBackups = 1
        fam_doc.SaveAs(rfa_path, opts)
    finally:
        try:
            fam_doc.Close(False)
        except Exception:
            pass

    if failed:
        notes.append(u"{} solid(s) could not be rebuilt and were left out."
                     .format(failed))
    return made, failed, notes


def _find_family(name):
    for f in DB.FilteredElementCollector(doc).OfClass(DB.Family):
        if _name(f) == name:
            return f
    return None


def _replace(unit, new_family, delete_source):
    """Place the loadable family where each in-place instance was.

    Instances of a confirmed copy go at the point and angle worked out for
    it; any further instance of the same in-place family goes at the
    reference point of its own bounding box.
    """
    counts = {'placed': 0, 'failed': 0, 'deleted': 0, 'family_purged': 0}
    warn = []

    symbol_ids = list(new_family.GetFamilySymbolIds())
    if not symbol_ids:
        raise Exception(u"The loaded family came in without a single type.")
    symbol = doc.GetElement(symbol_ids[0])

    # (entry, instance, point, angle, bounding box matched the source's)
    targets = []
    for entry, angle, point in unit.placements:
        for fi in entry.instances:
            if point is not None and _eid(fi.Id) == _eid(entry.source.Id):
                targets.append((entry, fi, point, angle, True))
                continue
            bbox = _box(fi)
            if bbox is None:
                counts['failed'] += 1
                warn.append(u"Element {} has no bounding box - not replaced."
                            .format(_eid(fi.Id)))
                continue
            targets.append((entry, fi, _ref_point(bbox), 0.0,
                            _same_extents(bbox, entry.box)))

    t = DB.Transaction(doc, "Replace in-place with loadable family")
    t.Start()
    try:
        if not symbol.IsActive:
            symbol.Activate()
            doc.Regenerate()

        placed_ok = {}
        for entry, fi, point, angle, same in targets:
            try:
                new_inst = doc.Create.NewFamilyInstance(
                    point, symbol, DB.Structure.StructuralType.NonStructural)
                if abs(angle) > 1e-9:
                    axis = DB.Line.CreateBound(
                        point, DB.XYZ(point.X, point.Y, point.Z + 1.0))
                    DB.ElementTransformUtils.RotateElement(
                        doc, new_inst.Id, axis, angle)
                counts['placed'] += 1
                placed_ok.setdefault(entry.key, []).append(fi)
                if not same:
                    warn.append(u"Element {} had a different bounding box - it "
                                u"was probably rotated or mirrored, so check "
                                u"its orientation.".format(_eid(fi.Id)))
            except Exception as err:
                counts['failed'] += 1
                warn.append(u"Element {} could not be replaced: {}"
                            .format(_eid(fi.Id), _err(err)))

        if delete_source:
            for entry in unit.entries:
                deleted_here = 0
                for fi in placed_ok.get(entry.key, []):
                    try:
                        doc.Delete(fi.Id)
                        counts['deleted'] += 1
                        deleted_here += 1
                    except Exception:
                        warn.append(u"Element {} could not be deleted - the new "
                                    u"instance is sitting on top of it."
                                    .format(_eid(fi.Id)))
                if deleted_here == len(entry.instances):
                    try:
                        doc.Delete(entry.family.Id)
                        counts['family_purged'] += 1
                    except Exception:
                        warn.append(u"The in-place family '{}' is still in the "
                                    u"model - purge it by hand.".format(entry.name))
        t.Commit()
    except Exception:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        raise

    return counts, warn


def _convert_unit(unit, new_name, folder, template, keep_category, delete_source):
    """Build, load and swap one loadable family. Never raises: a failure comes
    back in the result so the next family can still run."""
    rep = unit.rep
    rfa_path = os.path.join(folder, new_name + u'.rfa')
    res = {'unit': unit, 'name': new_name, 'path': rfa_path, 'ok': False,
           'error': u'', 'trace': u'', 'made': 0, 'failed': 0, 'meshes': 0,
           'notes': [], 'warnings': [],
           'counts': {'placed': 0, 'failed': 0, 'deleted': 0,
                      'family_purged': 0}}

    solids, meshes = _collect_solids(rep.source)
    res['meshes'] = meshes
    if not solids:
        res['error'] = (u"No solid geometry came back from '{}'. An in-place "
                        u"family made only of lines, symbolic geometry or "
                        u"meshes cannot be rebuilt as a loadable family."
                        .format(rep.name))
        if meshes:
            res['error'] += (u" {} mesh-only piece(s) were found - meshes have "
                             u"no free-form equivalent in the API.".format(meshes))
        return res

    try:
        made, failed, notes = _build_family(solids, _ref_point(rep.box), template,
                                            rfa_path, rep.category, keep_category)
    except Exception as err:
        res['error'] = (u"The family could not be built, nothing was changed: {}"
                        .format(_err(err)))
        res['trace'] = _u(traceback.format_exc())
        return res
    res['made'], res['failed'], res['notes'] = made, failed, notes

    # One undo step for the whole conversion: the load and the swap are
    # two transactions inside this group.
    group = DB.TransactionGroup(doc, "In-Place to Loadable")
    group.Start()
    try:
        # LoadFamily needs an open transaction. Without one it returns False
        # and raises nothing, so the .rfa was written and never came back into
        # the model (checked in Revit 2026: False outside a transaction, True
        # inside one).
        t_load = DB.Transaction(doc, "Load family")
        t_load.Start()
        try:
            loaded = bool(doc.LoadFamily(rfa_path))
            t_load.Commit()
        except Exception:
            loaded = False
            if t_load.GetStatus() == DB.TransactionStatus.Started:
                t_load.RollBack()

        new_family = _find_family(new_name)
        if not loaded or new_family is None:
            group.RollBack()
            res['error'] = (u"The family was written to {} but Revit did not "
                            u"load it back into the model. Load it by hand and "
                            u"place it yourself.".format(rfa_path))
            return res

        try:
            res['counts'], res['warnings'] = _replace(unit, new_family,
                                                      delete_source)
            res['ok'] = True
        except Exception as err:
            # The family stays loaded, as the report says; only the swap
            # rolled back.
            res['error'] = (u"The .rfa was saved and loaded, but the swap rolled "
                            u"back: {}".format(_err(err)))
            res['trace'] = _u(traceback.format_exc())
        group.Assimilate()
    except Exception as err:
        if group.GetStatus() == DB.TransactionStatus.Started:
            group.RollBack()
        res['ok'] = False
        res['error'] = u"Unexpected error: {}".format(_err(err))
        res['trace'] = _u(traceback.format_exc())
    return res


# -- Report ------------------------------------------------------------------

MAX_WARNINGS = 12


def _unit_lines(res, multi):
    unit = res['unit']
    rep = unit.rep
    counts = res['counts']
    lines = []
    if len(unit.entries) > 1:
        lines.append(u"IN-PLACE   {} (+ {} identical in-place famil{})".format(
            rep.name, len(unit.entries) - 1,
            u"y" if len(unit.entries) == 2 else u"ies"))
    else:
        lines.append(u"IN-PLACE   {}".format(rep.name))
    lines.append(u"LOADABLE   {}".format(res['name']))
    if len(unit.entries) > 1:
        turned = sum(1 for p in unit.placements if abs(p[1]) > 1e-9)
        names = [e.name for e in unit.entries]
        shown = u", ".join(names[:20])
        if len(names) > 20:
            shown += u", ... and {} more".format(len(names) - 20)
        lines.append(u"SAME SHAPE {} in-place families merged ({} of them turned "
                     u"about Z): {}".format(len(names), turned, shown))
    if res['made'] or res['ok']:
        lines.append(u"SAVED TO   {}".format(res['path']))
    if res['error']:
        lines.append(u"FAILED     {}".format(res['error']))
        if res['trace'] and not multi:
            lines.append(u"")
            lines.extend(u"  " + l for l in res['trace'].splitlines())
    lines.append(u"")
    lines.append(u"GEOMETRY")
    lines.append(u"  solids rebuilt as free-form         {}".format(res['made']))
    lines.append(u"  solids left out                     {}".format(res['failed']))
    lines.append(u"  mesh-only pieces skipped            {}".format(res['meshes']))
    lines.append(u"")
    lines.append(u"INSTANCES")
    lines.append(u"  new family placed                   {}".format(counts['placed']))
    lines.append(u"  could not be replaced               {}".format(counts['failed']))
    lines.append(u"  in-place elements deleted           {}".format(counts['deleted']))
    if len(unit.entries) > 1:
        lines.append(u"  in-place families purged            {} of {}".format(
            counts['family_purged'], len(unit.entries)))
    else:
        lines.append(u"  in-place family purged              {}".format(
            u"yes" if counts['family_purged'] else u"no"))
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


def _report(results, skipped, not_run):
    """Show the one report at the end. results: _convert_unit results."""
    multi = len(results) + len(not_run) > 1
    lines = []
    if multi:
        lines.append(u"{} loadable famil{} requested".format(
            len(results) + len(not_run),
            u"y" if len(results) + len(not_run) == 1 else u"ies"))
        lines.append(u"")
    for i, res in enumerate(results):
        if multi:
            lines.append(u"=" * 64)
            lines.append(u"SHAPE {} OF {}".format(i + 1, len(results) + len(not_run)))
            lines.append(u"")
        lines.extend(_unit_lines(res, multi))
        lines.append(u"")
    if not_run:
        lines.append(u"STOPPED BEFORE THESE (cancelled)")
        for unit in not_run:
            lines.append(u"  - {}".format(unit.rep.name))
        lines.append(u"")
    if skipped:
        lines.append(u"SKIPPED ({})".format(len(skipped)))
        for entry in skipped:
            lines.append(u"  - {}: {}".format(entry.name, entry.skip))
        lines.append(u"")
    lines.extend([
        u"NOT CARRIED OVER",
        u"  Parameters, dimensions, per-face materials, voids that were cutting",
        u"  other elements, and any host relationship. The new family is solid",
        u"  geometry only - the API cannot open an in-place family to get more.",
        u"",
        u"The model was modified but NOT saved.",
    ])

    placed = sum(r['counts']['placed'] for r in results)
    made = sum(r['made'] for r in results)
    built = sum(1 for r in results if r['ok'])
    bad = sum(1 for r in results if not r['ok'])
    warn_n = sum(len(r['warnings']) + len(r['notes']) for r in results)
    if multi:
        summary = (u"{} built   |   {} placed   |   {} failed   |   {} skipped"
                   .format(built, placed, bad, len(skipped)))
        subtitle = u"Done - review before saving"
    elif results and results[0]['ok']:
        summary = u"{} placed   |   {} solid(s)   |   {} warning(s)".format(
            placed, made, warn_n)
        subtitle = u"Done - review before saving"
    else:
        summary = u"Failed"
        subtitle = u"Nothing was converted"
    ui.show_report(u"\n".join(lines), title=TOOL, subtitle=subtitle,
                   summary=summary, width=700, context=doc.Title)


# -- Run ---------------------------------------------------------------------

def _progress_title(text):
    """pyRevit only takes a byte str as a progress title, and formats it, so
    braces from the model are escaped."""
    safe = text.replace(u"{", u"{{").replace(u"}", u"}}")
    return safe.encode('ascii', 'replace')


def _sign(entry):
    """Read the geometry of one family: whether it can be converted at all,
    and its signature. The signature does not change when the shape is moved,
    rotated or mirrored: category, solid count, face count, edge count, total
    volume (3 decimals) and total surface area (2 decimals)."""
    if entry.box is None:
        entry.skip = u"no bounding box, so there is no reliable origin"
        return
    solids, meshes = _collect_solids(entry.source)
    entry.meshes = meshes
    entry.n_solids = len(solids)
    if not solids:
        entry.skip = u"no solid geometry (lines, symbolic or mesh-only)"
        return
    try:
        entry.sig = (entry.category_name, len(solids),
                     sum(sd.Faces.Size for sd in solids),
                     sum(sd.Edges.Size for sd in solids),
                     round(sum(sd.Volume for sd in solids), 3),
                     round(sum(sd.SurfaceArea for sd in solids), 2))
    except Exception:
        entry.sig = None


def _count_shapes(entries):
    """Fill shape_size: how many families of the list share each signature."""
    tally = {}
    for e in entries:
        if e.sig is not None:
            tally[e.sig] = tally.get(e.sig, 0) + 1
    for e in entries:
        e.shape_size = tally.get(e.sig, 1) if e.sig is not None else 1


# -- Same shape, found again --------------------------------------------------

def _shape_data(entry):
    """What the comparison needs of one family: its vertices, the volume
    centroid and its horizontal edges as (length, direction), longest first.
    None when it cannot be read or is too big to compare."""
    solids, _meshes = _collect_solids(entry.source)
    if not solids:
        return None
    verts = []
    horizontal = []
    weight = 0.0
    cx = cy = cz = 0.0
    try:
        for solid in solids:
            vol = solid.Volume
            c = solid.ComputeCentroid()
            cx += c.X * vol
            cy += c.Y * vol
            cz += c.Z * vol
            weight += vol
            for edge in solid.Edges:
                crv = edge.AsCurve()
                a = crv.GetEndPoint(0)
                b = crv.GetEndPoint(1)
                verts.append((a.X, a.Y, a.Z))
                verts.append((b.X, b.Y, b.Z))
                if isinstance(crv, DB.Line):
                    dx, dy, dz = b.X - a.X, b.Y - a.Y, b.Z - a.Z
                    length = math.sqrt(dx * dx + dy * dy)
                    if length > MIN_EDGE and abs(dz) <= LEVEL_TOL:
                        horizontal.append((length, math.atan2(dy, dx)))
            if len(verts) > VERTEX_LIMIT:
                return None
    except Exception:
        return None
    if weight <= 0:
        return None
    horizontal.sort(reverse=True)
    return {'verts': verts, 'centroid': (cx / weight, cy / weight, cz / weight),
            'horizontal': horizontal, 'grid': None}


def _grid_of(points):
    """Points in a hash of MATCH_TOL-sized cells, for nearest-point checks."""
    grid = {}
    for p in points:
        key = (int(math.floor(p[0] / MATCH_TOL)), int(math.floor(p[1] / MATCH_TOL)),
               int(math.floor(p[2] / MATCH_TOL)))
        grid.setdefault(key, []).append(p)
    return grid


def _has_near(grid, x, y, z):
    ix = int(math.floor(x / MATCH_TOL))
    iy = int(math.floor(y / MATCH_TOL))
    iz = int(math.floor(z / MATCH_TOL))
    limit = MATCH_TOL * MATCH_TOL
    for i in (ix - 1, ix, ix + 1):
        for j in (iy - 1, iy, iy + 1):
            for k in (iz - 1, iz, iz + 1):
                for p in grid.get((i, j, k), ()):
                    if ((p[0] - x) ** 2 + (p[1] - y) ** 2 +
                            (p[2] - z) ** 2) <= limit:
                        return True
    return False


def _turned(point, centre, angle, target):
    """`point`, turned by `angle` about the vertical through `centre`, then
    moved so `centre` lands on `target`."""
    ca, sa = math.cos(angle), math.sin(angle)
    dx, dy = point[0] - centre[0], point[1] - centre[1]
    return (target[0] + dx * ca - dy * sa,
            target[1] + dx * sa + dy * ca,
            target[2] + point[2] - centre[2])


def _candidate_angles(rep, mem):
    """Angles to try, in order: the one that lines the longest horizontal
    edge of the representative up with each equally long edge of the member,
    each followed by +90, +180 and +270 degrees, then 0/90/180/270."""
    full = 2.0 * math.pi
    out = []

    def add(angle):
        angle = angle % full
        for other in out:
            d = abs(angle - other)
            if min(d, full - d) < 1e-4:
                return
        out.append(angle)

    if rep['horizontal'] and mem['horizontal']:
        top_len, top_dir = rep['horizontal'][0]
        ties = []
        for length, direction in mem['horizontal']:
            if length < top_len - MATCH_TOL:
                break
            if length <= top_len + MATCH_TOL:
                ties.append(direction)
        for direction in ties[:MAX_EDGE_TRIES]:
            for k in range(4):
                add(direction - top_dir + k * math.pi / 2.0)
    for k in range(4):
        add(k * math.pi / 2.0)
    return out


def _vertices_match(rep, mem, angle):
    """True when turning the representative by `angle` and moving it onto the
    member puts every vertex within MATCH_TOL of a vertex of the other, both
    ways round."""
    if mem['grid'] is None:
        mem['grid'] = _grid_of(mem['verts'])
    moved = []
    for v in rep['verts']:
        q = _turned(v, rep['centroid'], angle, mem['centroid'])
        if not _has_near(mem['grid'], q[0], q[1], q[2]):
            return False
        moved.append(q)
    back = _grid_of(moved)
    for v in mem['verts']:
        if not _has_near(back, v[0], v[1], v[2]):
            return False
    return True


def _find_turn(rep, mem):
    """The turn about Z (radians) that carries the representative onto the
    member, or None when there is none: a mirrored copy, a tilted one, or a
    shape that only looked the same."""
    for angle in _candidate_angles(rep, mem):
        if _vertices_match(rep, mem, angle):
            return angle if angle <= math.pi else angle - 2.0 * math.pi
    return None


def _build_units(entries, tick=None):
    """Group the families by signature, then confirm each candidate against
    the group's representative by its geometry. Whatever does not match
    becomes a family of its own, so it never gets a wrong shape."""
    by_sig = {}
    order = []
    for e in entries:
        if e.sig not in by_sig:
            by_sig[e.sig] = []
            order.append(e.sig)
        by_sig[e.sig].append(e)

    units = []
    for sig in order:
        pending = list(by_sig[sig])
        later_round = False
        while pending:
            rep = pending.pop(0)
            unit = _Unit(rep)
            units.append(unit)
            if tick:
                tick(rep)
            if later_round:
                unit.note = (u"Its shape signature matched other families, but "
                             u"its geometry did not line up with them (mirrored, "
                             u"tilted or just different), so it was converted "
                             u"as its own family.")
            if not pending:
                break
            rep_shape = _shape_data(rep) if sig is not None else None
            if rep_shape is None:
                for other in pending:
                    nxt = _Unit(other)
                    nxt.note = (u"Could not be compared with the families that "
                                u"share its signature, so it was converted as "
                                u"its own family.")
                    units.append(nxt)
                    if tick:
                        tick(other)
                break
            leftover = []
            origin = _ref_point(rep.box)
            origin = (origin.X, origin.Y, origin.Z)
            for other in pending:
                if tick:
                    tick(other)
                mem_shape = _shape_data(other)
                angle = _find_turn(rep_shape, mem_shape) if mem_shape else None
                if angle is None:
                    leftover.append(other)
                    continue
                # Where the new family's origin goes so the copy lands exactly
                # on the member: the origin, turned and moved like everything else.
                q = _turned(origin, rep_shape['centroid'], angle,
                            mem_shape['centroid'])
                unit.placements.append((other, angle, DB.XYZ(q[0], q[1], q[2])))
            pending = leftover
            later_round = True
    return units


def _label(entry):
    text = u"{}   -   {}".format(entry.name, entry.category_name)
    if entry.shape_size > 1:
        text += u"   (same shape as {} other{})".format(
            entry.shape_size - 1, u"" if entry.shape_size == 2 else u"s")
    if len(entry.instances) > 1:
        text += u"   ({} instances)".format(len(entry.instances))
    if entry.skip:
        text += u"   [{}]".format(entry.skip)
    return text


with usage.tool_run(__file__) as run:
    try:
        if doc is None or doc.IsFamilyDocument:
            ui.alert(u"Open the project that holds the in-place family and run the "
                     u"tool from there.", title=TOOL)
            script.exit()

        if doc.IsReadOnly:
            ui.alert(u"This model is read-only, so nothing can be written to it.",
                     title=TOOL, context=doc.Title)
            script.exit()

        selected = _selected_in_place()
        if not selected:
            catalogue = _all_in_place()
            if not catalogue:
                ui.alert(u"There is no Model In-Place family in this model.",
                         title=TOOL, context=doc.Title)
                script.exit()

            entries = [_Entry(f, i) for f, i in catalogue.values()]
            entries.sort(key=lambda e: (e.category_name.lower(),
                                         _stem(e.name).lower(), e.name.lower()))
            with working.Working(title=_progress_title(u"Reading geometry"),
                                 cancellable=False, pose="inspect", tool=TOOL) as pb:
                for i, entry in enumerate(entries):
                    pb.update_progress(i, len(entries))
                    _sign(entry)
                pb.update_progress(len(entries), len(entries))
            _count_shapes(entries)
            # The list is a modal window, so Revit cannot navigate while it is
            # open: "Show in model" closes it, shows, and opens it again with
            # the same ticks and search.
            memory = {'ticked': set(), 'search': u'', 'category': None}
            picked = None
            while True:
                answer = _pick_entries(entries, memory,
                                       u"Nothing was selected - tick the in-place "
                                       u"families to convert")
                if answer is None:
                    break
                action, chosen = answer
                if action == 'show':
                    problem = _show_in_model(chosen)
                    if problem:
                        ui.alert(u"Revit could not show them: {}".format(problem),
                                 title=TOOL, context=doc.Title)
                    continue
                picked = chosen
                break
            if not picked:
                script.exit()
        else:
            # Something in-place was selected: skip the list and convert the
            # families of the selected instances, one or several.
            catalogue = _all_in_place()
            picked = []
            seen = {}
            for fi in selected:
                family = fi.Symbol.Family
                key = _eid(family.Id)
                if key in seen:
                    continue
                instances = catalogue.get(key, (family, [fi]))[1]
                entry = _Entry(family, instances, fi)
                seen[key] = entry
                picked.append(entry)
            for entry in picked:
                _sign(entry)
            _count_shapes(picked)

        skipped = [e for e in picked if e.skip]
        todo = [e for e in picked if not e.skip]
        if not todo:
            if len(picked) == 1:
                message = (u"Nothing can be rebuilt from '{}': {}. An in-place "
                           u"family made only of lines, symbolic geometry or "
                           u"meshes cannot become a loadable family."
                           .format(picked[0].name, picked[0].skip))
            else:
                message = (u"None of the ticked families has geometry that can "
                           u"be rebuilt.")
            ui.alert(message, title=TOOL, width=520, context=doc.Title)
            script.exit()

        # Same signature is only a candidate: each one is confirmed against
        # the group's first family by its geometry before it is merged.
        if len(todo) > 1:
            done = [0]
            with working.Working(title=_progress_title(u"Comparing shapes"),
                                 cancellable=False, pose="inspect", tool=TOOL) as pb:
                def _tick(_entry):
                    done[0] += 1
                    pb.update_progress(min(done[0], len(todo)), len(todo))
                units = _build_units(todo, _tick)
        else:
            units = _build_units(todo)
        taken = _family_names()
        answer = _ask(units, taken)
        if not answer:
            script.exit()
        single_name, folder, template, keep_category, delete_source = answer

        for unit in units:
            if single_name is not None:
                unit.name = single_name
            else:
                unit.name = _free_name(_base_name(unit), taken)
            taken.add(unit.name)

        results = []
        not_run = []
        if len(units) == 1:
            results.append(_convert_unit(units[0], units[0].name, folder,
                                         template, keep_category, delete_source))
        else:
            with working.Working(title=_progress_title(u"Converting"),
                                 cancellable=True, pose="pack", tool=TOOL) as pb:
                for i, unit in enumerate(units):
                    if pb.cancelled:
                        not_run = units[i:]
                        break
                    pb.title = _progress_title(
                        u"{}/{} - {}".format(i + 1, len(units), unit.rep.name))
                    pb.update_progress(i, len(units))
                    results.append(_convert_unit(unit, unit.name, folder, template,
                                                keep_category, delete_source))
                pb.update_progress(len(units), len(units))

        if any(not r['ok'] for r in results):
            run.error()
        _report(results, skipped, not_run)
    except Exception:
        run.error()
        traceback.print_exc()

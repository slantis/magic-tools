# -*- coding: utf-8 -*-
__title__ = "Replace\nIn-Place"
__author__ = 'slantis'
# One line, one literal: the pyRevit 6.x loader shows only the first string of
# the __doc__ line.
__doc__ = "Replaces in-place family instances with an already-loaded loadable family at the same position. Pick the in-place instances (the selection, a list of every in-place instance in the model, or pasted IDs) and the target family/type; the tool matches each new instance to the bounding-box center of the original, lets you set a rotation per instance, and optionally deletes the originals."

import re, traceback
from math import radians

import clr
clr.AddReference('RevitAPI')
clr.AddReference('RevitAPIUI')
clr.AddReference('PresentationFramework')

from Autodesk.Revit.DB import (
    Transaction, FilteredElementCollector, Family, FamilyInstance,
    ElementId, ElementTransformUtils, XYZ, Line, BuiltInParameter,
)
from Autodesk.Revit.DB.Structure import StructuralType
from System.Collections.Generic import List
from System.Collections.ObjectModel import ObservableCollection
from System.Windows.Controls import CheckBox, DataGridEditingUnit
from System.Windows import RoutedEventHandler

from slantisui import ui
import usage

def _make_eid(val):
    # ElementId(int) compat Revit 2022-2026: 2026 dropped the Int32 ctor and a
    # bare Python int is ambiguous (BuiltInParameter/BuiltInCategory/Int64)
    from System import Int64, Int32
    try:
        return ElementId(Int64(val))
    except Exception:
        return ElementId(Int32(val))


def _id_val(eid):
    # ElementId value compat Revit 2022-2026 (IntegerValue removed in 2026)
    try:
        return eid.Value
    except AttributeError:
        return eid.IntegerValue


doc   = __revit__.ActiveUIDocument.Document
uidoc = __revit__.ActiveUIDocument

TITLE = "Replace In-Place"


# ── helpers ───────────────────────────────────────────────────────────────────

def _bbox_center(el):
    """Bounding-box center in model coords, or None. The only reliable position
    signal for in-place instances (their Location.Point is often (0,0,0))."""
    bb = el.get_BoundingBox(None)
    if bb is None:
        return None
    return XYZ((bb.Min.X + bb.Max.X) / 2.0,
               (bb.Min.Y + bb.Max.Y) / 2.0,
               (bb.Min.Z + bb.Max.Z) / 2.0)


def _elem_name(el):
    """Element.Name's getter can throw AttributeError: Name in IronPython for
    some symbols — fall back to the type-name parameter."""
    try:
        return el.Name
    except Exception:
        for bip in (BuiltInParameter.SYMBOL_NAME_PARAM,
                    BuiltInParameter.ALL_MODEL_TYPE_NAME):
            try:
                p = el.get_Parameter(bip)
                if p is not None:
                    s = p.AsString()
                    if s:
                        return s
            except Exception:
                pass
        return "?"


def _is_in_place(fi):
    try:
        return bool(fi.Symbol.Family.IsInPlace)
    except Exception:
        return False


def _parse_angle(s):
    try:
        return float(str(s).strip())
    except Exception:
        return 0.0


# ── row model (PascalCase @property for WPF binding) ───────────────────────────

class SwapRow(object):
    def __init__(self, target, center):
        self._t = target
        self.center = center          # XYZ — original bbox center
        self._angle = "0"

    @property
    def IdStr(self):
        return str(_id_val(self._t.Id))

    @property
    def Name(self):
        try:
            cat = self._t.Category.Name if self._t.Category is not None else "?"
        except Exception:
            cat = "?"
        try:
            fam = _elem_name(self._t.Symbol.Family)
        except Exception:
            fam = "?"
        return u"{} — {}".format(cat, fam)

    @property
    def CenterStr(self):
        c = self.center
        return u"{:.2f}, {:.2f}, {:.2f}".format(c.X, c.Y, c.Z)

    @property
    def Angle(self):
        return self._angle

    @Angle.setter
    def Angle(self, value):
        self._angle = value if value is not None else "0"


# ── grid window ────────────────────────────────────────────────────────────────

_BODY = """
  <Grid>
    <Grid.RowDefinitions>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="*"/>
    </Grid.RowDefinitions>
    <TextBlock Grid.Row="0" Margin="0,0,0,10" TextWrapping="Wrap" Foreground="#A6A199"
               Text="Each row is one in-place instance. Set a Rotation (degrees, CCW) for the ones that are rotated and leave 0 for the rest. Double-click the Rotation cell to edit."/>
    <DataGrid x:Name="grid" Grid.Row="1" IsReadOnly="False"
              AutoGenerateColumns="False" CanUserAddRows="False" SelectionMode="Extended">
      <DataGrid.Columns>
        <DataGridTextColumn Header="ID"          Width="90"  Binding="{Binding IdStr}"     IsReadOnly="True"/>
        <DataGridTextColumn Header="ELEMENT"     Width="*"   Binding="{Binding Name}"      IsReadOnly="True"/>
        <DataGridTextColumn Header="CENTER (ft)" Width="190" Binding="{Binding CenterStr}" IsReadOnly="True"/>
        <DataGridTextColumn Header="ROTATION"    Width="100"
                            Binding="{Binding Angle, Mode=TwoWay, UpdateSourceTrigger=LostFocus}"
                            IsReadOnly="False"/>
      </DataGrid.Columns>
    </DataGrid>
  </Grid>
"""

_FOOTER = """
  <Grid>
    <TextBlock x:Name="lblCount" VerticalAlignment="Center" Foreground="#A6A199"/>
    <StackPanel HorizontalAlignment="Right" Orientation="Horizontal">
      <Button x:Name="btnPlace"  Content="Place"  Style="{StaticResource BtnPrimary}" Margin="0,0,8,0"/>
      <Button x:Name="btnCancel" Content="Cancel" Style="{StaticResource BtnGhost}"/>
    </StackPanel>
  </Grid>
"""


def _show_grid(rows, fam_name, type_name):
    subtitle = u"{} → {} ({})".format(len(rows), fam_name, type_name)
    win = ui.parse(TITLE, subtitle, _BODY, _FOOTER, width=840, height=560)
    grid      = win.FindName("grid")
    lblCount  = win.FindName("lblCount")
    btnPlace  = win.FindName("btnPlace")
    btnCancel = win.FindName("btnCancel")

    col = ObservableCollection[SwapRow]()
    for r in rows:
        col.Add(r)
    grid.ItemsSource = col
    lblCount.Text = u"{} instance(s) to replace".format(len(rows))

    state = {'go': False}

    def on_place(s, e):
        try:
            grid.CommitEdit(DataGridEditingUnit.Cell, True)
            grid.CommitEdit(DataGridEditingUnit.Row, True)
        except Exception:
            pass
        state['go'] = True
        win.Close()

    btnPlace.Click  += on_place
    btnCancel.Click += lambda s, e: win.Close()
    win.ShowDialog()
    return state['go']


# ── results report ─────────────────────────────────────────────────────────────

_REPORT_BODY = """
  <Grid>
    <Border Background="__CARD_BG__" BorderBrush="__CARD_BD__" BorderThickness="1" CornerRadius="8">
      <ScrollViewer VerticalScrollBarVisibility="Auto" Padding="10">
        <TextBox x:Name="txtReport" IsReadOnly="True" TextWrapping="Wrap"
                 Background="Transparent" BorderThickness="0" FontSize="13"/>
      </ScrollViewer>
    </Border>
  </Grid>
"""

_REPORT_FOOTER = """
  <Grid>
    <StackPanel HorizontalAlignment="Right" Orientation="Horizontal">
      <Button x:Name="btnCopy" Content="Copy" Style="{StaticResource BtnGhost}" Margin="0,0,8,0"/>
      <Button x:Name="btnOK"   Content="OK"   Style="{StaticResource BtnPrimary}"/>
    </StackPanel>
  </Grid>
"""


def _show_report(subtitle, text):
    body = (_REPORT_BODY.replace("__CARD_BG__", ui.CARD_BG)
                        .replace("__CARD_BD__", ui.CARD_BD))
    win = ui.parse(TITLE, subtitle, body, _REPORT_FOOTER, width=560, height=440)
    win.FindName("txtReport").Text = text

    def on_copy(s, e):
        try:
            from System.Windows import Clipboard
            Clipboard.SetText(text)
        except Exception:
            pass

    win.FindName("btnCopy").Click += on_copy
    win.FindName("btnOK").Click   += lambda s, e: win.Close()
    win.ShowDialog()


# ── in-place picker (when nothing is selected) ────────────────────────
# With nothing selected, the list is the way in, and pasting IDs is one click
# off it for the case the instances are not reachable in this view.
#
# Its own window rather than ui.pick_list because of that third button: the lib
# picker's footer has room for Select all / OK / Cancel only, and widening it
# for one tool would mean editing slantisui and vendoring it again in every
# extension that carries the lib. Same ui.parse idiom as the two windows above.

_PICK_BODY = """
  <Grid>
    <Grid.RowDefinitions>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="*"/>
    </Grid.RowDefinitions>
    <TextBox x:Name="txtFilter" Grid.Row="0" Height="34" Margin="0,0,0,12"
             ToolTip="Type to filter"/>
    <Border Grid.Row="1" CornerRadius="8" Background="__CARD_BG__"
            BorderBrush="__CARD_BD__" BorderThickness="1" ClipToBounds="True">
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
              </Style>
            </DataGridTextColumn.ElementStyle>
          </DataGridTextColumn>
        </DataGrid.Columns>
      </DataGrid>
    </Border>
  </Grid>
"""

_PICK_FOOTER = """
  <Grid>
    <TextBlock x:Name="lblCount" VerticalAlignment="Center" Foreground="#A6A199" FontSize="11.5"/>
    <StackPanel HorizontalAlignment="Right" Orientation="Horizontal">
      <Button x:Name="btnAll"    Content="Select all" Style="{StaticResource BtnGhost}"   Margin="0,0,8,0"/>
      <Button x:Name="btnIds"    Content="Paste IDs"  Style="{StaticResource BtnGhost}"   Margin="0,0,8,0"/>
      <Button x:Name="btnOK"     Content="Continue"   Style="{StaticResource BtnPrimary}" Margin="0,0,8,0"/>
      <Button x:Name="btnCancel" Content="Cancel"     Style="{StaticResource BtnGhost}"/>
    </StackPanel>
  </Grid>
"""


class PickRow(object):
    """One in-place instance in the picker. Checked is a plain attribute bound
    TwoWay, so the tick lives on the row and survives a filter refresh."""

    def __init__(self, el):
        self.el = el
        self.Checked = False
        try:
            cat = el.Category.Name if el.Category is not None else "?"
        except Exception:
            cat = "?"
        try:
            fam = _elem_name(el.Symbol.Family)
        except Exception:
            fam = "?"
        self.Name = u"{}   ·   {}   ·   id {}".format(
            fam, cat, _id_val(el.Id))


def _in_place_pool():
    """Every in-place family instance in the model."""
    out = []
    for fi in FilteredElementCollector(doc).OfClass(FamilyInstance):
        if _is_in_place(fi):
            out.append(fi)
    return out


def _pick_in_place(instances):
    """The ticked instances, the string 'ids' if the user chose to paste them
    instead, or None on cancel."""
    body = (_PICK_BODY.replace("__CARD_BG__", ui.CARD_BG)
                      .replace("__CARD_BD__", ui.CARD_BD))
    win = ui.parse(TITLE,
                   "Nothing selected. Tick the in-place instances to replace, "
                   "or paste their IDs instead.",
                   body, _PICK_FOOTER, width=620, height=520)
    grid      = win.FindName("grid")
    txtFilter = win.FindName("txtFilter")
    lblCount  = win.FindName("lblCount")
    btnAll    = win.FindName("btnAll")
    btnIds    = win.FindName("btnIds")
    btnOK     = win.FindName("btnOK")
    btnCancel = win.FindName("btnCancel")

    rows = [PickRow(el) for el in instances]
    rows.sort(key=lambda r: r.Name.lower())
    state = {'result': None, 'shown': rows}

    def _to_col(lst):
        c = ObservableCollection[object]()
        for it in lst:
            c.Add(it)
        return c

    def _all_on():
        return bool(state['shown']) and all(r.Checked for r in state['shown'])

    def _count():
        ticked = sum(1 for r in rows if r.Checked)
        lblCount.Text = "{} ticked   |   {} of {} in-place instances".format(
            ticked, len(state['shown']), len(rows))
        # The button says what the click will do, over what is on screen: with a
        # filter typed it acts on the visible rows only. Same as the lib picker.
        btnAll.Content = "Clear all" if _all_on() else "Select all"
        # Disabled rather than an alert on click: nesting a modal inside this
        # one buys nothing, and a greyed button already says why.
        btnOK.IsEnabled = ticked > 0

    def _refresh():
        q = txtFilter.Text.strip().lower()
        state['shown'] = rows if not q else [
            r for r in rows if q in r.Name.lower()]
        grid.ItemsSource = _to_col(state['shown'])
        _count()

    _refresh()

    def on_all(s, e):
        turn_on = not _all_on()
        for r in state['shown']:
            r.Checked = turn_on
        # Rebuilds ItemsSource: PickRow raises no PropertyChanged, so a tick set
        # from code only reaches the screen through the refresh.
        _refresh()

    def on_ok(s, e):
        state['result'] = [r.el for r in rows if r.Checked]
        win.Close()

    def on_ids(s, e):
        state['result'] = 'ids'
        win.Close()

    def on_tick(s, e):
        # The tick has to reach _count(), or Continue never lights up.
        # Checked/Unchecked are routed events, so one handler on the
        # grid catches every row's box, template or not.
        cb = e.OriginalSource
        row = getattr(cb, 'DataContext', None)
        if row is not None and hasattr(row, 'Checked'):
            # Written by hand rather than trusting the TwoWay
            # write-back: PickRow is a plain IronPython object.
            row.Checked = bool(cb.IsChecked)
        _count()

    grid.AddHandler(CheckBox.CheckedEvent,
                    RoutedEventHandler(on_tick), True)
    grid.AddHandler(CheckBox.UncheckedEvent,
                    RoutedEventHandler(on_tick), True)
    txtFilter.TextChanged += lambda s, e: _refresh()
    btnAll.Click    += on_all
    btnIds.Click    += on_ids
    btnOK.Click     += on_ok
    btnCancel.Click += lambda s, e: win.Close()
    win.ShowDialog()
    return state['result']


# ── main ────────────────────────────────────────────────────────────────────────

def main():
    skipped = []   # (id_or_text, reason)
    targets = []   # FamilyInstance (in-place)

    # 1. Gather targets: the selection if there is one, else the picker over
    #    every in-place instance in the model. Pasting IDs is a button off that
    #    picker, no longer the only way in without a selection.
    sel_ids = list(uidoc.Selection.GetElementIds())
    candidate_ids = []
    paste_ids = False
    if sel_ids:
        candidate_ids = sel_ids
    else:
        pool = _in_place_pool()
        if not pool:
            ui.alert("No in-place family instances in this model.", title=TITLE)
            return
        picked = _pick_in_place(pool)
        if picked is None:                 # cancelled
            return
        if picked == 'ids':
            paste_ids = True
        else:
            candidate_ids = [el.Id for el in picked]

    if paste_ids:
        txt = ui.ask_for_string(
            prompt="Paste the in-place instance Element IDs "
                   "(separated by comma or space):",
            title=TITLE)
        if txt is None or not txt.strip():
            return
        for tok in re.split(r'[,\s]+', txt.strip()):
            if not tok:
                continue
            try:
                candidate_ids.append(_make_eid(int(tok)))
            except Exception:
                skipped.append((tok, "not a valid integer id"))

    for eid in candidate_ids:
        el = doc.GetElement(eid)
        if el is None:
            skipped.append((str(_id_val(eid)), "no element with this id"))
            continue
        if not isinstance(el, FamilyInstance):
            skipped.append((str(_id_val(eid)), "not a family instance"))
            continue
        if not _is_in_place(el):
            skipped.append((str(_id_val(eid)), "not an in-place family"))
            continue
        c = _bbox_center(el)
        if c is None:
            skipped.append((str(_id_val(eid)), "no bounding box"))
            continue
        targets.append((el, c))

    if not targets:
        msg = "No valid in-place family instances to replace."
        if skipped:
            msg += "\n\nSkipped:\n" + "\n".join(
                u"  {} — {}".format(i, r) for i, r in skipped)
        ui.alert(msg, title=TITLE)
        return

    # 2. Pick the loadable family + type (already loaded)
    fams = []
    for f in FilteredElementCollector(doc).OfClass(Family):
        try:
            if f.IsInPlace:
                continue
            if not list(f.GetFamilySymbolIds()):
                continue
        except Exception:
            continue
        fams.append(f)
    if not fams:
        ui.alert("No loadable families are loaded in this project.", title=TITLE)
        return
    fams.sort(key=lambda f: _elem_name(f).lower())

    family = ui.pick_list(
        fams, "Pick the loadable family",
        subtitle="The already-loaded family to place in place of the in-place instances.",
        multiselect=False, name_fn=_elem_name)
    if family is None:
        return

    fam_name = _elem_name(family)
    sym_ids = list(family.GetFamilySymbolIds())
    if len(sym_ids) == 1:
        symbol = doc.GetElement(sym_ids[0])
    else:
        syms = [doc.GetElement(sid) for sid in sym_ids]
        symbol = ui.pick_list(
            syms, "Pick the type",
            subtitle=u"'{}' has several types — pick the one to place.".format(fam_name),
            multiselect=False, name_fn=_elem_name)
        if symbol is None:
            return

    # 3. Grid — let the user set per-instance rotation
    rows = [SwapRow(el, c) for (el, c) in targets]
    if not _show_grid(rows, fam_name, _elem_name(symbol)):
        return

    # 4. Place (one transaction) — calibrate offset on the first placement
    placed = []     # (orig_id, new_id, angle)
    failed = []     # (orig_id, reason)
    new_ids = []
    offset = None

    t = Transaction(doc, TITLE)
    t.Start()
    try:
        if not symbol.IsActive:
            symbol.Activate()
            doc.Regenerate()

        for r in rows:
            Ct    = r.center
            angle = _parse_angle(r.Angle)
            inst  = None
            try:
                if offset is None:
                    # First placement doubles as calibration: place at Ct, measure
                    # where the geometry center lands, then recenter so it matches Ct.
                    inst = doc.Create.NewFamilyInstance(
                        Ct, symbol, StructuralType.NonStructural)
                    doc.Regenerate()
                    c0 = _bbox_center(inst)
                    if c0 is None:
                        doc.Delete(inst.Id)
                        failed.append((r.IdStr, "placed family has no bounding box"))
                        continue
                    offset = XYZ(c0.X - Ct.X, c0.Y - Ct.Y, c0.Z - Ct.Z)
                    ElementTransformUtils.MoveElement(
                        doc, inst.Id, XYZ(-offset.X, -offset.Y, -offset.Z))
                    doc.Regenerate()
                else:
                    Pt = XYZ(Ct.X - offset.X, Ct.Y - offset.Y, Ct.Z - offset.Z)
                    inst = doc.Create.NewFamilyInstance(
                        Pt, symbol, StructuralType.NonStructural)
                    doc.Regenerate()

                # Rotation: rotate about a vertical axis through Ct, then recenter
                # (an axis-aligned bbox shifts under rotation).
                if abs(angle) > 1e-9:
                    axis = Line.CreateBound(Ct, XYZ(Ct.X, Ct.Y, Ct.Z + 1.0))
                    ElementTransformUtils.RotateElement(
                        doc, inst.Id, axis, radians(angle))
                    doc.Regenerate()
                    c2 = _bbox_center(inst)
                    if c2 is not None:
                        ElementTransformUtils.MoveElement(
                            doc, inst.Id,
                            XYZ(Ct.X - c2.X, Ct.Y - c2.Y, Ct.Z - c2.Z))
                        doc.Regenerate()

                new_ids.append(inst.Id)
                placed.append((r.IdStr, str(_id_val(inst.Id)), angle))
            except Exception as ex:
                # A row that fails after the instance exists must not leave it
                # behind: its original stays, so the new one would be a duplicate.
                if inst is not None:
                    try:
                        doc.Delete(inst.Id)
                    except Exception:
                        pass
                failed.append((r.IdStr, str(ex)))

        t.Commit()
    except Exception:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        raise

    # 5. Delete originals — confirm
    deleted = 0
    if placed:
        # Only the originals that got a replacement: a failed row keeps its own.
        replaced = set(o for (o, _, _) in placed)
        orig_ids = [el.Id for (el, c) in targets
                    if str(_id_val(el.Id)) in replaced]
        msg = (u"Placed {} loadable instance(s).\n\nDelete the {} original "
               u"in-place instance(s) they replace?".format(
                   len(placed), len(orig_ids)))
        if failed:
            msg += (u"\n\n{} could not be placed; their originals stay in "
                    u"the model (listed in the report).".format(len(failed)))
        if ui.confirm(msg, title=TITLE, yes_text="Delete originals"):
            td = Transaction(doc, TITLE + " — delete originals")
            td.Start()
            try:
                id_list = List[ElementId](orig_ids)
                doc.Delete(id_list)
                deleted = len(orig_ids)
                td.Commit()
            except Exception as ex:
                if td.HasStarted() and not td.HasEnded():
                    td.RollBack()
                failed.append(("(delete)", str(ex)))

    # 6. Report
    n_rot = sum(1 for (_, _, a) in placed if abs(a) > 1e-9)
    lines = []
    lines.append(u"Placed:   {}".format(len(placed)))
    lines.append(u"Rotated:  {}".format(n_rot))
    lines.append(u"Deleted originals: {}".format(deleted))
    if failed:
        lines.append(u"\nFailed ({}):".format(len(failed)))
        for i, reason in failed:
            lines.append(u"  {} — {}".format(i, reason))
    if skipped:
        lines.append(u"\nSkipped input ({}):".format(len(skipped)))
        for i, reason in skipped:
            lines.append(u"  {} — {}".format(i, reason))
    lines.append(u"\nNote: positions are matched by bounding-box center. For "
                 u"rotated, asymmetric geometry a final manual nudge may rarely "
                 u"be needed — verify against the originals before deleting.")
    _show_report(u"{} placed · {} deleted".format(len(placed), deleted),
                 "\n".join(lines))


with usage.tool_run(__file__) as run:
    try:
        main()
    except Exception:
        run.error()
        traceback.print_exc()
        try:
            ui.alert(traceback.format_exc(), title=TITLE + " — Error")
        except Exception:
            pass

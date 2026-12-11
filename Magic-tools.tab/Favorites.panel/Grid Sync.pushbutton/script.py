# -*- coding: utf-8 -*-
__title__ = "Grid\nSync"
__author__ = "slantis"
__doc__ = "Copies grid 2D extents from the active view to views selected in a window with live filters (scope box, on sheet, print set). 1. Select grids in the active view. 2. Run the tool, apply filters and pick target views."

import traceback

from slantisui import ui
import usage

from Autodesk.Revit.DB import (
    DatumExtentType, DatumEnds,
    FilteredElementCollector,
    BuiltInCategory, BuiltInParameter,
    View, ViewType, ViewSheet, ViewSheetSet,
    Transaction, Line, ElementId,
)
from pyrevit import revit, DB, script

from System.Windows.Controls import CheckBox, ComboBox, ComboBoxItem, ListBoxItem
from System.Windows import Thickness, Visibility

doc    = revit.doc
uidoc  = revit.uidoc
logger = script.get_logger()

SUPPORTED_VIEW_TYPES = [
    ViewType.FloorPlan, ViewType.CeilingPlan,
    ViewType.EngineeringPlan, ViewType.AreaPlan,
    ViewType.Elevation, ViewType.Section,
]

# ── Revit helpers ─────────────────────────────────────────────────────────────

def get_selected_grids():
    grids = []
    for eid in uidoc.Selection.GetElementIds():
        el = doc.GetElement(eid)
        if isinstance(el, DB.Grid):
            grids.append(el)
    return grids

def get_scope_box_id(view):
    param = view.get_Parameter(BuiltInParameter.VIEWER_VOLUME_OF_INTEREST_CROP)
    if param and param.AsElementId() != ElementId.InvalidElementId:
        return param.AsElementId()
    return ElementId.InvalidElementId

def get_scope_box_name(sb_id):
    if sb_id == ElementId.InvalidElementId:
        return None
    el = doc.GetElement(sb_id)
    return el.Name if el else None

def get_all_valid_views(exclude_id=None):
    all_views = FilteredElementCollector(doc).OfClass(View).ToElements()
    return sorted(
        [v for v in all_views
         if not v.IsTemplate
         and v.ViewType in SUPPORTED_VIEW_TYPES
         and (exclude_id is None or v.Id != exclude_id)],
        key=lambda v: (str(v.ViewType), v.Name)
    )

def get_views_on_sheets():
    placed = set()
    sheets = FilteredElementCollector(doc).OfClass(ViewSheet).ToElements()
    for sheet in sheets:
        for vid in sheet.GetAllPlacedViews():
            placed.add(vid)
    return placed

def get_print_sets():
    sheet_to_views = {}
    sheets = FilteredElementCollector(doc).OfClass(ViewSheet).ToElements()
    for sheet in sheets:
        sheet_to_views[sheet.Id] = set(sheet.GetAllPlacedViews())

    sets = []
    col = FilteredElementCollector(doc).OfClass(ViewSheetSet).ToElements()
    for vss in col:
        view_ids = set()
        for item in vss.Views:
            if isinstance(item, ViewSheet):
                placed = sheet_to_views.get(item.Id, set())
                view_ids.update(placed)
            else:
                view_ids.add(item.Id)
        sets.append((vss.Name, view_ids))
    return sorted(sets, key=lambda x: x[0])

def clamp_curve_to_3d(src_curve, grid, target_view):
    model_curves = grid.GetCurvesInView(DatumExtentType.Model, target_view)
    if not model_curves or model_curves.Count == 0:
        return src_curve
    mc        = model_curves[0]
    direction = mc.Direction.Normalize()
    origin    = mc.GetEndPoint(0)

    def proj(pt):
        return (pt - origin).DotProduct(direction)

    lo = min(proj(mc.GetEndPoint(0)), proj(mc.GetEndPoint(1)))
    hi = max(proj(mc.GetEndPoint(0)), proj(mc.GetEndPoint(1)))
    c0 = max(lo, min(hi, proj(src_curve.GetEndPoint(0))))
    c1 = max(lo, min(hi, proj(src_curve.GetEndPoint(1))))
    if abs(c1 - c0) < 1e-6:
        c0, c1 = lo, hi
    return Line.CreateBound(origin + direction.Multiply(c0),
                            origin + direction.Multiply(c1))

def copy_2d_extents(grid, source_view, target_view):
    curves = grid.GetCurvesInView(DatumExtentType.ViewSpecific, source_view)
    if not curves or curves.Count == 0:
        return False, "no ViewSpecific curve in source view"
    safe = clamp_curve_to_3d(curves[0], grid, target_view)
    try:
        grid.SetDatumExtentType(DatumEnds.End0, target_view, DatumExtentType.ViewSpecific)
        grid.SetDatumExtentType(DatumEnds.End1, target_view, DatumExtentType.ViewSpecific)
        grid.SetCurveInView(DatumExtentType.ViewSpecific, target_view, safe)
        return True, ""
    except Exception as ex:
        return False, str(ex)

# ── View item ────────────────────────────────────────────────────────────────

class ViewItem(object):
    def __init__(self, view, sb_match, on_sheet, print_set_ids):
        self.view       = view
        self.sb_match   = sb_match
        self.on_sheet   = on_sheet
        self.print_sets = print_set_ids
        self.label      = u"[{}]  {}".format(str(view.ViewType), view.Name)

# ── XAML ─────────────────────────────────────────────────────────────────────

_BODY = """
  <Grid>
    <!-- The CheckBox style is gone: the library styles checkboxes. The ListBox
         pair stays because the library does not cover ListBox, the same bespoke
         case as the Print Set Manager panel, and is styled to match it. -->
    <Grid.Resources>
      <Style TargetType="ListBox">
        <Setter Property="Background"      Value="Transparent"/>
        <Setter Property="BorderThickness" Value="0"/>
        <Setter Property="Padding"         Value="0"/>
      </Style>
      <Style TargetType="ListBoxItem">
        <Setter Property="Foreground"      Value="#202022"/>
        <Setter Property="Padding"         Value="10,9"/>
        <Setter Property="Background"      Value="Transparent"/>
        <Setter Property="BorderThickness" Value="0"/>
        <Setter Property="FontSize"        Value="13"/>
        <Style.Triggers>
          <Trigger Property="IsMouseOver" Value="True">
            <Setter Property="Background" Value="__ROW_HOVER__"/>
          </Trigger>
          <Trigger Property="IsSelected" Value="True">
            <Setter Property="Background" Value="__ROW_SEL__"/>
          </Trigger>
        </Style.Triggers>
      </Style>
    </Grid.Resources>
    <Grid.RowDefinitions>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="*"/>
    </Grid.RowDefinitions>

    <!-- Filter checkboxes — added dynamically -->
    <StackPanel x:Name="filterRow" Grid.Row="0"
                Orientation="Horizontal" Margin="0,0,0,8"/>

    <!-- Search -->
    <TextBox x:Name="txtSearch" Grid.Row="1"
             Margin="0,0,0,8" ToolTip="Search views..."/>

    <!-- Views list -->
    <ListBox x:Name="lstViews" Grid.Row="2"
             SelectionMode="Extended"
             ScrollViewer.HorizontalScrollBarVisibility="Disabled"
             ScrollViewer.VerticalScrollBarVisibility="Auto"/>
  </Grid>
"""

_FOOTER = """
  <Grid>
    <StackPanel HorizontalAlignment="Left" Orientation="Horizontal"
                VerticalAlignment="Center">
      <TextBlock x:Name="txtCount"    Foreground="#A6A199" FontSize="11.5" VerticalAlignment="Center"/>
      <TextBlock Text="   |   "       Foreground="#C9C4BC" FontSize="11.5" VerticalAlignment="Center"/>
      <TextBlock x:Name="txtSelected" Foreground="#A6A199" FontSize="11.5" VerticalAlignment="Center"/>
    </StackPanel>
    <StackPanel HorizontalAlignment="Right" Orientation="Horizontal">
      <Button x:Name="btnAll"    Content="Select all"       Style="{StaticResource BtnGhost}"   Margin="0,0,8,0"/>
      <Button x:Name="btnNone"   Content="Clear"            Style="{StaticResource BtnGhost}"   Margin="0,0,8,0"/>
      <Button x:Name="btnRun"    Content="Match Extensions" Style="{StaticResource BtnPrimary}" Margin="0,0,8,0"/>
      <Button x:Name="btnCancel" Content="Cancel"           Style="{StaticResource BtnGhost}"/>
    </StackPanel>
  </Grid>
"""

# Selection tints come from the library, which derives them from ACCENT. Writing
# them as hex here would leave them behind the next time the accent moves.
_BODY = (_BODY.replace("__ROW_HOVER__", ui.ROW_HOVER)
              .replace("__ROW_SEL__",   ui.ROW_SEL))

# ── Form controller ──────────────────────────────────────────────────────────

class MatchGridForm(object):

    def __init__(self, win, all_view_items, source_sb_id, source_sb_name,
                 print_sets, grids):
        self.win    = win
        self.result = None

        self._all_items      = all_view_items
        self._source_sb_id   = source_sb_id
        self._source_sb_name = source_sb_name
        self._print_sets     = print_sets
        self._grids          = grids

        # Named elements
        self.filterRow   = win.FindName("filterRow")
        self.txtSearch   = win.FindName("txtSearch")
        self.lstViews    = win.FindName("lstViews")
        self.txtCount    = win.FindName("txtCount")
        self.txtSelected = win.FindName("txtSelected")
        self.btnAll      = win.FindName("btnAll")
        self.btnNone     = win.FindName("btnNone")
        self.btnRun      = win.FindName("btnRun")
        self.btnCancel   = win.FindName("btnCancel")

        # Build filter checkboxes
        self.chkScopeBox = self._make_cb(u"▣  Scope Box")
        self.chkOnSheet  = self._make_cb(u"□  On Sheet")
        self.chkPrintSet = self._make_cb(u"⎙  Print Set")

        if source_sb_id == ElementId.InvalidElementId:
            self.chkScopeBox.IsEnabled = False
            self.chkScopeBox.Opacity   = 0.4

        # Print set combobox
        self.cmbPrintSet            = ComboBox()
        self.cmbPrintSet.Width      = 180
        self.cmbPrintSet.Margin     = Thickness(8, 0, 0, 0)
        self.cmbPrintSet.Visibility = Visibility.Collapsed
        self.cmbPrintSet.IsEnabled  = False

        if print_sets:
            for ps_name, _ in print_sets:
                it = ComboBoxItem()
                it.Content = ps_name
                self.cmbPrintSet.Items.Add(it)
            self.cmbPrintSet.SelectedIndex = 0
        else:
            self.chkPrintSet.IsEnabled = False
            self.chkPrintSet.Opacity   = 0.4

        self.filterRow.Children.Add(self.chkScopeBox)
        self.filterRow.Children.Add(self.chkOnSheet)
        self.filterRow.Children.Add(self.chkPrintSet)
        self.filterRow.Children.Add(self.cmbPrintSet)

        self._refresh_list()

        # Wire events
        self.chkScopeBox.Checked          += self._on_filter_changed
        self.chkScopeBox.Unchecked        += self._on_filter_changed
        self.chkOnSheet.Checked           += self._on_filter_changed
        self.chkOnSheet.Unchecked         += self._on_filter_changed
        self.chkPrintSet.Checked          += self._on_printset_checked
        self.chkPrintSet.Unchecked        += self._on_filter_changed
        self.cmbPrintSet.SelectionChanged += self._on_filter_changed
        self.txtSearch.TextChanged        += self._on_filter_changed
        self.lstViews.SelectionChanged    += self._on_selection_changed
        self.btnAll.Click    += lambda s, e: self.lstViews.SelectAll()
        self.btnNone.Click   += lambda s, e: self.lstViews.UnselectAll()
        self.btnRun.Click    += self._on_run
        self.btnCancel.Click += lambda s, e: win.Close()

    def _make_cb(self, label):
        cb            = CheckBox()
        cb.Content    = label
        cb.IsChecked  = False
        cb.Margin     = Thickness(0, 0, 14, 0)
        return cb

    def _active_print_set_name(self):
        sel = self.cmbPrintSet.SelectedItem
        return sel.Content if sel else None

    def _filtered_items(self):
        items = list(self._all_items)

        if self.chkScopeBox.IsChecked and self._source_sb_id != ElementId.InvalidElementId:
            items = [i for i in items if i.sb_match]

        if self.chkOnSheet.IsChecked:
            items = [i for i in items if i.on_sheet]

        if self.chkPrintSet.IsChecked:
            ps_name = self._active_print_set_name()
            if ps_name:
                items = [i for i in items if ps_name in i.print_sets]

        query = self.txtSearch.Text.strip().lower()
        if query:
            items = [i for i in items if query in i.label.lower()]

        return items

    def _refresh_list(self):
        prev_selected = set(li.Tag for li in self.lstViews.SelectedItems)

        self.lstViews.Items.Clear()
        filtered = self._filtered_items()

        for item in filtered:
            li = ListBoxItem()
            if (not self.chkScopeBox.IsChecked
                    and self._source_sb_id != ElementId.InvalidElementId
                    and item.sb_match):
                li.Content = u"●  " + item.label
            else:
                li.Content = u"     " + item.label
            li.Tag = item.view.Id
            self.lstViews.Items.Add(li)
            if item.view.Id in prev_selected:
                li.IsSelected = True

        total = len(self._all_items)
        shown = len(filtered)
        self.txtCount.Text = u"{} / {} views".format(shown, total)
        self._update_selected_label()

    def _update_selected_label(self):
        n = self.lstViews.SelectedItems.Count
        self.txtSelected.Text = u"{} view{} selected".format(n, "s" if n != 1 else "")

    def _on_filter_changed(self, s, e):
        self._refresh_list()

    def _on_printset_checked(self, s, e):
        self.cmbPrintSet.IsEnabled  = True
        self.cmbPrintSet.Visibility = Visibility.Visible
        self._refresh_list()

    def _on_selection_changed(self, s, e):
        self._update_selected_label()

    def _on_run(self, s, e):
        selected_ids = [li.Tag for li in self.lstViews.SelectedItems]
        if not selected_ids:
            ui.alert("Select at least one target view.", title="Grid Sync")
            return
        self.result = selected_ids
        self.win.Close()

    def show(self):
        self.win.ShowDialog()

# ── Main ─────────────────────────────────────────────────────────────────────

def main():
    active_view = uidoc.ActiveView

    if active_view.IsTemplate:
        ui.alert(
            "The active view is a View Template.\n"
            "Open a floor plan, section, or elevation first.",
            title="Grid Sync"
        )
        script.exit()

    grids = get_selected_grids()
    if not grids:
        ui.alert(
            "No grids selected.\n\n"
            "Select grids in the active view and run the tool again.",
            title="Grid Sync"
        )
        script.exit()

    candidate_views = get_all_valid_views(exclude_id=active_view.Id)
    if not candidate_views:
        ui.alert("No other valid views found in the project.", title="Grid Sync")
        script.exit()

    source_sb_id    = get_scope_box_id(active_view)
    source_sb_name  = get_scope_box_name(source_sb_id)
    views_on_sheets = get_views_on_sheets()
    print_sets      = get_print_sets()

    all_items = []
    for v in candidate_views:
        sb_match    = (get_scope_box_id(v) == source_sb_id
                       and source_sb_id != ElementId.InvalidElementId)
        on_sheet    = v.Id in views_on_sheets
        in_ps_names = set(ps_name for ps_name, ps_ids in print_sets if v.Id in ps_ids)
        all_items.append(ViewItem(v, sb_match, on_sheet, in_ps_names))

    id_to_view = {v.Id: v for v in candidate_views}

    # The subtitle is composed here and passed in, rather than poked into the
    # title bar afterwards: the chrome belongs to the library, and its internal
    # element names are not a contract a tool may reach for.
    subtitle = u"source: {}   |   grids: {}   |   scope box: {}".format(
        active_view.Name,
        u", ".join(sorted(g.Name for g in grids)),
        source_sb_name if source_sb_name else u"none",
    )

    win = ui.parse(
        "Grid Sync",
        subtitle,
        _BODY, _FOOTER,
        width=700, height=640,
    )

    form = MatchGridForm(
        win, all_items, source_sb_id, source_sb_name,
        print_sets, grids
    )
    form.show()

    if not form.result:
        return

    target_views = [id_to_view[eid] for eid in form.result if eid in id_to_view]
    if not target_views:
        return

    # ── Transaction ───────────────────────────────────────────────────────────
    ok_count      = 0
    clamped_count = 0
    skip_count    = 0
    errors        = []
    skipped_detail = []

    with Transaction(doc, "Grid Sync") as t:
        t.Start()

        for target_view in target_views:
            visible_grid_ids = {
                g.Id
                for g in FilteredElementCollector(doc, target_view.Id)
                         .OfCategory(BuiltInCategory.OST_Grids)
                         .WhereElementIsNotElementType()
                         .ToElements()
            }

            for grid in grids:
                if grid.Id not in visible_grid_ids:
                    skip_count += 1
                    skipped_detail.append(u"Grid '{}' not visible in '{}'".format(
                        grid.Name, target_view.Name))
                    continue

                src_curves  = grid.GetCurvesInView(DatumExtentType.ViewSpecific, active_view)
                was_clamped = False
                if src_curves and src_curves.Count > 0:
                    sc = src_curves[0]
                    cc = clamp_curve_to_3d(sc, grid, target_view)
                    if abs(sc.Length - cc.Length) > 1e-6:
                        was_clamped = True

                success, msg = copy_2d_extents(grid, active_view, target_view)
                if success:
                    ok_count += 1
                    if was_clamped:
                        clamped_count += 1
                else:
                    skip_count += 1
                    errors.append(u"Grid '{}' -> '{}': {}".format(
                        grid.Name, target_view.Name, msg))

        t.Commit()

    # ── Report ────────────────────────────────────────────────────────────────
    lines = [
        u"Match completed",
        u"",
        u"  Grids:          {}".format(len(grids)),
        u"  Target views:   {}".format(len(target_views)),
        u"  Applied OK:     {}".format(ok_count),
    ]
    if clamped_count:
        lines.append(u"  Clamped to 3D:  {}".format(clamped_count))
    lines.append(u"  Skipped:        {}".format(skip_count))

    if errors:
        lines += [u"", u"Errors:"]
        lines += [u"  - " + e for e in errors[:10]]
        if len(errors) > 10:
            lines.append(u"  ... and {} more".format(len(errors) - 10))
            for e in errors[10:]:
                logger.warning(e)

    if skipped_detail:
        lines += [u"", u"Skipped (grid not visible in view):"]
        lines += [u"  - " + s for s in skipped_detail]

    ui.alert(u"\n".join(lines), title="Grid Sync")


with usage.tool_run(__file__) as run:
    if __name__ == "__main__":
        try:
            main()
        except Exception:
            run.error()
            traceback.print_exc()

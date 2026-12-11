# -*- coding: utf-8 -*-
__title__ = "Grid\nSync"
__author__ = "slantis"
__doc__ = "Copies the extents of the selected grids, as the active view shows them (2D or 3D), to the views you tick in a tree grouped by view type, with filters (same scope box, on a sheet, in a print set) and a search. 1. Select grids in the active view. 2. Run the tool, filter and tick the target views."

import traceback

from slantisui import ui
import checktree
import usage

from Autodesk.Revit.DB import (
    DatumExtentType, DatumEnds,
    FilteredElementCollector,
    BuiltInCategory, BuiltInParameter,
    View, ViewType, ViewSheet, ViewSheetSet,
    Transaction, Line, ElementId,
)
from pyrevit import revit, DB, script

from System.Windows import Visibility

doc    = revit.doc
uidoc  = revit.uidoc
logger = script.get_logger()

TITLE = "Grid Sync"

# The view types a grid can be set in, in the order their groups show.
VIEW_GROUPS = [
    (ViewType.FloorPlan,       u"Floor Plans"),
    (ViewType.CeilingPlan,     u"Ceiling Plans"),
    (ViewType.EngineeringPlan, u"Structural Plans"),
    (ViewType.AreaPlan,        u"Area Plans"),
    (ViewType.Elevation,       u"Elevations"),
    (ViewType.Section,         u"Sections"),
]
SUPPORTED_VIEW_TYPES = [vt for vt, _ in VIEW_GROUPS]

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
        key=lambda v: v.Name.lower()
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

def _first_curve(grid, extent_type, view):
    try:
        curves = grid.GetCurvesInView(extent_type, view)
    except Exception:
        return None
    if curves and curves.Count > 0:
        return curves[0]
    return None

def source_curve(grid, source_view):
    """The grid's line as the source view shows it, end by end. An end set to
    2D in that view sits where the view-specific curve says; an end left in
    3D (Model) sits where the model curve says. Reading the view-specific
    curve alone is wrong for a 3D end: Revit may have no such curve (the grid
    was never set to 2D there), or keep an old, hidden one from the last time
    it was 2D, which is not what the view draws."""
    vs = _first_curve(grid, DatumExtentType.ViewSpecific, source_view)
    md = _first_curve(grid, DatumExtentType.Model, source_view)
    if vs is None and md is None:
        return None
    if vs is not None and md is not None:
        # End0 of one curve must pair with End0 of the other; if Revit stores
        # them the other way round, flip the model curve's ends.
        p0 = vs.GetEndPoint(0)
        if p0.DistanceTo(md.GetEndPoint(1)) < p0.DistanceTo(md.GetEndPoint(0)):
            md = md.CreateReversed()
    points = []
    for i, end in enumerate((DatumEnds.End0, DatumEnds.End1)):
        try:
            is_3d = grid.GetDatumExtentTypeInView(end, source_view) == DatumExtentType.Model
        except Exception:
            is_3d = vs is None
        curve = md if (is_3d and md is not None) or vs is None else vs
        points.append(curve.GetEndPoint(i))
    try:
        return Line.CreateBound(points[0], points[1])
    except Exception:
        return md or vs

def _along(src_curve, line, clamp):
    """`src_curve` laid on `line` (the grid as the target view holds it): each
    end projected onto that line, so it sits in the target's plane. With
    `clamp`, the ends are also kept inside `line`'s own length."""
    direction = line.Direction.Normalize()
    origin    = line.GetEndPoint(0)

    def proj(pt):
        return (pt - origin).DotProduct(direction)

    c0 = proj(src_curve.GetEndPoint(0))
    c1 = proj(src_curve.GetEndPoint(1))
    if clamp:
        lo = min(proj(line.GetEndPoint(0)), proj(line.GetEndPoint(1)))
        hi = max(proj(line.GetEndPoint(0)), proj(line.GetEndPoint(1)))
        c0 = max(lo, min(hi, c0))
        c1 = max(lo, min(hi, c1))
        if abs(c1 - c0) < 1e-6:
            c0, c1 = lo, hi
    return Line.CreateBound(origin + direction.Multiply(c0),
                            origin + direction.Multiply(c1))

def copy_2d_extents(src, grid, target_view):
    """Set both ends of `grid` to 2D in `target_view` and draw it along `src`
    (from source_curve), same ends as the source, even past the grid's 3D
    extents (a 2D extent may reach beyond them, and the source's often does).
    Only if Revit refuses that line is it pulled back inside the 3D extents.
    Returns (ok, message, clamped)."""
    try:
        grid.SetDatumExtentType(DatumEnds.End0, target_view, DatumExtentType.ViewSpecific)
        grid.SetDatumExtentType(DatumEnds.End1, target_view, DatumExtentType.ViewSpecific)
        line = (_first_curve(grid, DatumExtentType.ViewSpecific, target_view)
                or _first_curve(grid, DatumExtentType.Model, target_view))
        if line is None:
            return False, "the grid has no line in this view", False
        try:
            grid.SetCurveInView(DatumExtentType.ViewSpecific, target_view,
                                _along(src, line, False))
            return True, "", False
        except Exception:
            model = _first_curve(grid, DatumExtentType.Model, target_view) or line
            grid.SetCurveInView(DatumExtentType.ViewSpecific, target_view,
                                _along(src, model, True))
            return True, "", True
    except Exception as ex:
        return False, str(ex), False

# ── View item ────────────────────────────────────────────────────────────────

class ViewItem(object):
    def __init__(self, view, sb_name, sb_match, on_sheet, print_set_ids):
        self.view       = view
        self.sb_name    = sb_name
        self.sb_match   = sb_match
        self.on_sheet   = on_sheet
        self.print_sets = print_set_ids
        self.search     = view.Name.lower()

# ── XAML ─────────────────────────────────────────────────────────────────────

_BODY = u"""
  <Grid>
    <Grid.RowDefinitions>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="*"/>
    </Grid.RowDefinitions>

    <WrapPanel Grid.Row="0" Margin="0,0,0,12">
      <StackPanel Orientation="Horizontal" Margin="0,0,16,0">
        <CheckBox x:Name="chkScopeBox" Content="Same scope box" VerticalAlignment="Center"
                  ToolTip="Only the views that use the same scope box as the active view"/>
        <TextBlock x:Name="lblScopeBox" Foreground="__MUTED__" FontSize="11.5"
                   VerticalAlignment="Center" Margin="8,0,0,0"/>
      </StackPanel>
      <CheckBox x:Name="chkOnSheet" Content="On a sheet" VerticalAlignment="Center"
                Margin="0,0,16,0" ToolTip="Only the views placed on a sheet"/>
      <StackPanel Orientation="Horizontal">
        <CheckBox x:Name="chkPrintSet" Content="In print set" VerticalAlignment="Center"
                  ToolTip="Only the views on the sheets of the print set picked next to it"/>
        <ComboBox x:Name="cmbPrintSet" Width="200" Margin="8,0,0,0"
                  VerticalAlignment="Center" Visibility="Collapsed"/>
        <TextBlock x:Name="lblPrintSet" Foreground="__MUTED__" FontSize="11.5"
                   VerticalAlignment="Center" Margin="8,0,0,0" Visibility="Collapsed"
                   Text="no print sets in this model"/>
      </StackPanel>
    </WrapPanel>

    <TextBox x:Name="txtSearch" Grid.Row="1" Height="34" Margin="0,0,0,12"
             ToolTip="Type to filter by view name. The groups with a match open."/>

    __TREE__
  </Grid>
""".replace(u"__MUTED__", ui.TEXT_MUTED).replace(u"__TREE__", checktree.grid_xaml("grid", 2))

_FOOTER = u"""
  <Grid>
    <TextBlock x:Name="txtCount" VerticalAlignment="Center" Foreground="__MUTED__"
               FontSize="11.5" HorizontalAlignment="Left"/>
    <StackPanel HorizontalAlignment="Right" Orientation="Horizontal">
      <Button x:Name="btnAll"    Content="Select all"    Style="{StaticResource BtnGhost}"   Margin="0,0,8,0"
              ToolTip="Tick every view the filters and the search show"/>
      <Button x:Name="btnNone"   Content="Clear"         Style="{StaticResource BtnGhost}"   Margin="0,0,8,0"/>
      <Button x:Name="btnRun"    Content="Match Extents" Style="{StaticResource BtnPrimary}" Margin="0,0,8,0"/>
      <Button x:Name="btnCancel" Content="Cancel"        Style="{StaticResource BtnGhost}"/>
    </StackPanel>
  </Grid>
""".replace(u"__MUTED__", ui.TEXT_MUTED)

# ── Form controller ──────────────────────────────────────────────────────────

class MatchGridForm(object):

    def __init__(self, win, all_view_items, has_scope_box, print_sets):
        self.win    = win
        self.result = None

        self._all_items  = all_view_items
        self._has_sb     = has_scope_box
        self._ticked     = set()     # UniqueIds of the ticked views
        self._shown      = []

        f = win.FindName
        self.chkScopeBox = f("chkScopeBox")
        self.lblScopeBox = f("lblScopeBox")
        self.chkOnSheet  = f("chkOnSheet")
        self.chkPrintSet = f("chkPrintSet")
        self.cmbPrintSet = f("cmbPrintSet")
        self.lblPrintSet = f("lblPrintSet")
        self.txtSearch   = f("txtSearch")
        self.txtCount    = f("txtCount")
        self.tree = checktree.Tree(f("grid"), on_tick=self._update_count)

        # A filter that cannot apply says why, next to it, instead of a box
        # that is grey with no reason.
        if not has_scope_box:
            self.chkScopeBox.IsEnabled = False
            self.lblScopeBox.Text = u"the active view has no scope box"
        if print_sets:
            for ps_name, _ in print_sets:
                self.cmbPrintSet.Items.Add(ps_name)
            self.cmbPrintSet.SelectedIndex = 0
        else:
            self.chkPrintSet.IsEnabled = False
            self.lblPrintSet.Visibility = Visibility.Visible

        self._refresh()

        self.chkScopeBox.Click            += self._on_filter
        self.chkOnSheet.Click             += self._on_filter
        self.chkPrintSet.Click            += self._on_printset
        self.cmbPrintSet.SelectionChanged += self._on_filter
        self.txtSearch.TextChanged        += self._on_filter
        f("btnAll").Click    += lambda s, e: self.tree.set_all(True)
        f("btnNone").Click   += lambda s, e: self.tree.set_all(False)
        f("btnRun").Click    += self._on_run
        f("btnCancel").Click += lambda s, e: win.Close()

    def _filtered_items(self):
        items = list(self._all_items)
        if self.chkScopeBox.IsChecked and self._has_sb:
            items = [i for i in items if i.sb_match]
        if self.chkOnSheet.IsChecked:
            items = [i for i in items if i.on_sheet]
        if self.chkPrintSet.IsChecked:
            ps_name = self.cmbPrintSet.SelectedItem
            if ps_name:
                items = [i for i in items if ps_name in i.print_sets]
        query = (self.txtSearch.Text or u"").strip().lower()
        if query:
            items = [i for i in items if query in i.search]
        return items

    def _refresh(self):
        items = self._filtered_items()
        self._shown = items
        by_type = {}
        for it in items:
            by_type.setdefault(it.view.ViewType, []).append(it)
        roots = []
        for vt, label in VIEW_GROUPS:
            group = by_type.get(vt)
            if not group:
                continue
            node = checktree.Node(label, self._ticked, u"g:" + label,
                                  note=u"{}".format(len(group)))
            for it in group:
                vid = it.view.UniqueId
                node.add(checktree.Node(it.view.Name, self._ticked,
                                        u"v:" + vid, key=vid, item=it,
                                        note=it.sb_name or u""))
            roots.append(node)
        query = (self.txtSearch.Text or u"").strip()
        self.tree.show(roots, open_all=bool(query))
        self._update_count()

    def _picked(self):
        """The ticked views among the ones the filters and the search show."""
        return [i.view for i in self._shown
                if i.view.UniqueId in self._ticked]

    def _update_count(self):
        n = len(self._picked())
        self.txtCount.Text = u"{} view{} ticked   |   {} of {} shown".format(
            n, u"" if n == 1 else u"s", len(self._shown), len(self._all_items))

    def _on_filter(self, s, e):
        self._refresh()

    def _on_printset(self, s, e):
        self.cmbPrintSet.Visibility = (Visibility.Visible if self.chkPrintSet.IsChecked
                                       else Visibility.Collapsed)
        self._refresh()

    def _on_run(self, s, e):
        views = self._picked()
        if not views:
            ui.alert("Tick at least one target view.", title=TITLE)
            return
        self.result = views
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
            title=TITLE
        )
        script.exit()

    grids = get_selected_grids()
    if not grids:
        ui.alert(
            "No grids selected.\n\n"
            "Select grids in the active view and run the tool again.",
            title=TITLE
        )
        script.exit()

    candidate_views = get_all_valid_views(exclude_id=active_view.Id)
    if not candidate_views:
        ui.alert("No other valid views found in the project.", title=TITLE)
        script.exit()

    source_sb_id    = get_scope_box_id(active_view)
    source_sb_name  = get_scope_box_name(source_sb_id)
    has_sb          = source_sb_id != ElementId.InvalidElementId
    views_on_sheets = get_views_on_sheets()
    print_sets      = get_print_sets()

    all_items = []
    for v in candidate_views:
        sb_id       = get_scope_box_id(v)
        sb_match    = has_sb and sb_id == source_sb_id
        on_sheet    = v.Id in views_on_sheets
        in_ps_names = set(ps_name for ps_name, ps_ids in print_sets if v.Id in ps_ids)
        all_items.append(ViewItem(v, get_scope_box_name(sb_id), sb_match,
                                  on_sheet, in_ps_names))

    # The subtitle is composed here and passed in, rather than poked into the
    # title bar afterwards: the chrome belongs to the library, and its internal
    # element names are not a contract a tool may reach for.
    subtitle = u"source: {}   |   grids: {}   |   scope box: {}".format(
        active_view.Name,
        u", ".join(sorted(g.Name for g in grids)),
        source_sb_name if source_sb_name else u"none",
    )

    win = ui.parse(
        TITLE,
        subtitle,
        _BODY, _FOOTER,
        width=700, height=640,
    )

    form = MatchGridForm(win, all_items, has_sb, print_sets)
    form.show()

    target_views = form.result
    if not target_views:
        return

    # The line of each grid as the active view shows it, read once. A grid
    # with no line in the active view (hidden there) is the only one left out.
    sources = {}
    errors  = []
    for grid in grids:
        if not isinstance(grid.Curve, Line):
            errors.append(u"Grid '{}': curved grids are not supported".format(grid.Name))
            continue
        src = source_curve(grid, active_view)
        if src is None:
            errors.append(u"Grid '{}': not drawn in the active view".format(grid.Name))
        else:
            sources[grid.Id] = src

    # ── Transaction ───────────────────────────────────────────────────────────
    ok_count      = 0
    clamped_count = 0
    skip_count    = 0
    skipped_detail = []

    with Transaction(doc, TITLE) as t:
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
                src = sources.get(grid.Id)
                if src is None:
                    continue
                if grid.Id not in visible_grid_ids:
                    skip_count += 1
                    skipped_detail.append(u"Grid '{}' not visible in '{}'".format(
                        grid.Name, target_view.Name))
                    continue

                success, msg, was_clamped = copy_2d_extents(src, grid, target_view)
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

    ui.alert(u"\n".join(lines), title=TITLE)


with usage.tool_run(__file__) as run:
    if __name__ == "__main__":
        try:
            main()
        except Exception:
            run.error()
            traceback.print_exc()

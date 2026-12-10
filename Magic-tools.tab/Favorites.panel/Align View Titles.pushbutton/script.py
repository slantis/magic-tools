# -*- coding: utf-8 -*-
__title__ = "Align\nView Titles"
__author__ = "slantis"
__doc__ = ("Aligns view title labels to a consistent position across selected sheets. "
           "A selected viewport is the reference (with several selected, pick which); "
           "with none, pick it from a list. Then choose which sheets to update. "
           "Legends are skipped automatically.")

import traceback

from slantisui import ui
import usage

import clr
clr.AddReference('PresentationFramework')
clr.AddReference('PresentationCore')
clr.AddReference('WindowsBase')

from System.Windows import RoutedEventHandler
from System.Windows.Controls import CheckBox as WpfCheckBox
from System.Collections.ObjectModel import ObservableCollection

from pyrevit import revit, script
from Autodesk.Revit.DB import (
    FilteredElementCollector, ViewSheet, Viewport, ViewType, XYZ
)

doc   = revit.doc
uidoc = revit.uidoc


# ── Collect all non-legend viewports ─────────────────────────────────────────

class VpRefRow(object):
    def __init__(self, vp, sheet, view):
        self._vp    = vp
        self._sheet = sheet
        self._view  = view

    @property
    def SheetNum(self):   return self._sheet.SheetNumber
    @property
    def SheetName(self):  return self._sheet.Name
    @property
    def ViewName(self):   return self._view.Name


with usage.tool_run(__file__) as run:
    try:
        all_sheets = sorted(
            FilteredElementCollector(doc).OfClass(ViewSheet).ToElements(),
            key=lambda s: s.SheetNumber
        )

        all_vp_rows = []
        for sheet in all_sheets:
            for vpid in sheet.GetAllViewports():
                vp   = doc.GetElement(vpid)
                view = doc.GetElement(vp.ViewId)
                if view is None or view.ViewType == ViewType.Legend:
                    continue
                all_vp_rows.append(VpRefRow(vp, sheet, view))

        if not all_vp_rows:
            ui.alert(u"No non-legend viewports found on any sheet in this document.",
                     title="Align View Titles")
            script.exit()

        # The selection comes first. One selected viewport is the reference and step 1
        # is skipped; several narrow step 1's list to them, to say which one; none
        # keeps the whole list.
        _sel_ids = list(uidoc.Selection.GetElementIds())
        pre_rows = [row for row in all_vp_rows
                    if any(row._vp.Id.Equals(eid) for eid in _sel_ids)]
        step1_rows = pre_rows if len(pre_rows) > 1 else all_vp_rows


        # ── Step 1 XAML — Reference picker ───────────────────────────────────────────

        _REF_BODY = """
  <Grid>
    <Grid.RowDefinitions>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="*"/>
    </Grid.RowDefinitions>

    <TextBox x:Name="txtRefSearch" Grid.Row="0" Margin="0,0,0,8"
             ToolTip="Filter by sheet number, sheet name, or view name..."/>

    <Border Grid.Row="1" CornerRadius="8" Background="#FFFFFF"
            BorderBrush="#ECE9E4" BorderThickness="1" ClipToBounds="True">
      <DataGrid x:Name="refGrid"
                AutoGenerateColumns="False"
                CanUserAddRows="False"
                CanUserSortColumns="True"
                SelectionMode="Single">
        <DataGrid.Columns>
          <DataGridTextColumn Header="#"     Width="70"  Binding="{Binding SheetNum}"  IsReadOnly="True"/>
          <DataGridTextColumn Header="SHEET" Width="180" Binding="{Binding SheetName}" IsReadOnly="True"/>
          <DataGridTextColumn Header="VIEW"  Width="*"   Binding="{Binding ViewName}"  IsReadOnly="True"/>
        </DataGrid.Columns>
      </DataGrid>
    </Border>
  </Grid>
"""

        _REF_FOOTER = """
  <Grid>
    <StackPanel HorizontalAlignment="Left" Orientation="Horizontal">
      <Button x:Name="btnPickModel" Content="Pick from model" Style="{StaticResource BtnGhost}"/>
    </StackPanel>
    <StackPanel HorizontalAlignment="Right" Orientation="Horizontal">
      <TextBlock x:Name="lblRefCount" VerticalAlignment="Center"
                 Foreground="#A6A199" FontSize="11.5" Margin="0,0,16,0"/>
      <Button x:Name="btnRefSelect" Content="Use as Reference" Style="{StaticResource BtnPrimary}" Margin="0,0,8,0"/>
      <Button x:Name="btnRefCancel" Content="Cancel"           Style="{StaticResource BtnGhost}"/>
    </StackPanel>
  </Grid>
"""

        ref_win       = ui.parse(
            "Align View Titles",
            (u"Step 1 of 2 - Which selected viewport is the reference?" if len(pre_rows) > 1
             else u"Step 1 of 2 - Pick reference viewport"),
            _REF_BODY, _REF_FOOTER, width=680, height=480,
            context=(
                u"Select the viewport whose title position you want to copy to all other sheets. "
                u"The title's current position on this viewport becomes the alignment target."
            )
        )
        ref_grid      = ref_win.FindName("refGrid")
        txtRefSearch  = ref_win.FindName("txtRefSearch")
        lblRefCount   = ref_win.FindName("lblRefCount")
        btnRefSelect  = ref_win.FindName("btnRefSelect")
        btnRefCancel  = ref_win.FindName("btnRefCancel")
        btnPickModel  = ref_win.FindName("btnPickModel")

        ref_items = ObservableCollection[VpRefRow]()
        ref_grid.ItemsSource = ref_items

        selected_ref    = [None]   # set by list selection
        pick_from_model = [False]  # set by "Pick from model" button


        def refresh_ref(s=None, e=None):
            query = txtRefSearch.Text.strip().lower()
            ref_items.Clear()
            for row in step1_rows:
                if not query or (
                    query in row.SheetNum.lower() or
                    query in row.SheetName.lower() or
                    query in row.ViewName.lower()
                ):
                    ref_items.Add(row)
            lblRefCount.Text = u"{} viewport(s)".format(len(ref_items))


        def on_ref_select(s, e):
            sel = ref_grid.SelectedItem
            if sel is None:
                ui.alert(u"Select a viewport first.", title="Align View Titles")
                return
            selected_ref[0] = sel
            ref_win.Close()


        def on_pick_model(s, e):
            pick_from_model[0] = True
            ref_win.Close()


        txtRefSearch.TextChanged += refresh_ref
        btnRefSelect.Click       += on_ref_select
        btnPickModel.Click       += on_pick_model
        btnRefCancel.Click       += lambda s, e: ref_win.Close()

        if len(pre_rows) == 1:
            selected_ref[0] = pre_rows[0]
        else:
            refresh_ref()
            ref_win.ShowDialog()

        # ── Resolve reference viewport ────────────────────────────────────────────────

        if pick_from_model[0]:
            from Autodesk.Revit.UI.Selection import ISelectionFilter, ObjectType

            class ViewportFilter(ISelectionFilter):
                def AllowElement(self, el):
                    return isinstance(el, Viewport)
                def AllowReference(self, ref, pt):
                    return True

            try:
                picked = uidoc.Selection.PickObject(
                    ObjectType.Element,
                    ViewportFilter(),
                    "Click the reference viewport whose title position you want to copy"
                )
                ref_vp = doc.GetElement(picked.ElementId)
            except Exception:
                script.exit()

        elif selected_ref[0] is not None:
            ref_vp = selected_ref[0]._vp

        else:
            script.exit()

        # Build a lightweight row for the subtitle (works for both paths)
        ref_view  = doc.GetElement(ref_vp.ViewId)
        ref_sheet = None
        for s in all_sheets:
            if ref_vp.Id in [vid for vid in s.GetAllViewports()]:
                ref_sheet = s
                break
        _ref_sheet_num  = ref_sheet.SheetNumber if ref_sheet else u"?"
        _ref_view_name  = ref_view.Name if ref_view else u"?"

        ref_offset  = ref_vp.LabelOffset
        ref_outline = ref_vp.GetBoxOutline()
        # LabelOffset anchor in Revit is the bottom-LEFT corner of the viewport outline.
        # Using the center for X fails for viewports of different sizes/scales because the
        # title family's internal offset is constant -- it doesn't scale with viewport width.
        # Anchoring both X and Y to MinimumPoint lets that constant cancel out when
        # computing the difference between ref and target.
        ref_abs_label_x = ref_outline.MinimumPoint.X + ref_offset.X
        ref_abs_label_y = ref_outline.MinimumPoint.Y + ref_offset.Y


        # ── Step 2: collect sheets ────────────────────────────────────────────────────

        def _non_legend_count(sheet):
            count = 0
            for vpid in sheet.GetAllViewports():
                vp   = doc.GetElement(vpid)
                view = doc.GetElement(vp.ViewId)
                if view is not None and view.ViewType != ViewType.Legend:
                    count += 1
            return count


        class SheetRow(object):
            def __init__(self, sheet):
                self._sheet  = sheet
                self._count  = _non_legend_count(sheet)
                self.Checked = False   # bound TwoWay by the tick column; state lives here
                                        # so filtering the grid never loses a selection.

            @property
            def Number(self):    return self._sheet.SheetNumber
            @property
            def Name(self):      return self._sheet.Name
            @property
            def ViewCount(self): return str(self._count)


        all_sheet_rows = [SheetRow(s) for s in all_sheets if s.GetAllViewports()]

        if not all_sheet_rows:
            ui.alert(u"No sheets with viewports found in this document.",
                     title="Align View Titles")
            script.exit()


        # ── Step 2 XAML — Sheet picker ────────────────────────────────────────────────

        _BODY = """
  <Grid>
    <Grid.RowDefinitions>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="*"/>
    </Grid.RowDefinitions>

    <TextBox x:Name="txtSearch" Grid.Row="0" Margin="0,0,0,8"
             ToolTip="Filter sheets by number or name..."/>

    <Grid Grid.Row="1" Margin="0,0,0,8">
      <StackPanel HorizontalAlignment="Left" Orientation="Horizontal">
        <Button x:Name="btnAll" Content="Select all" Style="{StaticResource BtnGhost}" Padding="12,7"/>
      </StackPanel>
      <TextBlock x:Name="lblCount" HorizontalAlignment="Right" VerticalAlignment="Center"
                 Foreground="#A6A199" FontSize="11.5"/>
    </Grid>

    <Border Grid.Row="2" CornerRadius="8" Background="#FFFFFF"
            BorderBrush="#ECE9E4" BorderThickness="1" ClipToBounds="True">
      <DataGrid x:Name="grid"
                AutoGenerateColumns="False"
                CanUserAddRows="False"
                CanUserSortColumns="True"
                SelectionMode="Single">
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
          <DataGridTextColumn Header="NUMBER" Width="90"  Binding="{Binding Number}"    IsReadOnly="True"/>
          <DataGridTextColumn Header="NAME"   Width="*"   Binding="{Binding Name}"      IsReadOnly="True"/>
          <DataGridTextColumn Header="VIEWS"  Width="60"  Binding="{Binding ViewCount}" IsReadOnly="True"/>
        </DataGrid.Columns>
      </DataGrid>
    </Border>
  </Grid>
"""

        _FOOTER = """
  <Grid>
    <StackPanel HorizontalAlignment="Right" Orientation="Horizontal">
      <Button x:Name="btnApply"  Content="Align Titles" Style="{StaticResource BtnPrimary}" Margin="0,0,8,0"/>
      <Button x:Name="btnCancel" Content="Cancel"       Style="{StaticResource BtnGhost}"/>
    </StackPanel>
  </Grid>
"""

        win       = ui.parse(
            "Align View Titles",
            u"Step 2 of 2 - Reference: {} / {}".format(_ref_sheet_num, _ref_view_name),
            _BODY, _FOOTER, width=680, height=560,
            context=(
                u"Select the sheets whose view titles should be moved to match the reference. "
                u"Legends on any sheet are skipped."
            )
        )
        grid      = win.FindName("grid")
        txtSearch = win.FindName("txtSearch")
        lblCount  = win.FindName("lblCount")
        btnAll    = win.FindName("btnAll")
        btnApply  = win.FindName("btnApply")
        btnCancel = win.FindName("btnCancel")

        items = ObservableCollection[SheetRow]()
        grid.ItemsSource = items

        # Mutable container -- on_apply stores results here so show_report
        # is called after ShowDialog() fully returns (avoids WPF window lifecycle issues).
        apply_result = [None]
        visible_rows = [all_sheet_rows]   # currently filtered/visible rows (Select all scope)


        def _update_count():
            total   = len(all_sheet_rows)
            checked = sum(1 for r in all_sheet_rows if r.Checked)
            shown   = len(visible_rows[0])
            lblCount.Text = u"{} selected   |   {} of {} sheet(s)".format(checked, shown, total)
            visible_all_on = bool(visible_rows[0]) and all(r.Checked for r in visible_rows[0])
            btnAll.Content = u"Clear all" if visible_all_on else u"Select all"


        def refresh(s=None, e=None):
            query = txtSearch.Text.strip().lower()
            shown = [row for row in all_sheet_rows
                     if not query or query in row.Number.lower() or query in row.Name.lower()]
            visible_rows[0] = shown
            items.Clear()
            for row in shown:
                items.Add(row)
            _update_count()


        def on_select_all(s, e):
            shown = visible_rows[0]
            turn_on = not (shown and all(r.Checked for r in shown))
            for r in shown:
                r.Checked = turn_on
            refresh()   # rebinds the rows so the ticks redraw


        def on_check(s, e):
            # CheckBox.ClickEvent, not Checked/Unchecked: those also fire while WPF
            # renders virtualized rows, which would miscount the selection on scroll.
            _update_count()


        def on_apply(s, e):
            selected = [row for row in all_sheet_rows if row.Checked]
            if not selected:
                ui.alert(u"Select at least one sheet.", title="Align View Titles")
                return

            n_aligned, n_legend = 0, 0
            report_lines = [
                u"Reference: {} -- {}".format(_ref_sheet_num, _ref_view_name),
                u"",
            ]

            with revit.Transaction("Align View Titles"):
                for row in selected:
                    sheet = row._sheet
                    sh_aligned, sh_legend = 0, 0
                    for vpid in sheet.GetAllViewports():
                        vp   = doc.GetElement(vpid)
                        if vp is None:
                            continue
                        view = doc.GetElement(vp.ViewId)
                        if view is None:
                            continue
                        if view.ViewType == ViewType.Legend:
                            sh_legend += 1
                            n_legend  += 1
                            continue
                        vp_outline = vp.GetBoxOutline()
                        needed_x = ref_abs_label_x - vp_outline.MinimumPoint.X
                        needed_y = ref_abs_label_y - vp_outline.MinimumPoint.Y
                        vp.LabelOffset = XYZ(needed_x, needed_y, 0)
                        sh_aligned += 1
                        n_aligned  += 1

                    legend_note = u"  ({} legend skipped)".format(sh_legend) if sh_legend else u""
                    report_lines.append(
                        u"{}  {}  -- {} aligned{}".format(
                            row.Number, row.Name, sh_aligned, legend_note
                        )
                    )

            report_lines += [
                u"",
                u"Total aligned  : {}".format(n_aligned),
                u"Legends skipped: {}".format(n_legend),
            ]
            apply_result[0] = {
                "lines":    report_lines,
                "aligned":  n_aligned,
                "legend":   n_legend,
                "n_sheets": len(selected),
            }
            win.Close()


        txtSearch.TextChanged += refresh
        btnAll.Click          += on_select_all
        btnApply.Click        += on_apply
        btnCancel.Click       += lambda s, e: win.Close()
        grid.AddHandler(WpfCheckBox.ClickEvent, RoutedEventHandler(on_check), True)

        refresh()
        win.ShowDialog()

        # ShowDialog() has returned -- safe to open a new window now
        if apply_result[0] is not None:
            r = apply_result[0]
            ui.show_report(
                text     = u"\n".join(r["lines"]),
                title    = u"Align View Titles",
                subtitle = u"{} titles aligned across {} sheets".format(r["aligned"], r["n_sheets"]),
                summary  = u"Aligned {}    Skipped {}".format(r["aligned"], r["legend"]),
            )
    except Exception:
        run.error()
        traceback.print_exc()

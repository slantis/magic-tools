# -*- coding: utf-8 -*-
"""Match Reference Sheet Plan: the window.

Only XAML, rows and build_window(): no Revit import, so it can be rendered
off-screen for a look. The handlers live in the
tool's script.py (the window is modal, so they live as long as the script) and
everything that touches the model lives in lib/refsheet.py.

One window, few decisions: the reference sheet, which sheets (only sheets that hold
one plan view; at the reference's scale; a search, one chip per kind of plan,
then ticks) and what to copy (four ticks, all on). One list: with one plan per
sheet there is nothing to pair, so there is no pair table. Compare
fills one column per check (position, crop, title, north arrow) and a note
for each sheet, without changing anything; Apply does it for real.
"""

import clr
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

from slantisui import ui

TITLE = u"Match Reference Sheet Plan"

TONE_OK = u"#202022"
TONE_SKIP = u"#B85A00"
TONE_FAIL = u"#B3261E"
TONE_IDLE = u"#77736C"


class SheetRow(object):
    """A target sheet in the left list. Checked is bound TwoWay, so the state
    lives here and survives the list being filtered."""

    def __init__(self, sheet, number, name, checked, kind=u"", views=u""):
        self._sheet = sheet
        self.Number = number
        self.Name = name
        self.Checked = checked
        self._kind = kind      # "Floor plans": the chip it counts under
        self.Sheet = u"{}  {}".format(number, name)   # the SHEET column
        self.View = views      # the VIEW column: its views, legends left out
        self.Tone = TONE_IDLE
        self.show(None)

    def show(self, cell):
        """One column per check, filled by Compare (empty before)."""
        cell = cell or {}
        self.PosCell = cell.get(u"position", u"")
        self.CropCell = cell.get(u"crop", u"")
        self.TitleCell = cell.get(u"title", u"")
        self.NorthCell = cell.get(u"north", u"")
        self.Note = cell.get(u"note", u"")


_BODY = u"""
  <Grid>
    <Grid.Resources>
      <BooleanToVisibilityConverter x:Key="B2V"/>
    </Grid.Resources>
    <Grid.RowDefinitions>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="*"/>
    </Grid.RowDefinitions>

    <Grid Grid.Row="0" Margin="0,0,0,14">
      <Grid.ColumnDefinitions>
        <ColumnDefinition Width="*"/>
        <ColumnDefinition Width="16"/>
        <ColumnDefinition Width="200"/>
      </Grid.ColumnDefinitions>
      <StackPanel Grid.Column="0">
        <TextBlock Text="REFERENCE SHEET" Style="{StaticResource SectionHead}" Margin="0,0,0,6"/>
        <ComboBox x:Name="cmbRef"
                  ToolTip="The sheet that is already right. Every ticked sheet is made to look like it: same view position, crop, title and north arrow. Only sheets that hold one plan view are offered."/>
      </StackPanel>
      <StackPanel Grid.Column="2">
        <TextBlock Text="SCALE" Style="{StaticResource SectionHead}" Margin="0,0,0,6"/>
        <TextBlock x:Name="lblScale" FontSize="13" Margin="0,6,0,0"
                   ToolTip="The reference view's scale. Only sheets whose plan has this scale are listed: at another scale the same spot on the sheet means another spot in the model."/>
      </StackPanel>
    </Grid>

    <StackPanel Grid.Row="1" Orientation="Horizontal" Margin="0,0,0,14">
      <TextBlock Text="COPY" Style="{StaticResource SectionHead}" Margin="0,0,16,0" VerticalAlignment="Center"/>
      <CheckBox x:Name="chkPosition" Content="View position" IsChecked="True" Margin="0,0,20,0"
                ToolTip="Moves each plan view so the center of the reference crop lands on the same spot of the sheet as on the reference. Measured on a model point, never on the viewport box (loose annotations stretch the box). Views at another scale or turned differently are skipped and reported."/>
      <CheckBox x:Name="chkCrop" Content="Crop" IsChecked="True" Margin="0,0,20,0"
                ToolTip="Gives each plan view the reference's crop: its rectangle, the outline drawn on it, or its scope box. A crop that is off gets turned on. Split crops and the annotation crop are not copied, and the report says so. Changing a crop changes the view everywhere it shows, not only on this sheet."/>
      <CheckBox x:Name="chkTitle" Content="Title" IsChecked="True" Margin="0,0,20,0"
                ToolTip="Puts the view title where the reference has it, with the same viewport type and title line length. Placed after the view moved, so it follows the view's final spot."/>
      <CheckBox x:Name="chkNorth" Content="North arrow" IsChecked="True"
                ToolTip="Moves the sheet's north arrow (a generic annotation whose family name says NORTH) onto the reference's. With several on a sheet, each one follows the view it sits next to."/>
    </StackPanel>

    <Grid Grid.Row="2">

      <Grid Grid.Column="0">
        <Grid.RowDefinitions>
          <RowDefinition Height="Auto"/>
          <RowDefinition Height="Auto"/>
          <RowDefinition Height="Auto"/>
          <RowDefinition Height="*"/>
          <RowDefinition Height="Auto"/>
        </Grid.RowDefinitions>
        <Grid Grid.Row="0" Margin="0,0,0,8">
          <TextBlock Text="SHEETS TO MATCH" Style="{StaticResource SectionHead}" Margin="0" VerticalAlignment="Center"
                     ToolTip="Only sheets that hold one plan view are listed (floor, ceiling, structural or area plan). Legends and schedules do not count and are never touched. Click a kind of plan below to tick or untick all of its sheets."/>
          <Button x:Name="btnAll" Content="Select all" Style="{StaticResource BtnGhost}"
                  Padding="10,4" HorizontalAlignment="Right"/>
        </Grid>
        <Grid Grid.Row="1" Margin="0,0,0,8">
          <TextBox x:Name="txtFind"
                   ToolTip="Shows only the sheets whose number, name or views hold this text. Ticks are kept while you search."/>
          <TextBlock x:Name="lblFindHint" Text="Find a sheet or a view" IsHitTestVisible="False"
                     Foreground="#A6A199" FontSize="12" Margin="10,0,0,0" VerticalAlignment="Center"/>
        </Grid>
        <WrapPanel x:Name="pnlKinds" Grid.Row="2" Margin="0,0,0,8"
                   ToolTip="Each kind of plan in the list, with how many sheets show it. Click one to tick or untick all of them."/>
        <Border Grid.Row="3" CornerRadius="8" Background="#FFFFFF"
                BorderBrush="#ECE9E4" BorderThickness="1" ClipToBounds="True">
          <DataGrid x:Name="gridSheets" AutoGenerateColumns="False" CanUserAddRows="False"
                    CanUserSortColumns="True" SelectionMode="Single">
            <DataGrid.Columns>
              <DataGridTemplateColumn Width="40">
                <DataGridTemplateColumn.CellTemplate>
                  <DataTemplate>
                    <CheckBox Style="{StaticResource BrandCheck}" HorizontalAlignment="Center"
                              IsChecked="{Binding Checked, Mode=TwoWay, UpdateSourceTrigger=PropertyChanged}"/>
                  </DataTemplate>
                </DataGridTemplateColumn.CellTemplate>
              </DataGridTemplateColumn>
              <DataGridTextColumn Header="SHEET" Width="*" Binding="{Binding Sheet}" IsReadOnly="True">
                <DataGridTextColumn.ElementStyle>
                  <Style TargetType="TextBlock">
                    <Setter Property="TextTrimming" Value="CharacterEllipsis"/>
                    <Setter Property="ToolTip" Value="{Binding Sheet}"/>
                  </Style>
                </DataGridTextColumn.ElementStyle>
              </DataGridTextColumn>
              <DataGridTextColumn Header="VIEW" Width="*" Binding="{Binding View}" IsReadOnly="True">
                <DataGridTextColumn.ElementStyle>
                  <Style TargetType="TextBlock">
                    <Setter Property="TextTrimming" Value="CharacterEllipsis"/>
                    <Setter Property="ToolTip" Value="{Binding View}"/>
                  </Style>
                </DataGridTextColumn.ElementStyle>
              </DataGridTextColumn>
              <DataGridTemplateColumn Header="POSITION" Width="100">
                <DataGridTemplateColumn.CellTemplate>
                  <DataTemplate>
                    <TextBlock Text="{Binding PosCell}" Foreground="{Binding Tone}"
                               TextTrimming="CharacterEllipsis" ToolTip="{Binding PosCell}"/>
                  </DataTemplate>
                </DataGridTemplateColumn.CellTemplate>
              </DataGridTemplateColumn>
              <DataGridTemplateColumn Header="CROP" Width="*">
                <DataGridTemplateColumn.CellTemplate>
                  <DataTemplate>
                    <TextBlock Text="{Binding CropCell}" Foreground="{Binding Tone}"
                               TextTrimming="CharacterEllipsis" ToolTip="{Binding CropCell}"/>
                  </DataTemplate>
                </DataGridTemplateColumn.CellTemplate>
              </DataGridTemplateColumn>
              <DataGridTemplateColumn Header="TITLE" Width="110">
                <DataGridTemplateColumn.CellTemplate>
                  <DataTemplate>
                    <TextBlock Text="{Binding TitleCell}" Foreground="{Binding Tone}"
                               TextTrimming="CharacterEllipsis" ToolTip="{Binding TitleCell}"/>
                  </DataTemplate>
                </DataGridTemplateColumn.CellTemplate>
              </DataGridTemplateColumn>
              <DataGridTemplateColumn Header="NORTH ARROW" Width="110">
                <DataGridTemplateColumn.CellTemplate>
                  <DataTemplate>
                    <TextBlock Text="{Binding NorthCell}" Foreground="{Binding Tone}"
                               TextTrimming="CharacterEllipsis" ToolTip="{Binding NorthCell}"/>
                  </DataTemplate>
                </DataGridTemplateColumn.CellTemplate>
              </DataGridTemplateColumn>
              <DataGridTemplateColumn Header="NOTE" Width="*">
                <DataGridTemplateColumn.CellTemplate>
                  <DataTemplate>
                    <TextBlock Text="{Binding Note}" Foreground="{Binding Tone}"
                               TextTrimming="CharacterEllipsis" ToolTip="{Binding Note}"/>
                  </DataTemplate>
                </DataGridTemplateColumn.CellTemplate>
              </DataGridTemplateColumn>
            </DataGrid.Columns>
          </DataGrid>
        </Border>
        <TextBlock x:Name="lblHidden" Grid.Row="4" Margin="2,6,0,0" FontSize="11.5"
                   Foreground="#A6A199" TextWrapping="Wrap"/>
      </Grid>

    </Grid>
  </Grid>
"""

_FOOTER = u"""
  <Grid>
    <TextBlock x:Name="lblStatus" VerticalAlignment="Center" FontSize="11.5"
               Foreground="#A6A199" TextTrimming="CharacterEllipsis" Margin="0,0,300,0"/>
    <StackPanel HorizontalAlignment="Right" Orientation="Horizontal">
      <Button x:Name="btnCompare" Content="Compare" Style="{StaticResource BtnGhost}" Margin="0,0,8,0"
              ToolTip="Preview: works out every change and shows it in the table, then undoes it. Nothing in the model changes."/>
      <Button x:Name="btnApply" Content="Apply" Style="{StaticResource BtnPrimary}" Margin="0,0,8,0"
              ToolTip="Makes the changes, all in one step: a single Ctrl+Z undoes all of it."/>
      <Button x:Name="btnClose" Content="Close" Style="{StaticResource BtnGhost}"/>
    </StackPanel>
  </Grid>
"""

CONTEXT = (u"Pick the sheet that is already right and tick the sheets to make like it. "
           u"Compare shows what would move without changing anything; Apply does it in one undoable step.")

NAMES = ("cmbRef", "lblScale", "chkPosition", "chkCrop",
         "chkTitle", "chkNorth", "btnAll", "txtFind", "lblFindHint", "pnlKinds",
         "gridSheets", "lblHidden", "lblStatus", "btnCompare", "btnApply", "btnClose")


def build_window():
    """The parsed window and its named controls, as a dict."""
    win = ui.parse(TITLE, u"Pick the reference sheet", _BODY, _FOOTER,
                   width=1400, height=720, context=CONTEXT)
    parts = dict((n, win.FindName(n)) for n in NAMES)
    return win, parts

# -*- coding: utf-8 -*-
"""A foldable tree of tri-state ticks, drawn as a flat DataGrid.

The same tree Replace In-Place picks its families from: one row per visible
node, a chevron to fold, a tick on every row (a group's tick shows a dash
while only some of its leaves are ticked), a muted note on the right (a
count, a scope box). Nodes tell the grid when they change
(INotifyPropertyChanged), so a tick repaints its parents and children in
place, without rebinding the grid and losing the scroll.

What is ticked lives in one set of leaf keys owned by the caller, not on the
nodes, so a rebuild (a new search, a new filter) keeps the ticks.

Usage:
    body = ... + checktree.grid_xaml("grid") + ...
    tree = checktree.Tree(win.FindName("grid"), on_tick=update_count)
    roots = [group nodes, each with children, leaves carrying a key]
    tree.show(roots, open_all=bool(search_text))
"""

import clr
clr.AddReference('PresentationFramework')
clr.AddReference('PresentationCore')
clr.AddReference('WindowsBase')
# INotifyPropertyChanged has to be reachable before the import below: on
# .NET 8 (Revit 2025+) it is not in the WPF assemblies. Replace In-Place, the
# tool this tree comes from, gets it after referencing these two.
clr.AddReference('System')
clr.AddReference('System.Windows.Forms')

from System.Collections.ObjectModel import ObservableCollection
from System.ComponentModel import INotifyPropertyChanged, PropertyChangedEventArgs
from System.Windows import FontWeights, RoutedEventHandler, Thickness
from System.Windows.Controls import CheckBox, DataGridRow
from System.Windows.Media import VisualTreeHelper

from slantisui import ui

CHEV_OPEN = u"\u25be"
CHEV_SHUT = u"\u25b8"
STEP = 22                      # indent per level, in pixels


_GRID = u'''
      <Border __ROW__CornerRadius="8" Background="__CARD_BG__"
              BorderBrush="__CARD_BD__" BorderThickness="1" ClipToBounds="True">
        <DataGrid x:Name="__NAME__" AutoGenerateColumns="False"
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
                              IsThreeState="False"
                              IsChecked="{Binding Checked, Mode=TwoWay, UpdateSourceTrigger=PropertyChanged}"
                              VerticalAlignment="Center" Margin="2,0,10,0"/>
                    <TextBlock DockPanel.Dock="Right" Text="{Binding Note}"
                               Foreground="__MUTED__" FontSize="11.5"
                               VerticalAlignment="Center" Margin="10,0,6,0"/>
                    <TextBlock Text="{Binding Name}" FontWeight="{Binding NameWeight}"
                               VerticalAlignment="Center" TextTrimming="CharacterEllipsis"/>
                  </DockPanel>
                </DataTemplate>
              </DataGridTemplateColumn.CellTemplate>
            </DataGridTemplateColumn>
          </DataGrid.Columns>
        </DataGrid>
      </Border>
'''


def grid_xaml(name, grid_row=None):
    """The XAML of the tree: a card holding the DataGrid named `name`, placed
    in Grid.Row `grid_row` when given."""
    row = u'Grid.Row="{}" '.format(grid_row) if grid_row is not None else u''
    return (_GRID.replace(u"__ROW__", row).replace(u"__NAME__", name)
            .replace(u"__CARD_BG__", ui.CARD_BG).replace(u"__CARD_BD__", ui.CARD_BD)
            .replace(u"__DIM__", ui.TEXT_DIM).replace(u"__MUTED__", ui.TEXT_MUTED))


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


class Node(_Obs):
    """One row of the tree. A leaf carries `key` (its entry in the shared
    `ticked` set) and `item` (whatever the caller needs back); a group carries
    children. `node_key` names the row for its fold state."""

    def __init__(self, name, ticked, node_key, key=None, item=None, note=u""):
        _Obs.__init__(self)
        self.Name = name
        self.Note = note
        self.ticked = ticked
        self.node_key = node_key
        self.key = key
        self.item = item
        self.level = 0
        self.parent = None
        self.children = []
        self.expanded = False
        self.Pad = Thickness(0, 0, 0, 0)
        self.NameWeight = FontWeights.Normal

    def add(self, child):
        child.parent = self
        self.children.append(child)
        return child

    @property
    def Chevron(self):
        if not self.children:
            return u""
        return CHEV_OPEN if self.expanded else CHEV_SHUT

    def is_leaf(self):
        return not self.children

    def leaves(self):
        if self.is_leaf():
            return [self] if self.key is not None else []
        out = []
        for c in self.children:
            out.extend(c.leaves())
        return out

    def descendants(self):
        out = []
        for c in self.children:
            out.append(c)
            out.extend(c.descendants())
        return out

    @property
    def Checked(self):
        leaves = self.leaves()
        if not leaves:
            return False
        on = sum(1 for l in leaves if l.key in self.ticked)
        if on == len(leaves):
            return True
        return None if on else False

    @Checked.setter
    def Checked(self, value):
        self.set_checked(bool(value))

    def set_checked(self, value):
        for leaf in self.leaves():
            if value:
                self.ticked.add(leaf.key)
            else:
                self.ticked.discard(leaf.key)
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


def _place(nodes, level):
    for n in nodes:
        n.level = level
        n.Pad = Thickness(level * STEP, 0, 0, 0)
        n.NameWeight = FontWeights.SemiBold if n.children and level == 0 \
            else FontWeights.Normal
        _place(n.children, level + 1)


def flatten(nodes):
    """The rows to show: each node, then its children when it is open."""
    out = []
    for n in nodes:
        out.append(n)
        if n.expanded:
            out.extend(flatten(n.children))
    return out


def all_leaves(nodes):
    out = []
    for n in nodes:
        out.extend(n.leaves())
    return out


def _hit(src, tag):
    """The node whose element tagged `tag` a click landed on, or None."""
    node = src
    while node is not None:
        if tag is not None and getattr(node, "Tag", None) == tag:
            return getattr(node, "DataContext", None)
        if tag is None and isinstance(node, CheckBox):
            return getattr(node, "DataContext", None)
        if isinstance(node, DataGridRow):
            return None
        try:
            node = VisualTreeHelper.GetParent(node)
        except Exception:
            return None
    return None


def row_at(src):
    """The node of the row a click landed on, or None when it landed on a
    chevron, a tick, or outside any row (empty space, the scrollbar)."""
    if _hit(src, u"chev") is not None or _hit(src, None) is not None:
        return None
    node = src
    while node is not None:
        if isinstance(node, DataGridRow):
            return getattr(node, "DataContext", None)
        try:
            node = VisualTreeHelper.GetParent(node)
        except Exception:
            return None
    return None


def on_checkbox(src):
    """True when a click landed on a row's tick."""
    return _hit(src, None) is not None


class Tree(object):
    """Binds a list of root nodes to the DataGrid of grid_xaml() and keeps the
    fold state across rebuilds. `on_tick` runs after the person ticks or
    unticks a row."""

    def __init__(self, grid, on_tick=None):
        self.grid = grid
        self.on_tick = on_tick
        self.roots = []
        self.col = None
        self.expanded = set()
        grid.PreviewMouseLeftButtonDown += self._mouse_down
        # ClickEvent and not Checked/Unchecked: those also fire while WPF
        # draws virtualized rows, which would miscount on scroll.
        grid.AddHandler(CheckBox.ClickEvent, RoutedEventHandler(self._clicked), True)

    def show(self, roots, open_all=False):
        """Bind these roots. Groups open if they were open before, or all of
        them when `open_all` (a search is on, so the matches show)."""
        _place(roots, 0)
        for n in roots:
            for g in [n] + n.descendants():
                if g.children:
                    g.expanded = open_all or g.node_key in self.expanded
        self.roots = roots
        col = ObservableCollection[object]()
        for n in flatten(roots):
            col.Add(n)
        self.col = col
        self.grid.ItemsSource = col

    def leaves(self):
        """Every leaf under the roots shown, folded or not."""
        return all_leaves(self.roots)

    def set_all(self, value):
        for n in self.roots:
            n.set_checked(value)
        if self.on_tick:
            self.on_tick()

    def fold_all(self, expand):
        groups = [g for n in self.roots for g in [n] + n.descendants() if g.children]
        if expand:
            self.expanded.update(g.node_key for g in groups)
        else:
            self.expanded.difference_update(g.node_key for g in groups)
        self.show(self.roots, open_all=False)

    def toggle(self, node):
        col = self.col
        idx = col.IndexOf(node)
        if idx < 0 or not node.children:
            return
        node.expanded = not node.expanded
        if node.expanded:
            self.expanded.add(node.node_key)
            for i, n in enumerate(flatten(node.children)):
                col.Insert(idx + 1 + i, n)
        else:
            self.expanded.discard(node.node_key)
            while idx + 1 < col.Count and col[idx + 1].level > node.level:
                col.RemoveAt(idx + 1)
        node._raise("Chevron")

    def _mouse_down(self, _s, e):
        node = _hit(e.OriginalSource, u"chev")
        if node is not None:
            e.Handled = True
            self.toggle(node)

    def _clicked(self, _s, _e):
        if self.on_tick:
            self.on_tick()

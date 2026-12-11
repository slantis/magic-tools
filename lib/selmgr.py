# -*- coding: utf-8 -*-
"""Selection Manager -- window and every handler live HERE, not in the
pushbutton's script.py.

Why: this used to be a "clean engine" tool (`__cleanengine__ = True`, set
the day rocket mode was diagnosed to kill a modeless window's own
handlers). A clean engine reimports every lib/ module from scratch on
every single click -- that is what a clean engine IS -- and that reimport
reset lib/modeless.py's `_OPEN` registry (an empty dict, freshly defined)
on every execution. So `modeless.focus(TITLE)` could never find the
window the FIRST click had opened: a second click always built a second
window instead of bringing the first one to front (QA, 2026-09-24, bug 1;
a risk anticipated when `__cleanengine__` shipped: "the second click may open
a second window"). Find Room had the identical `__cleanengine__` flag and the
identical bug -- copying its focus()/show() call verbatim, which this tool
already did, changes nothing; QA simply tested it with the window already
closed between clicks.

Hosting the window and its handlers in a lib/ module instead survives in
sys.modules for as long as Revit runs (same shape lib/vtm.py uses for View
Template Manager, verified in Revit 2026-09-18), so the door's
`__persistentengine__ = True` WITHOUT `__cleanengine__` is enough: rocket
mode's per-click engine cleanup only tears down what a script.py itself
defined, never a module already sitting in sys.modules. That also means
`modeless.py` stays the SAME module instance across clicks, so its
`_OPEN` registry (and `focus()`) work exactly as designed.

The tree (2026-12-11) is the one Replace In-Place picks from, shared
through lib/checktree.py: category > family > type, one row per visible
node, a real tri-state tick on every row (a group shows a dash while only
some of its types are ticked), groups folded on opening with their element
count on the right. It replaces the earlier flat list of header pseudo-rows
with "[x]"/"[ ]"/"[-]" text marks. The ticks live in one set of type keys,
not on the rows, so a search keeps them; the grid repaints a
tick and its parents in place (INotifyPropertyChanged), never by rebinding,
which is what once looped Checked into a StackOverflow in the flat list.
"""

from System.Collections.Generic import List

from Autodesk.Revit.DB import Element, ElementId, FamilyInstance

from pyrevit import revit
from slantisui import ui
import checktree
import modeless

TITLE = u"Selection Manager"


# ---------------------------------------------------------------------------
# Rows: one per (category, family, type) in the selection
# ---------------------------------------------------------------------------

def _name(element):
    """Element.Name is ambiguous on ElementType under IronPython."""
    try:
        return Element.Name.__get__(element) or u""
    except Exception:
        try:
            return element.Name or u""
        except Exception:
            return u""


def _describe(doc, element):
    """(category, family, type) of one element, always three strings."""
    cat = u"(no category)"
    try:
        if element.Category is not None:
            cat = element.Category.Name
    except Exception:
        pass
    fam, typ = u"", u""
    try:
        if isinstance(element, FamilyInstance):
            fam = _name(element.Symbol.Family)
            typ = _name(element.Symbol)
        else:
            tid = element.GetTypeId()
            if tid is not None and tid != ElementId.InvalidElementId:
                etype = doc.GetElement(tid)
                if etype is not None:
                    fam = etype.FamilyName or u""
                    typ = _name(etype)
    except Exception:
        pass
    if not fam and not typ:
        typ = _name(element) or u"(no type)"
    return cat, fam, typ


class Row(object):
    """One (category, family, type) of the selection and its element ids.
    `key` is its entry in the tree's set of ticked keys."""

    def __init__(self, cat, fam, typ):
        self.Category = cat
        self.Family = fam
        self.Type = typ
        self.ids = []
        self.key = None
        self.Display = u""
        self.search_text = u""

    def finish(self):
        if self.Family and self.Type and self.Family != self.Type:
            self.Display = u"{0} : {1}".format(self.Family, self.Type)
        else:
            self.Display = self.Type or self.Family
        self.key = u"{0}|{1}|{2}".format(self.Category, self.Family, self.Type)
        self.search_text = (self.Category + u" " + self.Family + u" "
                            + self.Type).lower()
        return self


def build_rows(doc, uidoc):
    """Rows for the selection of `uidoc`, sorted by category, family, type."""
    buckets = {}
    for eid in uidoc.Selection.GetElementIds():
        element = doc.GetElement(eid)
        if element is None:
            continue
        key = _describe(doc, element)
        row = buckets.get(key)
        if row is None:
            row = buckets[key] = Row(*key)
        row.ids.append(eid)
    rows = [row.finish() for row in buckets.values()]
    rows.sort(key=lambda r: (r.Category.lower(), r.Family.lower(),
                             r.Type.lower()))
    return rows


def _count(rows):
    return u"{0}".format(sum(len(r.ids) for r in rows))


def build_tree(rows, ticked, query):
    """Category > family > type nodes for the rows matching the search. A
    family with one type in the selection is one row ("Family : Type"); a
    family with several opens into its types; an element with no family
    (a system category) is a type row right under its category."""
    query = (query or u"").strip().lower()
    cats = {}
    order = []
    for row in rows:
        if query and query not in row.search_text:
            continue
        if row.Category not in cats:
            cats[row.Category] = []
            order.append(row.Category)
        cats[row.Category].append(row)
    roots = []
    for cat in order:
        cat_rows = cats[cat]
        node = checktree.Node(cat, ticked, u"c:" + cat, note=_count(cat_rows))
        fams = {}
        fam_order = []
        for r in cat_rows:
            if r.Family not in fams:
                fams[r.Family] = []
                fam_order.append(r.Family)
            fams[r.Family].append(r)
        for fam in fam_order:
            fam_rows = fams[fam]
            if not fam or len(fam_rows) == 1:
                for r in fam_rows:
                    node.add(checktree.Node(r.Display, ticked, u"t:" + r.key,
                                            key=r.key, item=r,
                                            note=_count([r])))
                continue
            fnode = node.add(checktree.Node(
                fam, ticked, u"f:{0}|{1}".format(cat, fam), note=_count(fam_rows)))
            for r in fam_rows:
                fnode.add(checktree.Node(r.Type, ticked, u"t:" + r.key,
                                         key=r.key, item=r, note=_count([r])))
        roots.append(node)
    return roots


# ---------------------------------------------------------------------------
# XAML
# ---------------------------------------------------------------------------

_BODY = u"""
  <Grid>
    <Grid.RowDefinitions>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="*"/>
    </Grid.RowDefinitions>

    <Grid Grid.Row="0" Margin="0,0,0,12">
      <Grid.ColumnDefinitions>
        <ColumnDefinition Width="*"/>
        <ColumnDefinition Width="Auto"/>
        <ColumnDefinition Width="Auto"/>
      </Grid.ColumnDefinitions>
      <TextBox x:Name="txtFilter" Grid.Column="0" Height="34" Margin="0,0,8,0"
               ToolTip="Type to filter by category, family or type. The groups with a match open."/>
      <Button x:Name="btnExpandAll" Grid.Column="1" Content="__CHEV_OPEN__ all"
              Style="{StaticResource BtnGhost}" Margin="0,0,6,0"
              ToolTip="Open every group"/>
      <Button x:Name="btnCollapseAll" Grid.Column="2" Content="__CHEV_SHUT__ all"
              Style="{StaticResource BtnGhost}"
              ToolTip="Fold every group"/>
    </Grid>

    __TREE__
  </Grid>
""".replace(u"__CHEV_OPEN__", checktree.CHEV_OPEN) \
   .replace(u"__CHEV_SHUT__", checktree.CHEV_SHUT) \
   .replace(u"__TREE__", checktree.grid_xaml("grid", 1))

_FOOTER = u"""
  <Grid>
    <TextBlock x:Name="lblCount" VerticalAlignment="Center" Foreground="__MUTED__" FontSize="11.5"/>
    <StackPanel HorizontalAlignment="Right" Orientation="Horizontal">
      <Button x:Name="btnRefresh" Content="Refresh" Style="{StaticResource BtnGhost}"   Margin="0,0,8,0" ToolTip="Re-read what is selected in Revit now"/>
      <Button x:Name="btnAll"     Content="All"     Style="{StaticResource BtnGhost}"   Margin="0,0,8,0" ToolTip="Tick every type the search shows"/>
      <Button x:Name="btnNone"    Content="None"    Style="{StaticResource BtnGhost}"   Margin="0,0,8,0" ToolTip="Untick every type the search shows"/>
      <Button x:Name="btnInvert"  Content="Invert"  Style="{StaticResource BtnGhost}"   Margin="0,0,8,0" ToolTip="Invert every type the search shows"/>
      <Button x:Name="btnOK"      Content="Apply"   Style="{StaticResource BtnPrimary}" Margin="0,0,8,0" ToolTip="Select only the ticked types"/>
      <Button x:Name="btnCancel"  Content="Close"   Style="{StaticResource BtnGhost}"/>
    </StackPanel>
  </Grid>
""".replace(u"__MUTED__", ui.TEXT_MUTED)


# ---------------------------------------------------------------------------
# Window
# ---------------------------------------------------------------------------

def open_window():
    """Show the window, or bring the live one to front (the shape every
    modeless Magic Tools window follows, see lib/modeless.py and
    lib/vtm.py's own open_window).

    Reads `revit.doc`/`revit.uidoc` directly: safe here because this is
    the very first thing the door's click does, before any Transaction --
    it is ONLY unsafe to read `revit.doc` deep inside a function AFTER a
    Transaction already committed in this same run, when the builtin
    `__revit__` has gone stale (it goes to None after the first Transaction
    commits on the shared engine).
    """
    if modeless.focus(TITLE):
        return

    doc = revit.doc
    uidoc = revit.uidoc
    if doc is None:
        ui.alert(u"Open a project document first.", title=TITLE)
        return

    # The first read happens in the door's click, a valid API context;
    # every later one goes through modeless.run.
    rows = build_rows(doc, uidoc)

    win = ui.parse(
        TITLE,
        u"Carve the selection down to the type: untick what goes, Apply",
        _BODY, _FOOTER,
        width=560, height=640,
        context=u"Unticked types stay here as a pool: tick them again and Apply "
                u"to bring them back. Double click a type to keep only that one "
                u"within its category. The tick on a category or a family ticks "
                u"or clears all of it; the arrow next to it opens it.",
    )

    txt_filter = win.FindName("txtFilter")
    lbl_count = win.FindName("lblCount")

    # Every row starts ticked: the window opens keeping the whole selection.
    state = {'rows': rows, 'ticked': set(r.key for r in rows)}

    def update_count():
        all_rows = state['rows']
        kept = sum(len(r.ids) for r in all_rows if r.key in state['ticked'])
        total = sum(len(r.ids) for r in all_rows)
        if not all_rows:
            lbl_count.Text = u"Nothing selected in Revit. Select something and Refresh."
        else:
            lbl_count.Text = u"{0} of {1} elements kept, {2} types".format(
                kept, total, len(all_rows))

    tree = checktree.Tree(win.FindName("grid"), on_tick=update_count)

    def rebuild():
        roots = build_tree(state['rows'], state['ticked'], txt_filter.Text)
        tree.show(roots, open_all=bool((txt_filter.Text or u"").strip())
                  or len(roots) == 1)
        update_count()

    def visible_rows():
        """The rows the search shows: what All/None/Invert act on."""
        return [l.item for l in tree.leaves()]

    def on_invert(sender, e):
        ticked = state['ticked']
        for r in visible_rows():
            if r.key in ticked:
                ticked.discard(r.key)
            else:
                ticked.add(r.key)
        for n in tree.roots:
            n.touch()
        update_count()

    def on_double_click(sender, e):
        """Keep only the type under the mouse among the types of ITS OWN
        category: the fast way to isolate one type without losing the rest
        of the selection."""
        if checktree.on_checkbox(e.OriginalSource):
            return
        node = tree.grid.SelectedItem
        if node is None or node.key is None:
            return
        row = node.item
        for r in state['rows']:
            if r.Category == row.Category:
                if r is row:
                    state['ticked'].add(r.key)
                else:
                    state['ticked'].discard(r.key)
        for n in tree.roots:
            n.touch()
        update_count()

    def on_refresh(sender, e):
        def work(uiapp):
            # Reading the selection and the elements is API work: inside
            # the ExternalEvent, with the UIDocument Revit hands us.
            state['rows'] = build_rows(doc, uiapp.ActiveUIDocument)
            state['ticked'].clear()
            state['ticked'].update(r.key for r in state['rows'])
            rebuild()
        modeless.run(work, doc=doc, title=TITLE)

    def on_ok(sender, e):
        keep = []
        for r in state['rows']:
            if r.key in state['ticked']:
                keep.extend(r.ids)
        ids = List[ElementId](keep)

        def work(uiapp):
            # The window stays open: the pool of rows is kept, so an
            # unticked type can be ticked again and applied back.
            uiapp.ActiveUIDocument.Selection.SetElementIds(ids)
            update_count()

        modeless.run(work, doc=doc, title=TITLE)

    txt_filter.TextChanged += lambda s, e: rebuild()
    tree.grid.MouseDoubleClick += on_double_click
    win.FindName("btnExpandAll").Click += lambda s, e: tree.fold_all(True)
    win.FindName("btnCollapseAll").Click += lambda s, e: tree.fold_all(False)
    win.FindName("btnRefresh").Click += on_refresh
    win.FindName("btnAll").Click += lambda s, e: tree.set_all(True)
    win.FindName("btnNone").Click += lambda s, e: tree.set_all(False)
    win.FindName("btnInvert").Click += on_invert
    win.FindName("btnOK").Click += on_ok
    win.FindName("btnCancel").Click += lambda s, e: win.Close()

    rebuild()
    modeless.show(win, TITLE, doc=doc)
    txt_filter.Focus()

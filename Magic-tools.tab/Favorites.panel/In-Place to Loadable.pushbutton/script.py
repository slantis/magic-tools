# -*- coding: utf-8 -*-
"""Rebuild a Model In-Place family as a loadable family and swap every copy for it."""

__title__ = "In-Place\nto Loadable"
__author__ = "slantis"
__doc__ = (
    "Turns a Model In-Place family into a real loadable family (.rfa) and puts "
    "that family everywhere the in-place one was placed.\n\n"
    "How to use:\n"
    "1. Select one Model In-Place element (or run with nothing selected and "
    "pick it from the list).\n"
    "2. Name the new family, choose where the .rfa goes and hit Convert.\n"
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
    "The in-place family and its instances are deleted only if you tick the "
    "box. The model is modified but NOT saved."
)

import os
import re
import traceback

from pyrevit import revit, DB, script
from slantisui import ui
import usage

import clr
clr.AddReference("System.Windows.Forms")
from System.Windows.Forms import (FolderBrowserDialog, OpenFileDialog,
                                  DialogResult)

doc = revit.doc
uidoc = revit.uidoc
app = revit.HOST_APP.app

TOOL = u"In-Place to Loadable"

# Two instances count as "the same shape" when their bounding boxes match to
# within this, in feet (1/32").
BOX_TOL = 1.0 / 384.0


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


def _selected_in_place():
    """The in-place instance the user had selected, or None."""
    try:
        ids = list(uidoc.Selection.GetElementIds())
    except Exception:
        ids = []
    for i in ids:
        el = doc.GetElement(i)
        if isinstance(el, DB.FamilyInstance) and _is_in_place(el):
            return el
    return None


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

    <TextBlock Grid.Row="2" Style="{StaticResource SectionHead}" Text="NEW FAMILY NAME"/>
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


def _ask(family, instances, solid_count, mesh_count):
    """Return (name, folder, template, keep_category, delete_source) or None."""
    win = ui.parse(TOOL,
                   u"Rebuild the in-place geometry as a loadable family",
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

    try:
        cat_name = family.FamilyCategory.Name
    except Exception:
        cat_name = u'No category'

    lbl_family.Text = _name(family)
    lbl_detail.Text = u"{}   |   {} instance(s) in this model".format(
        cat_name, len(instances))
    lbl_count.Text = u"{} solid(s) will be rebuilt".format(solid_count)
    if mesh_count:
        lbl_count.Text += u"   |   {} mesh-only bit(s) cannot be".format(mesh_count)

    taken = _family_names()
    proposed = _sanitize(_name(family))
    if proposed in taken:
        proposed = _sanitize(proposed + u' Loadable')
        suffix = 2
        while proposed in taken:
            proposed = _sanitize(_name(family) + u' Loadable ' + str(suffix))
            suffix += 1
    txt_name.Text = proposed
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
        elif name != _sanitize(name):
            problem = u"That name has characters Revit will not accept."
        elif name in taken:
            problem = u"A family called '{}' is already in this model.".format(name)
        elif not folder or not os.path.isdir(folder):
            problem = u"That folder does not exist."
        elif not template or not os.path.isfile(template):
            problem = u"Point at a family template (.rft) that exists."
        lbl_msg.Text = problem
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
        state['result'] = ((txt_name.Text or u'').strip(),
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
    txt_name.Focus()
    txt_name.SelectAll()
    win.ShowDialog()
    return state['result']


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


def _replace(family, instances, source_box, new_family, delete_source):
    """Place the loadable family where each in-place instance was."""
    counts = {'placed': 0, 'failed': 0, 'deleted': 0, 'family_purged': 0}
    warn = []

    symbol_ids = list(new_family.GetFamilySymbolIds())
    if not symbol_ids:
        raise Exception(u"The loaded family came in without a single type.")
    symbol = doc.GetElement(symbol_ids[0])

    targets = []
    for fi in instances:
        bbox = _box(fi)
        if bbox is None:
            counts['failed'] += 1
            warn.append(u"Element {} has no bounding box - not replaced."
                        .format(_eid(fi.Id)))
            continue
        targets.append((fi, _ref_point(bbox), _same_extents(bbox, source_box)))

    t = DB.Transaction(doc, "Replace in-place with loadable family")
    t.Start()
    try:
        if not symbol.IsActive:
            symbol.Activate()
            doc.Regenerate()

        placed_ok = []
        for fi, point, same in targets:
            try:
                doc.Create.NewFamilyInstance(
                    point, symbol, DB.Structure.StructuralType.NonStructural)
                counts['placed'] += 1
                placed_ok.append(fi)
                if not same:
                    warn.append(u"Element {} had a different bounding box - it "
                                u"was probably rotated or mirrored, so check "
                                u"its orientation.".format(_eid(fi.Id)))
            except Exception as err:
                counts['failed'] += 1
                warn.append(u"Element {} could not be replaced: {}"
                            .format(_eid(fi.Id), err))

        if delete_source:
            for fi in placed_ok:
                try:
                    doc.Delete(fi.Id)
                    counts['deleted'] += 1
                except Exception:
                    warn.append(u"Element {} could not be deleted - the new "
                                u"instance is sitting on top of it."
                                .format(_eid(fi.Id)))
            if counts['deleted'] == len(instances):
                try:
                    doc.Delete(family.Id)
                    counts['family_purged'] = 1
                except Exception:
                    warn.append(u"The in-place family definition is still in "
                                u"the model - purge it by hand.")
        t.Commit()
    except Exception:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        raise

    return counts, warn


# -- Run ---------------------------------------------------------------------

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


        class _Choice(object):
            """One in-place family, for the fallback picker."""

            def __init__(self, fam, insts):
                self.family = fam
                self.instances = insts
                try:
                    cat = fam.FamilyCategory.Name
                except Exception:
                    cat = u'No category'
                self.label = u"{}   -   {}   ({} instance(s))".format(
                    _name(fam), cat, len(insts))


        source = _selected_in_place()
        if source is None:
            catalogue = _all_in_place()
            if not catalogue:
                ui.alert(u"There is no Model In-Place family in this model.",
                         title=TOOL, context=doc.Title)
                script.exit()

            choices = [_Choice(f, i) for f, i in catalogue.values()]
            choices.sort(key=lambda c: c.label.lower())
            picked = ui.pick_list(choices, title=TOOL,
                                  subtitle=u"Nothing was selected - pick the in-place "
                                           u"family to convert",
                                  button_name=u"Continue", multiselect=False,
                                  name_fn=lambda c: c.label, context=doc.Title)
            if picked is None:
                script.exit()
            source = picked.instances[0]

        family = source.Symbol.Family
        instances = _all_in_place().get(_eid(family.Id), (family, [source]))[1]

        source_box = _box(source)
        if source_box is None:
            ui.alert(u"The selected element has no bounding box, so there is no "
                     u"reliable origin to build the family around.",
                     title=TOOL, context=doc.Title)
            script.exit()

        solids, meshes = _collect_solids(source)
        if not solids:
            message = (u"No solid geometry came back from '{}'. An in-place family "
                       u"made only of lines, symbolic geometry or meshes cannot be "
                       u"rebuilt as a loadable family.".format(_name(family)))
            if meshes:
                message += (u"\n\n{} mesh-only piece(s) were found - meshes have no "
                            u"free-form equivalent in the API.".format(meshes))
            ui.alert(message, title=TOOL, width=520, context=doc.Title)
            script.exit()

        answer = _ask(family, instances, len(solids), meshes)
        if not answer:
            script.exit()

        new_name, folder, template, keep_category, delete_source = answer
        rfa_path = os.path.join(folder, new_name + u'.rfa')
        origin = _ref_point(source_box)
        try:
            source_category = family.FamilyCategory
        except Exception:
            source_category = None

        try:
            made, failed, notes = _build_family(solids, origin, template, rfa_path,
                                                source_category, keep_category)
        except Exception:
            run.error()
            ui.show_report(traceback.format_exc(), title=TOOL,
                           subtitle=u"Nothing was changed - the family was never built",
                           summary=u"Failed", context=doc.Title)
            script.exit()

        # One undo step for the whole conversion: the load and the swap are
        # two transactions inside this group.
        group = DB.TransactionGroup(doc, "In-Place to Loadable")
        group.Start()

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
            run.error()
            ui.alert(u"The family was written to\n{}\n\nbut Revit did not load it back "
                     u"into the model. Load it by hand and place it yourself."
                     .format(rfa_path), title=TOOL, width=520, context=doc.Title)
            script.exit()

        try:
            counts, warnings = _replace(family, instances, source_box, new_family,
                                        delete_source)
            group.Assimilate()
        except Exception:
            # The family stays loaded, as the report says; only the swap
            # rolled back.
            group.Assimilate()
            run.error()
            ui.show_report(traceback.format_exc(), title=TOOL,
                           subtitle=u"The .rfa was saved and loaded, but the swap "
                                    u"rolled back",
                           summary=u"Failed", context=doc.Title)
            script.exit()

        lines = [
            u"IN-PLACE   {}".format(_name(family)),
            u"LOADABLE   {}".format(new_name),
            u"SAVED TO   {}".format(rfa_path),
            u"",
            u"GEOMETRY",
            u"  solids rebuilt as free-form         {}".format(made),
            u"  solids left out                     {}".format(failed),
            u"  mesh-only pieces skipped            {}".format(meshes),
            u"",
            u"INSTANCES",
            u"  new family placed                   {}".format(counts['placed']),
            u"  could not be replaced               {}".format(counts['failed']),
            u"  in-place elements deleted           {}".format(counts['deleted']),
            u"  in-place family purged              {}".format(
                u"yes" if counts['family_purged'] else u"no"),
            u"",
            u"NOT CARRIED OVER",
            u"  Parameters, dimensions, per-face materials, voids that were cutting",
            u"  other elements, and any host relationship. The new family is solid",
            u"  geometry only - the API cannot open an in-place family to get more.",
        ]
        if notes:
            lines.append(u"")
            lines.append(u"NOTES ({})".format(len(notes)))
            for n in notes:
                lines.append(u"  - " + n)
        if warnings:
            lines.append(u"")
            lines.append(u"WARNINGS ({})".format(len(warnings)))
            for w in warnings:
                lines.append(u"  - " + w)
        lines.append(u"")
        lines.append(u"The model was modified but NOT saved.")

        summary = u"{} placed   |   {} solid(s)   |   {} warning(s)".format(
            counts['placed'], made, len(warnings) + len(notes))

        ui.show_report(u"\n".join(lines), title=TOOL,
                       subtitle=u"Done - review before saving",
                       summary=summary, width=700, context=doc.Title)
    except Exception:
        run.error()
        traceback.print_exc()

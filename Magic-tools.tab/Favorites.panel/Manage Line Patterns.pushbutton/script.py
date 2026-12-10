# -*- coding: utf-8 -*-
__title__ = "Manage Line\nPatterns"
__doc__ = "Lists every Line Pattern with where it is used (object styles, view and template overrides, filters, system types), deletes the ones nothing uses, flags patterns with identical dashes, and merges the ones you pick into the pattern you keep."
__author__ = 'slantis'

# Required for modeless windows. Without it pyRevit tears the engine down as soon
# as the script returns (which happens immediately, since Show() does not block)
# and its cleanup deletes every global, so the window's event handlers end up
# referencing names that no longer exist and silently do nothing.
__persistentengine__ = True

import traceback

# The WPF assemblies have to be referenced before System.Windows.* can be
# imported. slantisui does it too, but only once its own import runs, which is
# after these lines.
import clr
clr.AddReference('PresentationFramework')
clr.AddReference('PresentationCore')
clr.AddReference('WindowsBase')

import System
import System.Windows
import System.Windows.Controls as Controls
import System.Windows.Media as Media
import System.Windows.Shapes as Shapes

from Autodesk.Revit import UI

from pyrevit import revit, DB, script
from collections import defaultdict
from fractions import Fraction

from slantisui import ui
import groupreport
import usage

with usage.tool_run(__file__) as run:

    def _make_eid(val):
        # ElementId(int) compat Revit 2022-2026: 2026 dropped the Int32 ctor and a
        # bare Python int is ambiguous (BuiltInParameter/BuiltInCategory/Int64)
        from System import Int64, Int32
        try:
            return DB.ElementId(Int64(val))
        except Exception:
            return DB.ElementId(Int32(val))


    doc    = revit.doc
    uidoc  = revit.uidoc

    TITLE = u"Manage Line Patterns"

    BRUSH = Media.BrushConverter()

    def brush(hex_str):
        return BRUSH.ConvertFrom(hex_str)


    def no_focus_box(sender, args):
        """Loaded handler of an Expander: no dotted focus box around its header.
        The box is drawn by the toggle inside its template (HeaderSite), which the
        lib's styles do not reach."""
        sender.FocusVisualStyle = None
        toggle = sender.Template.FindName("HeaderSite", sender) if sender.Template else None
        if toggle is not None:
            toggle.FocusVisualStyle = None

    USE_ROW_CAP = 60            # "where it is used" rows rendered per pattern

    PREVIEW_H      = 34         # canvas height: the line on top, its segments below
    PREVIEW_LINE_Y = 9.0        # y-centre of the drawn line
    PREVIEW_TEXT_Y = 17.0       # y-top of the segment text
    PREVIEW_MARGIN = 4.0

    # --------------------------------------------------
    # Version-safe ElementId integer
    # Revit 2026 removed ElementId.IntegerValue in favour of .Value
    #
    # Picked once, not tried per call: the usage scan reads views x categories ids,
    # and on 2022/2023 a raised AttributeError on every one of them is what would
    # make the scan slow.
    # --------------------------------------------------
    if hasattr(DB.ElementId, 'Value'):
        def eid_int(element_id):
            return element_id.Value
    else:
        def eid_int(element_id):
            return element_id.IntegerValue

    # Solid is not a LinePatternElement: Revit reports it as the built-in id below
    # (or as InvalidElementId on an object style). It is offered as a merge target,
    # never listed as something to purge or merge away.
    SOLID_INT = -3000010

    def solid_pattern_id():
        try:
            return DB.LinePatternElement.GetSolidPatternId()
        except AttributeError:
            return _make_eid(SOLID_INT)

    # --------------------------------------------------
    # Pattern data
    # --------------------------------------------------
    def ft_to_str(value_ft):
        """A length in feet as a compact inch string like '3 1/2"', down to 1/256"."""
        if value_ft <= 0.0:
            return u'0"'
        two56ths = int(round(value_ft * 12.0 * 256.0))
        if two56ths == 0:
            return u'0"'
        f     = Fraction(two56ths, 256)
        whole = f.numerator // f.denominator
        rem   = f - whole
        if rem == 0:
            return u'{}"'.format(whole)
        if whole == 0:
            return u'{}/{}"'.format(rem.numerator, rem.denominator)
        return u'{} {}/{}"'.format(whole, rem.numerator, rem.denominator)


    def read_segments(lp):
        """[(type, length_ft)] with type 'Dash' | 'Dot' | 'Space'. Read once per
        scan: the preview redraws on every filter keystroke."""
        segs = []
        if lp is None:
            return segs
        try:
            for seg in lp.GetLinePattern().GetSegments():
                try:
                    segs.append((seg.Type.ToString(), float(seg.Length)))
                except:
                    pass
        except:
            pass
        return segs


    def describe_segments(segs):
        if not segs:
            return u"Solid"
        parts = []
        for seg_type, length in segs:
            if seg_type == 'Dot':
                parts.append(u"Dot")
            else:
                parts.append(u"{} {}".format(seg_type, ft_to_str(length)))
        return u"  ".join(parts)


    class PatternInfo(object):
        """Everything the UI needs about one line pattern."""
        def __init__(self, lp):
            self.lp       = lp
            if lp is None:
                self.id_int = SOLID_INT
                self.name   = u"Solid"
            else:
                self.id_int = eid_int(lp.Id)
                self.name   = lp.Name
            self.builtin   = self.id_int < 0
            self.segs      = read_segments(lp)
            self.desc      = describe_segments(self.segs)
            # Duplicates compare at the precision the description shows (1/256"),
            # so two rows that read the same are the ones flagged.
            self.signature = tuple((t, int(round(l * 12.0 * 256.0))) for t, l in self.segs)
            self.total_ft  = sum(max(l, 0.0) for t, l in self.segs)
            self.dup_count = 0
            self.uses      = []    # (kind, label, ref), see scan_usage

        def count(self, *kinds):
            return len([u for u in self.uses if u[0] in kinds])

        @property
        def total(self):
            return len(self.uses)

        def usage_text(self):
            if not self.uses:
                return u"unused"
            parts = []
            n = self.count('style')
            if n:
                parts.append(u"{} object style(s)".format(n))
            n = self.count('view', 'filter')
            if n:
                parts.append(u"{} view/template override(s)".format(n))
            n = self.count('type')
            if n:
                parts.append(u"{} type parameter(s)".format(n))
            return u"   |   ".join(parts)


    SOLID = PatternInfo(None)


    def collect_patterns():
        found = [PatternInfo(lp) for lp in
                 DB.FilteredElementCollector(doc).OfClass(DB.LinePatternElement)]
        found.sort(key=lambda p: p.name.lower())
        return found


    def _all_categories():
        """Every category and subcategory, keyed by id, with the V/G tab it lives
        on. Line styles are the subcategories of Lines, so they come along with the
        rest. A subcategory sits on its parent's tab."""
        cats = {}
        for cat in doc.Settings.Categories:
            group = _vg_group(cat)
            cats[eid_int(cat.Id)] = (cat, group)
            try:
                for sub in cat.SubCategories:
                    cats[eid_int(sub.Id)] = (sub, group)
            except:
                pass
        return cats


    CAD_EXTENSIONS = ('.dwg', '.dxf', '.dgn', '.sat', '.skp', '.3dm')

    def _vg_group(cat):
        """The V/G tab of a top-level category, or None when it is not known (a
        category on an unknown tab is always read, never assumed template-owned)."""
        try:
            if cat.Name.lower().endswith(CAD_EXTENSIONS):
                return 'import'
            ctype = cat.CategoryType
            if ctype == DB.CategoryType.Model:
                return 'model'
            if ctype == DB.CategoryType.Annotation:
                return 'annotation'
            if ctype == DB.CategoryType.AnalyticalModel:
                return 'analytical'
        except:
            pass
        return None


    def _cat_label(cat):
        try:
            parent = cat.Parent
        except:
            parent = None
        if parent is not None:
            return u"{} > {}".format(parent.Name, cat.Name)
        return cat.Name


    def _vg_tab_params():
        """{V/G tab: the template parameter that controls it}. A tab whose
        parameter this Revit does not have is left out, so it is never locked."""
        tabs = {}
        for tab, name in (('model',      'VIS_GRAPHICS_MODEL'),
                          ('annotation', 'VIS_GRAPHICS_ANNOTATION'),
                          ('analytical', 'VIS_GRAPHICS_ANALYTICAL_MODEL'),
                          ('import',     'VIS_GRAPHICS_IMPORT'),
                          ('filters',    'VIS_GRAPHICS_FILTERS')):
            bip = getattr(DB.BuiltInParameter, name, None)
            if bip is not None:
                tabs[tab] = int(bip)
        return tabs

    VG_TAB_PARAMS = _vg_tab_params()


    def _locked_tabs(view, cache):
        """The V/G tabs the view's template controls. The view keeps stale
        overrides of its own on those tabs that Revit ignores and refuses to set,
        so reading them would pin a pattern as used by something nobody can fix.
        Decided per tab: a template may control Model and leave Annotation free.
        The template itself is scanned as a view of its own."""
        if view.IsTemplate:
            return frozenset()
        tid = view.ViewTemplateId
        if tid is None or tid == DB.ElementId.InvalidElementId:
            return frozenset()
        key = eid_int(tid)
        if key not in cache:
            locked = frozenset()
            tpl    = doc.GetElement(tid)
            if tpl is not None:
                try:
                    free = set(eid_int(i) for i in tpl.GetNonControlledTemplateParameterIds())
                    locked = frozenset(tab for tab, pid in VG_TAB_PARAMS.items()
                                       if pid not in free)
                except:
                    locked = frozenset()
            cache[key] = locked
        return cache[key]


    def scan_usage(pattern_list):
        """Find every place a pattern is referenced, as (kind, label, ref):

          'style'  (cat_id, GraphicsStyleType)         object styles and line styles
          'view'   (view_id, cat_id, 'proj' | 'cut')   V/G category override
          'filter' (view_id, filter_id, 'proj' | 'cut') V/G filter override
          'type'   (type_id, param_id)                 grid, level and other system types

        Deleting a pattern something still references does not fail: Revit quietly
        turns those references Solid. So this has to see everything the API shows,
        not just line styles."""
        by_id = {}
        for p in pattern_list:
            p.uses = []
            by_id[p.id_int] = p

        cats = _all_categories()

        # Object styles: projection and cut, every category and subcategory
        for cid, (cat, tab) in cats.items():
            for gst, which in ((DB.GraphicsStyleType.Projection, u"projection"),
                               (DB.GraphicsStyleType.Cut,        u"cut")):
                try:
                    info = by_id.get(eid_int(cat.GetLinePatternId(gst)))
                except:
                    continue
                if info is not None:
                    info.uses.append(('style',
                                      u"Object style: {} ({})".format(_cat_label(cat), which),
                                      (cid, gst)))

        # Views and templates: category and filter overrides
        tpl_cache = {}
        all_tabs  = frozenset(VG_TAB_PARAMS.keys())
        for view in DB.FilteredElementCollector(doc).OfClass(DB.View):
            try:
                if not view.AreGraphicsOverridesAllowed():
                    continue
                locked = _locked_tabs(view, tpl_cache)
            except:
                continue
            if all_tabs and locked >= all_tabs:
                continue
            vid    = eid_int(view.Id)
            vlabel = u"{} '{}'".format(u"Template" if view.IsTemplate else u"View", view.Name)

            for cid, (cat, tab) in cats.items():
                if tab in locked:
                    continue
                try:
                    ogs = view.GetCategoryOverrides(cat.Id)
                    proj = eid_int(ogs.ProjectionLinePatternId)
                    cut  = eid_int(ogs.CutLinePatternId)
                except:
                    continue
                for pid, which in ((proj, 'proj'), (cut, 'cut')):
                    info = by_id.get(pid)
                    if info is not None:
                        info.uses.append(('view', u"{}: {} ({})".format(
                            vlabel, _cat_label(cat),
                            u"projection" if which == 'proj' else u"cut"),
                            (vid, cid, which)))

            filter_ids = []
            if 'filters' not in locked:
                try:
                    filter_ids = list(view.GetFilters())
                except:
                    filter_ids = []
            for fid in filter_ids:
                try:
                    ogs  = view.GetFilterOverrides(fid)
                    proj = eid_int(ogs.ProjectionLinePatternId)
                    cut  = eid_int(ogs.CutLinePatternId)
                except:
                    continue
                # The name is only the label: failing to read it must not drop
                # the use, or the pattern would read as unused and get deleted.
                try:
                    fname = doc.GetElement(fid).Name
                except:
                    fname = str(eid_int(fid))
                for pid, which in ((proj, 'proj'), (cut, 'cut')):
                    info = by_id.get(pid)
                    if info is not None:
                        info.uses.append(('filter', u"{}: filter {} ({})".format(
                            vlabel, fname,
                            u"projection" if which == 'proj' else u"cut"),
                            (vid, eid_int(fid), which)))

        # System types: grid segments, level lines and any other type parameter
        # that points at a pattern. Loadable family types are skipped: their
        # parameters are the family's own and none of them is a line pattern.
        for el_type in DB.FilteredElementCollector(doc).WhereElementIsElementType():
            if isinstance(el_type, DB.FamilySymbol):
                continue
            try:
                params = list(el_type.Parameters)
            except:
                continue
            for prm in params:
                try:
                    if prm.StorageType != DB.StorageType.ElementId:
                        continue
                    info = by_id.get(eid_int(prm.AsElementId()))
                except:
                    continue
                if info is None:
                    continue
                try:
                    cat   = el_type.Category
                    label = u"Type: {}{} ({})".format(
                        (cat.Name + u" : ") if cat is not None else u"",
                        revit.query.get_name(el_type), prm.Definition.Name)
                except:
                    label = u"Type id {}".format(eid_int(el_type.Id))
                info.uses.append(('type', label,
                                  (eid_int(el_type.Id), eid_int(prm.Id))))
        return by_id


    def mark_duplicates(pattern_list):
        sig_map = defaultdict(list)
        for p in pattern_list:
            sig_map[p.signature].append(p)
        for sig, group in sig_map.items():
            for p in group:
                p.dup_count = len(group) - 1


    def full_scan():
        global patterns, patterns_by_id
        patterns       = collect_patterns()
        patterns_by_id = scan_usage(patterns)
        mark_duplicates(patterns)


    if doc is None or doc.IsFamilyDocument:
        ui.alert(u"Open a project to manage its Line Patterns. In a family, use "
                 u"Manage > Additional Settings > Line Patterns.", title=TITLE)
        script.exit()

    patterns       = []
    patterns_by_id = {}
    full_scan()
    if not patterns:
        ui.alert(u"This project has no Line Patterns besides Solid.", title=TITLE)
        script.exit()

    # --------------------------------------------------
    # Pattern preview
    #
    # Drawn in the theme's text colour, not the pattern's: a line pattern has no
    # colour of its own. Every row of a list shares one px/ft scale so the dashes
    # compare at a glance.
    # --------------------------------------------------
    def shared_scale(pattern_list, width):
        drawable = width - 2.0 * PREVIEW_MARGIN
        longest  = max([p.total_ft for p in pattern_list] or [0.0])
        if longest > 0.0:
            return max(drawable / longest, 200.0)
        return 200.0


    def make_preview(info, width, scale, faded=False):
        canvas = Controls.Canvas()
        canvas.Width               = width
        canvas.Height              = PREVIEW_H
        canvas.ClipToBounds        = True
        canvas.Margin              = System.Windows.Thickness(0, 3, 0, 2)
        canvas.HorizontalAlignment = System.Windows.HorizontalAlignment.Left

        stroke = brush(ui.TEXT)
        cy     = PREVIEW_LINE_Y
        max_x  = width - PREVIEW_MARGIN

        def dash(x1, x2):
            ln = Shapes.Line()
            ln.X1, ln.Y1, ln.X2, ln.Y2 = x1, cy, x2, cy
            ln.Stroke          = stroke
            ln.StrokeThickness = 1.6
            canvas.Children.Add(ln)

        if not info.segs:
            dash(PREVIEW_MARGIN, max_x)
        else:
            x, i = PREVIEW_MARGIN, 0
            for _ in range(800):            # safety cap
                if x >= max_x:
                    break
                seg_type, length = info.segs[i % len(info.segs)]
                i += 1
                seg_px = length * scale
                if seg_type == 'Dash':
                    seg_px = max(seg_px, 2.0)
                    dash(x, min(x + seg_px, max_x))
                elif seg_type == 'Dot':
                    dot = Shapes.Ellipse()
                    dot.Width = dot.Height = 3.6
                    dot.Fill  = stroke
                    Controls.Canvas.SetLeft(dot, x - 1.8)
                    Controls.Canvas.SetTop(dot, cy - 1.8)
                    canvas.Children.Add(dot)
                    seg_px = max(seg_px, 4.0)
                x += seg_px

        tb = Controls.TextBlock()
        tb.Text         = info.desc
        tb.FontSize     = 9.5
        tb.Foreground   = brush(ui.TEXT_DIM)
        tb.Width        = width - 2.0 * PREVIEW_MARGIN
        tb.TextTrimming = System.Windows.TextTrimming.CharacterEllipsis
        tb.ToolTip      = info.desc
        Controls.Canvas.SetLeft(tb, PREVIEW_MARGIN)
        Controls.Canvas.SetTop(tb, PREVIEW_TEXT_Y)
        canvas.Children.Add(tb)

        if faded:
            canvas.Opacity = 0.35
        return canvas

    # --------------------------------------------------
    # External event plumbing
    #
    # The window is modeless so Revit stays usable while it is open. That means
    # button handlers run OUTSIDE a valid Revit API context, where transactions are
    # illegal and a FilteredElementCollector hands back cached results. Everything
    # that touches Revit is therefore queued here and executed by Revit through an
    # ExternalEvent, which does run in a valid context.
    # --------------------------------------------------
    def _set_use(use, target_id):
        """Point one reference at target_id. Raises when Revit refuses."""
        kind, label, ref = use
        if kind == 'style':
            cat = DB.Category.GetCategory(doc, _make_eid(ref[0]))
            if cat is None:
                raise Exception(u"the category is gone")
            cat.SetLinePatternId(target_id, ref[1])
        elif kind in ('view', 'filter'):
            view = doc.GetElement(_make_eid(ref[0]))
            if view is None:
                raise Exception(u"the view is gone")
            oid  = _make_eid(ref[1])
            if kind == 'view':
                ogs = view.GetCategoryOverrides(oid)
            else:
                ogs = view.GetFilterOverrides(oid)
            if ref[2] == 'cut':
                ogs.SetCutLinePatternId(target_id)
            else:
                ogs.SetProjectionLinePatternId(target_id)
            if kind == 'view':
                view.SetCategoryOverrides(oid, ogs)
            else:
                view.SetFilterOverrides(oid, ogs)
        elif kind == 'type':
            el_type = doc.GetElement(_make_eid(ref[0]))
            if el_type is None:
                raise Exception(u"the type is gone")
            for prm in el_type.Parameters:
                if eid_int(prm.Id) == ref[1]:
                    if prm.IsReadOnly:
                        raise Exception(u"the parameter is read-only")
                    if not prm.Set(target_id):
                        raise Exception(u"Revit did not accept the value")
                    return
            raise Exception(u"the parameter is gone")


    class RevitActionHandler(UI.IExternalEventHandler):
        def __init__(self):
            self.action     = None    # 'apply' | 'purge' | 'rescan'
            self.payload    = None
            self.controller = None

        def GetName(self):
            return "Magic Tools - Manage Line Patterns"

        def Execute(self, app):
            try:
                if self.action == 'apply':
                    self._apply(self.payload)
                elif self.action == 'purge':
                    self._purge(self.payload)
                elif self.action == 'rescan':
                    self._rescan()
            except Exception:
                ui.alert(u"Something went wrong:\n\n{}".format(traceback.format_exc()),
                         title=TITLE)
            finally:
                self.action  = None
                self.payload = None

        def _rescan(self):
            full_scan()
            if self.controller is not None:
                self.controller.after_rescan()

        def _purge(self, pattern_ids):
            """Delete the given patterns, but only the ones still unused right now.

            The window is modeless, so an override may have been set since the scan
            the user looked at. Rescan here, where the collector is reliable, and
            judge each pattern on fresh usage: doc.Delete() on a pattern that
            something still uses does not refuse, it silently turns it Solid.
            """
            full_scan()

            # The window is modeless: a mapping made between the confirm and now
            # still has to be respected, so read them again here.
            spoken_for = set()
            if self.controller is not None:
                for src_id, tgt in self.controller.mappings.items():
                    spoken_for.add(src_id)
                    spoken_for.add(tgt.id_int)

            deleted  = []
            now_used = []
            failed   = []

            t = DB.Transaction(doc, "Delete Unused Line Patterns")
            t.Start()
            try:
                for pid in pattern_ids:
                    info = patterns_by_id.get(pid)
                    if info is None or info.builtin or pid in spoken_for:
                        continue
                    if info.total > 0:
                        now_used.append(info.name)
                        continue
                    try:
                        doc.Delete(info.lp.Id)
                        deleted.append(info.name)
                    except Exception as ex:
                        failed.append((info.name, str(ex)))
                status = t.Commit()
            except Exception:
                t.RollBack()
                ui.alert(u"Delete rolled back:\n\n{}".format(traceback.format_exc()),
                         title=TITLE)
                deleted, status = [], None

            if status != DB.TransactionStatus.Committed and deleted:
                failed  = [(n, u"Revit did not commit the delete") for n in deleted] + failed
                deleted = []

            full_scan()

            if self.controller is not None:
                self.controller.after_purge(deleted, now_used, failed)

        def _apply(self, mappings):
            """Repoint every reference of each source at its target, then delete
            the source. A source with any reference Revit refused to repoint is
            kept: deleting it would turn that reference Solid instead of target."""
            full_scan()

            remapped = 0
            deleted  = []
            kept     = []    # (source name, target name, [(label, error)])
            failed   = []
            gone     = []    # sources deleted in Revit while the window was open

            t = DB.Transaction(doc, "Merge Line Patterns")
            t.Start()
            try:
                for src_id, old_target in mappings.items():
                    src = patterns_by_id.get(src_id)
                    if src is None:
                        gone.append(src_id)
                        continue
                    # The mapping holds the target from an older scan: resolve it
                    # again, it may have been deleted while the window was open.
                    if old_target.id_int == SOLID_INT:
                        target = SOLID
                        target_id = solid_pattern_id()
                    else:
                        target = patterns_by_id.get(old_target.id_int)
                        if target is None:
                            kept.append((src.name, old_target.name,
                                         [(u"the target pattern", u"it no longer exists")]))
                            continue
                        target_id = target.lp.Id
                    refused = []
                    for use in src.uses:
                        try:
                            _set_use(use, target_id)
                            remapped += 1
                        except Exception as ex:
                            refused.append((use[1], str(ex)))
                    if refused:
                        kept.append((src.name, target.name, refused))
                        continue
                    try:
                        doc.Delete(src.lp.Id)
                        deleted.append(src.name)
                    except Exception as ex:
                        failed.append((src.name, str(ex)))
                status = t.Commit()
            except Exception:
                t.RollBack()
                ui.alert(u"Merge rolled back:\n\n{}".format(traceback.format_exc()),
                         title=TITLE)
                return

            if status != DB.TransactionStatus.Committed:
                ui.alert(u"Revit did not commit the merge, so nothing changed. Your "
                         u"mappings are still pending.", title=TITLE)
                self._rescan()
                return

            details = report(kept, failed)

            summary = u"{} reference(s) remapped\n{} pattern(s) deleted".format(
                remapped, len(deleted))
            if gone:
                summary += u"\n{} pattern(s) skipped (deleted while the window was open)".format(len(gone))
            if kept:
                summary += u"\n{} pattern(s) kept (a reference could not be remapped)".format(len(kept))
            if failed:
                summary += u"\n{} pattern(s) failed to delete".format(len(failed))

            # Still inside the external event, so the collector is reliable here:
            # refresh now instead of leaving stale usage on screen.
            full_scan()

            if self.controller is not None:
                self.controller.after_apply(summary, details)


    handler        = RevitActionHandler()
    external_event = UI.ExternalEvent.Create(handler)


    def queue(action, payload):
        if handler.action is not None:
            ui.alert(u"Revit is still busy with the previous action. Try again in a moment.",
                     title=TITLE)
            return
        handler.action  = action
        handler.payload = payload
        external_event.Raise()

    # --------------------------------------------------
    # Report
    #
    # Plain text for the /slantis report dialog, not the pyRevit output window.
    # --------------------------------------------------
    def report(kept, failed):
        """Lines that need the user's attention, empty when the run was clean."""
        lines = []
        for src_name, tgt_name, refused in sorted(kept, key=lambda k: k[0].lower()):
            lines.append(u"\"{}\" was kept: {} reference(s) could not be changed to \"{}\":".format(
                src_name, len(refused), tgt_name))
            for label, err in refused:
                lines.append(u"    - {}: {}".format(label, err))
            lines.append(u"")
        if kept:
            # Deleting the pattern would turn those references Solid, not the target.
            lines.append(u"Everything else using these patterns now uses the target. They were")
            lines.append(u"not deleted because Revit would turn the references above Solid.")
            lines.append(u"Fix them by hand, then Rescan model and merge again.")
            lines.append(u"")
        return lines + groupreport.failed_lines(failed, u"pattern(s)")

    # --------------------------------------------------
    # BODY / FOOTER XAML
    #
    # Standard controls carry no styles: TextBox and CheckBox inherit from the lib
    # by TargetType. ListBoxItem is bespoke on purpose, because the lib does not
    # style ListBox at all and these rows paint their own state.
    #
    # No colour is written literally here. Markers are substituted from the lib's
    # tokens below, so a change to ACCENT retones this tool too.
    # --------------------------------------------------
    BODY = u'''
  <Grid>
    <Grid.Resources>
      <Style TargetType="ListBoxItem">
        <Setter Property="HorizontalContentAlignment" Value="Stretch"/>
        <Setter Property="Padding" Value="0"/>
        <Setter Property="FocusVisualStyle" Value="{x:Null}"/>
        <Setter Property="Template">
          <Setter.Value>
            <ControlTemplate TargetType="ListBoxItem">
              <Border Background="{TemplateBinding Background}"
                      BorderBrush="__ROW_DIV__" BorderThickness="0,0,0,1"
                      Padding="{TemplateBinding Padding}">
                <ContentPresenter/>
              </Border>
            </ControlTemplate>
          </Setter.Value>
        </Setter>
      </Style>
    </Grid.Resources>

    <Grid.RowDefinitions>
      <RowDefinition Height="Auto"/>
      <RowDefinition Height="*"/>
    </Grid.RowDefinitions>

    <TextBlock Grid.Row="0" Margin="0,0,0,12" FontSize="12" TextWrapping="Wrap"
               Foreground="__TEXT_DIM__"
               Text="Purge: tick Unused only, check the patterns to remove and press Delete unused.   Merge: check the patterns you want to get rid of, pick the pattern to keep in the middle column and press Map patterns. Repeat as needed, then Apply all. Revit stays usable while this window is open."/>

    <Grid Grid.Row="1">
      <Grid.ColumnDefinitions>
        <ColumnDefinition Width="*"/>
        <ColumnDefinition Width="340"/>
        <ColumnDefinition Width="260"/>
      </Grid.ColumnDefinitions>

      <Grid Grid.Column="0" Margin="0,0,14,0">
        <Grid.RowDefinitions>
          <RowDefinition Height="Auto"/>
          <RowDefinition Height="Auto"/>
          <RowDefinition Height="*"/>
          <RowDefinition Height="Auto"/>
        </Grid.RowDefinitions>
        <Grid Grid.Row="0">
          <TextBlock Text="ALL LINE PATTERNS" Style="{StaticResource SectionHead}"/>
          <TextBlock x:Name="tb_src_count" HorizontalAlignment="Right"
                     Style="{StaticResource SectionHead}"/>
        </Grid>
        <Grid Grid.Row="1" Margin="0,0,0,8">
          <Grid.ColumnDefinitions>
            <ColumnDefinition Width="*"/>
            <ColumnDefinition Width="Auto"/>
            <ColumnDefinition Width="Auto"/>
          </Grid.ColumnDefinitions>
          <TextBox x:Name="tb_search_src" Grid.Column="0" Height="34"
                   ToolTip="Type to filter by name (IMPORT- finds the ones CAD imports left behind)"/>
          <CheckBox x:Name="cb_dupes_only" Grid.Column="1" Margin="12,0,0,0"
                    VerticalAlignment="Center" Content="Duplicates only"
                    ToolTip="Show only the patterns whose dashes, dots and spaces match another one"/>
          <CheckBox x:Name="cb_unused_only" Grid.Column="2" Margin="12,0,0,0"
                    VerticalAlignment="Center" Content="Unused only"
                    ToolTip="Show only the patterns no object style, view, template, filter or type uses"/>
        </Grid>
        <Border Grid.Row="2" CornerRadius="8" Background="__WIN_BG__"
                BorderBrush="__CARD_BD__" BorderThickness="1" ClipToBounds="True">
          <ListBox x:Name="lb_source" SelectionMode="Single"
                   Background="Transparent" BorderThickness="0"
                   ScrollViewer.HorizontalScrollBarVisibility="Disabled"
                   ScrollViewer.CanContentScroll="False"/>
        </Border>
        <StackPanel Grid.Row="3" Orientation="Horizontal" Margin="0,8,0,0">
          <Button x:Name="btn_check_all" Content="Check all shown"
                  Style="{StaticResource BtnGhost}" Margin="0,0,8,0"/>
          <Button x:Name="btn_check_none" Content="Uncheck all"
                  Style="{StaticResource BtnGhost}" Margin="0,0,8,0"/>
          <Button x:Name="btn_purge" Content="Delete unused"
                  Style="{StaticResource BtnGhost}" Margin="0,0,8,0"
                  ToolTip="Delete the checked patterns that nothing uses. Patterns in use are left alone."/>
          <Button x:Name="btn_rescan" Content="Rescan model"
                  Style="{StaticResource BtnGhost}"/>
        </StackPanel>
      </Grid>

      <Grid Grid.Column="1" Margin="0,0,14,0">
        <Grid.RowDefinitions>
          <RowDefinition Height="Auto"/>
          <RowDefinition Height="Auto"/>
          <RowDefinition Height="*"/>
          <RowDefinition Height="Auto"/>
        </Grid.RowDefinitions>
        <TextBlock Grid.Row="0" Text="PATTERN TO KEEP (TARGET)" Style="{StaticResource SectionHead}"/>
        <TextBox x:Name="tb_search_tgt" Grid.Row="1" Height="34" Margin="0,0,0,8"
                 ToolTip="Type to filter by name"/>
        <Border Grid.Row="2" CornerRadius="8" Background="__WIN_BG__"
                BorderBrush="__CARD_BD__" BorderThickness="1" ClipToBounds="True">
          <ListBox x:Name="lb_target" SelectionMode="Single"
                   Background="Transparent" BorderThickness="0"
                   ScrollViewer.HorizontalScrollBarVisibility="Disabled"
                   ScrollViewer.CanContentScroll="False"/>
        </Border>
        <StackPanel Grid.Row="3" Margin="0,10,0,0">
          <Button x:Name="btn_map" Content="Map patterns"
                  Style="{StaticResource BtnPrimary}"/>
          <StackPanel Orientation="Horizontal" Margin="0,8,0,0">
            <Button x:Name="btn_unmap" Content="Unmap checked"
                    Style="{StaticResource BtnGhost}" Margin="0,0,8,0"/>
            <Button x:Name="btn_clear" Content="Clear all mappings"
                    Style="{StaticResource BtnGhost}"/>
          </StackPanel>
        </StackPanel>
      </Grid>

      <Grid Grid.Column="2">
        <Grid.RowDefinitions>
          <RowDefinition Height="Auto"/>
          <RowDefinition Height="*"/>
        </Grid.RowDefinitions>
        <TextBlock x:Name="tb_pending_hdr" Grid.Row="0" Text="PENDING MAPPINGS"
                   Style="{StaticResource SectionHead}"/>
        <Border Grid.Row="1" CornerRadius="8" Background="__WIN_BG__"
                BorderBrush="__CARD_BD__" BorderThickness="1" ClipToBounds="True">
          <ListBox x:Name="lb_pending" SelectionMode="Single"
                   Background="Transparent" BorderThickness="0"
                   ScrollViewer.HorizontalScrollBarVisibility="Disabled"
                   ScrollViewer.CanContentScroll="False"/>
        </Border>
      </Grid>
    </Grid>
  </Grid>
'''

    FOOTER = u'''
  <Grid>
    <TextBlock x:Name="tb_status" VerticalAlignment="Center"
               FontSize="11.5" Foreground="__TEXT_MUTED__"/>
    <StackPanel HorizontalAlignment="Right" Orientation="Horizontal">
      <Button x:Name="btn_close" Content="Close"
              Style="{StaticResource BtnGhost}" Margin="0,0,8,0"/>
      <Button x:Name="btn_apply" Content="Apply all"
              Style="{StaticResource BtnPrimary}"/>
    </StackPanel>
  </Grid>
'''

    def _tokens(xaml):
        """A tool never writes a colour: it reads the lib's tokens. Substituting
        here is what keeps this window in sync when ACCENT moves."""
        return (xaml.replace("__ROW_DIV__",    ui.ROW_DIV)
                    .replace("__CARD_BD__",    ui.CARD_BD)
                    .replace("__WIN_BG__",     ui.WIN_BG)
                    .replace("__TEXT_DIM__",   ui.TEXT_DIM)
                    .replace("__TEXT_MUTED__", ui.TEXT_MUTED))

    BODY   = _tokens(BODY)
    FOOTER = _tokens(FOOTER)

    # What the scan cannot see. Said before anything is deleted, because whatever
    # is in this list turns Solid without a word from Revit.
    #
    # Loaded families are NOT a blind spot here, unlike in Manage Line Styles: a
    # family's subcategories join the project's Object Styles when it loads, and
    # the scan reads those. Element-by-element overrides are left out on purpose:
    # on Snowdon Towers they cost ~4 min with Revit frozen (views x elements) and
    # found none. Phase graphic overrides are not exposed by the API.
    BLIND_SPOTS = (u"The scan does not see overrides made element by element in a view "
                   u"(Override Graphics in View > By Element) or phase graphic overrides: "
                   u"a pattern used only there turns Solid. "
                   u"Neither does it read a view's own V/G on the tabs its template "
                   u"controls: those come back Solid if the template is removed later.")

    # --------------------------------------------------
    # Controller
    # --------------------------------------------------
    class PatternTool(object):
        def __init__(self):
            self.win = ui.parse(
                title    = TITLE,
                subtitle = u"Delete the line patterns nobody uses, merge the duplicates into the one you keep",
                body     = BODY,
                footer   = FOOTER,
                width    = 1160,
                height   = 700,
                context  = doc.Title)

            f = self.win.FindName
            self.tb_search_src  = f("tb_search_src")
            self.cb_dupes_only  = f("cb_dupes_only")
            self.cb_unused_only = f("cb_unused_only")
            self.lb_source      = f("lb_source")
            self.tb_src_count   = f("tb_src_count")
            self.btn_check_all  = f("btn_check_all")
            self.btn_check_none = f("btn_check_none")
            self.btn_purge      = f("btn_purge")
            self.btn_rescan     = f("btn_rescan")
            self.tb_search_tgt  = f("tb_search_tgt")
            self.lb_target      = f("lb_target")
            self.btn_map        = f("btn_map")
            self.btn_unmap      = f("btn_unmap")
            self.btn_clear      = f("btn_clear")
            self.tb_pending_hdr = f("tb_pending_hdr")
            self.lb_pending     = f("lb_pending")
            self.tb_status      = f("tb_status")
            self.btn_close      = f("btn_close")
            self.btn_apply      = f("btn_apply")

            self.mappings  = {}      # source_id_int -> target PatternInfo
            self.checked   = set()   # source_id_int currently checked
            self._src_rows = {}
            self._tgt_rows = {}

            self.tb_search_src.TextChanged   += self.on_search_src
            self.tb_search_tgt.TextChanged   += self.on_search_tgt
            self.cb_dupes_only.Checked       += self.on_search_src
            self.cb_dupes_only.Unchecked     += self.on_search_src
            self.cb_unused_only.Checked      += self.on_search_src
            self.cb_unused_only.Unchecked    += self.on_search_src
            self.lb_target.SelectionChanged  += self.on_target_selection
            self.btn_check_all.Click  += self.on_check_all
            self.btn_check_none.Click += self.on_check_none
            self.btn_purge.Click      += self.on_purge
            self.btn_rescan.Click     += self.on_rescan
            self.btn_map.Click        += self.on_map
            self.btn_unmap.Click      += self.on_unmap
            self.btn_clear.Click      += self.on_clear
            self.btn_apply.Click      += self.on_apply
            self.btn_close.Click      += self.on_close

            self.rebuild_all()

        # ---------- small builders ----------
        def _label(self, text, size, color, italic=False):
            tb = Controls.TextBlock()
            tb.Text       = text
            tb.FontSize   = size
            tb.Foreground = brush(color)
            if italic:
                tb.FontStyle = System.Windows.FontStyles.Italic
            return tb

        def _dup_badge(self, count, faded=False):
            """Semantic, not decoration: it warns that other patterns draw the same.
            Reads STATUS_WARN from the lib instead of inventing a colour."""
            badge = Controls.Border()
            badge.BorderBrush         = brush(ui.STATUS_WARN)
            badge.BorderThickness     = System.Windows.Thickness(1)
            badge.Background          = Media.Brushes.Transparent
            badge.CornerRadius        = System.Windows.CornerRadius(4)
            badge.Padding             = System.Windows.Thickness(6, 1, 6, 1)
            badge.HorizontalAlignment = System.Windows.HorizontalAlignment.Right
            badge.VerticalAlignment   = System.Windows.VerticalAlignment.Top
            label = u"1 duplicate" if count == 1 else u"{} duplicates".format(count)
            badge.Child   = self._label(label, 10, ui.STATUS_WARN)
            badge.Opacity = 0.35 if faded else 1.0
            badge.ToolTip = u"Other pattern(s) have exactly the same dashes, dots and spaces"
            return badge

        def _uses_expander(self, info):
            """Header only. Rows are built on first expand, because a pattern can
            sit in hundreds of view overrides and building them all up front is slow."""
            exp = Controls.Expander()
            exp.Loaded += no_focus_box
            exp.Margin     = System.Windows.Thickness(0, 3, 0, 0)
            exp.Foreground = brush(ui.TEXT_DIM)
            exp.FontSize   = 10.5
            exp.Header     = info.usage_text()
            exp.ToolTip    = u"Expand to see where this pattern is used"
            exp.Tag        = info.id_int
            exp.Expanded  += self.on_uses_expanded
            return exp

        def on_uses_expanded(self, sender, args):
            if sender.Content is not None:
                return
            info = patterns_by_id.get(sender.Tag)
            if info is None:
                return
            inner = Controls.StackPanel()
            inner.Margin = System.Windows.Thickness(12, 4, 0, 4)
            for kind, label, ref in sorted(info.uses, key=lambda u: u[1].lower())[:USE_ROW_CAP]:
                row = self._label(label, 10, ui.TEXT)
                row.TextTrimming = System.Windows.TextTrimming.CharacterEllipsis
                row.ToolTip      = label
                row.Margin       = System.Windows.Thickness(0, 1, 0, 1)
                inner.Children.Add(row)
            hidden = len(info.uses) - min(len(info.uses), USE_ROW_CAP)
            if hidden > 0:
                inner.Children.Add(self._label(
                    u"and {} more".format(hidden), 10, ui.TEXT_HIDDEN))
            sender.Content = inner

        def _make_source_row(self, info):
            item = Controls.ListBoxItem()
            item.Tag       = info.id_int
            item.Padding   = System.Windows.Thickness(8, 7, 8, 7)
            # Not focusable, so the row never takes WPF selection: the checkbox is
            # the single source of truth for what is selected.
            item.Focusable = False

            is_mapped = info.id_int in self.mappings
            name_clr  = ui.TEXT_HIDDEN if is_mapped else ui.TEXT
            meta_clr  = ui.TEXT_HIDDEN if is_mapped else ui.TEXT_DIM

            grid = Controls.Grid()
            for width in (System.Windows.GridLength.Auto,
                          System.Windows.GridLength(1, System.Windows.GridUnitType.Star),
                          System.Windows.GridLength.Auto):
                col = Controls.ColumnDefinition()
                col.Width = width
                grid.ColumnDefinitions.Add(col)

            cb = Controls.CheckBox()
            cb.Tag               = info.id_int
            cb.IsChecked         = info.id_int in self.checked
            cb.VerticalAlignment = System.Windows.VerticalAlignment.Top
            cb.Margin            = System.Windows.Thickness(0, 2, 10, 0)
            cb.Checked          += self.on_row_check
            cb.Unchecked        += self.on_row_check
            Controls.Grid.SetColumn(cb, 0)
            grid.Children.Add(cb)

            stack = Controls.StackPanel()

            name_row = Controls.StackPanel()
            name_row.Orientation = Controls.Orientation.Horizontal
            name_row.Children.Add(self._label(info.name, 13, name_clr, italic=is_mapped))
            if is_mapped:
                name_row.Children.Add(
                    self._label(u"   \u2192   {}".format(self.mappings[info.id_int].name),
                                11.5, ui.ACCENT, italic=True))
            stack.Children.Add(name_row)

            stack.Children.Add(make_preview(info, 260, self._src_scale, faded=is_mapped))

            if info.uses:
                stack.Children.Add(self._uses_expander(info))
            else:
                stack.Children.Add(self._label(info.usage_text(), 10.5, meta_clr))

            Controls.Grid.SetColumn(stack, 1)
            grid.Children.Add(stack)

            if info.dup_count > 0:
                badge = self._dup_badge(info.dup_count, faded=is_mapped)
                Controls.Grid.SetColumn(badge, 2)
                grid.Children.Add(badge)

            item.Content = grid
            return item

        def _make_target_row(self, info):
            item = Controls.ListBoxItem()
            item.Tag     = info.id_int
            item.Padding = System.Windows.Thickness(10, 6, 10, 6)

            stack = Controls.StackPanel()
            stack.Children.Add(self._label(info.name, 13, ui.TEXT))
            stack.Children.Add(make_preview(info, 290, self._tgt_scale))
            item.Content = stack
            return item

        def _make_pending_row(self, src_info, tgt_info):
            item = Controls.ListBoxItem()
            item.Tag     = src_info.id_int
            item.Padding = System.Windows.Thickness(10, 6, 10, 6)

            stack = Controls.StackPanel()
            src = self._label(src_info.name, 11.5, ui.TEXT_DIM, italic=True)
            src.TextTrimming = System.Windows.TextTrimming.CharacterEllipsis
            stack.Children.Add(src)
            tgt = self._label(u"\u2192  {}".format(tgt_info.name), 11.5, ui.TEXT)
            tgt.TextTrimming = System.Windows.TextTrimming.CharacterEllipsis
            stack.Children.Add(tgt)
            item.Content = stack
            return item

        # ---------- rebuilds ----------
        def _filter(self, pool, text, dupes_only=False, unused_only=False):
            text = (text or u"").strip().lower()
            out = []
            for p in pool:
                if dupes_only and p.dup_count == 0:
                    continue
                if unused_only and p.total > 0:
                    continue
                if text and text not in p.name.lower():
                    continue
                out.append(p)
            return out

        def _visible_sources(self):
            return self._filter(patterns, self.tb_search_src.Text,
                                bool(self.cb_dupes_only.IsChecked),
                                bool(self.cb_unused_only.IsChecked))

        def rebuild_all(self):
            # One scale per list for the whole scan, not per filter: a dash keeps
            # its length on screen while the user types.
            self._src_scale = shared_scale(patterns, 260)
            self._tgt_scale = shared_scale(patterns, 290)
            self.rebuild_source()
            self.rebuild_target()
            self.rebuild_pending()
            self.update_status()

        def rebuild_source(self):
            self._src_rows = {}
            self.lb_source.Items.Clear()
            shown = self._visible_sources()
            if self.cb_dupes_only.IsChecked:
                # Clusters of identical patterns together, biggest first, so each
                # merge decision sits on one screen.
                clusters = defaultdict(list)
                for p in shown:
                    clusters[p.signature].append(p)
                ordered = sorted(clusters.values(),
                                 key=lambda g: (-len(g), g[0].name.lower()))
                for idx, group in enumerate(ordered, 1):
                    self.lb_source.Items.Add(self._cluster_header(idx, len(group)))
                    for p in group:
                        self._add_source_row(p)
            else:
                for p in shown:
                    self._add_source_row(p)
            self.sync_row_tints()
            self.update_count(len(shown))

        def _add_source_row(self, info):
            row = self._make_source_row(info)
            self._src_rows[info.id_int] = row
            self.lb_source.Items.Add(row)

        def _cluster_header(self, index, count):
            """Divider between duplicate clusters when Duplicates only is on.
            Shaded and dark, so it reads as the head of the rows below it."""
            item = Controls.ListBoxItem()
            item.Focusable        = False
            item.IsHitTestVisible = False
            item.Padding          = System.Windows.Thickness(8, 6, 8, 6)
            item.Background       = brush(ui.CARD_BD)
            label = self._label(
                u"SAME DASHES  {}   |   {} patterns".format(index, count), 10.5, ui.TEXT)
            label.FontWeight = System.Windows.FontWeights.SemiBold
            item.Content = label
            return item

        def update_count(self, n_shown):
            """Total when nothing filters the list, Showing X/Y as soon as the
            search box or a checkbox does."""
            filtered = (bool((self.tb_search_src.Text or u"").strip()) or
                        bool(self.cb_dupes_only.IsChecked) or
                        bool(self.cb_unused_only.IsChecked))
            if filtered:
                self.tb_src_count.Text = u"SHOWING: {}/{}".format(n_shown, len(patterns))
            else:
                self.tb_src_count.Text = u"TOTAL: {}".format(len(patterns))

        def rebuild_target(self):
            self._tgt_rows = {}
            self.lb_target.Items.Clear()
            for p in self._filter([SOLID] + patterns, self.tb_search_tgt.Text):
                row = self._make_target_row(p)
                self._tgt_rows[p.id_int] = row
                self.lb_target.Items.Add(row)

        def rebuild_pending(self):
            self.lb_pending.Items.Clear()
            for src_id in sorted(self.mappings.keys(),
                                 key=lambda i: patterns_by_id[i].name.lower()):
                self.lb_pending.Items.Add(
                    self._make_pending_row(patterns_by_id[src_id], self.mappings[src_id]))
            self.tb_pending_hdr.Text = u"PENDING MAPPINGS ({})".format(len(self.mappings))

        def sync_row_tints(self):
            """Selection tint for checked rows, the fainter hover tint for rows that
            duplicate a checked one. Both come from the lib so they follow ACCENT."""
            sigs = set()
            for pid in self.checked:
                info = patterns_by_id.get(pid)
                if info is not None and info.dup_count > 0:
                    sigs.add(info.signature)

            for pid, row in self._src_rows.items():
                info = patterns_by_id[pid]
                if pid in self.checked:
                    row.Background = brush(ui.ROW_SEL)
                elif sigs and info.signature in sigs:
                    row.Background = brush(ui.ROW_HOVER)
                else:
                    row.Background = Media.Brushes.Transparent

        def _status_text(self):
            unused = len([p for p in patterns if p.total == 0])
            return (u"{} pattern(s) in project   |   {} unused   |   {} checked   |   "
                    u"{} mapping(s) pending").format(
                len(patterns), unused, len(self.checked), len(self.mappings))

        def update_status(self):
            self.tb_status.Text = self._status_text()

        def set_note(self, text):
            self.tb_status.Text = u"{}   |   {}".format(self._status_text(), text)

        # ---------- Revit-touching events (queued through the external event) ----------
        def on_apply(self, sender, args):
            if not self.mappings:
                ui.alert(u"No mappings to apply.", title=TITLE)
                return
            msg = (u"Merge {} pattern(s) into their targets?\n\nEvery object style, view "
                   u"and template override, filter and type that uses them is repointed to "
                   u"the target, then they are deleted. {} Ctrl+Z undoes the merge."
                   ).format(len(self.mappings), BLIND_SPOTS)
            if not ui.confirm(msg, title=TITLE, yes_text=u"Merge"):
                return
            queue('apply', dict(self.mappings))

        def after_apply(self, summary, details):
            """Called from the handler once the transaction committed. The cached
            scan is now stale (patterns deleted, references remapped), so reset."""
            self.mappings = {}
            self.checked  = set()
            self.rebuild_all()
            groupreport.show(TITLE, summary, details, doc.Title)

        def on_purge(self, sender, args):
            if not self.checked:
                ui.alert(u"Check the patterns you want to delete first. Tick Unused only "
                         u"to see just the ones nothing uses.", title=TITLE)
                return

            # A pattern in a pending mapping is spoken for: deleting a target would
            # leave the mapping pointing at nothing, deleting a source would make
            # Apply all fail on it. Leave both to the merge.
            in_mapping = set(self.mappings.keys())
            for tgt in self.mappings.values():
                in_mapping.add(tgt.id_int)

            to_delete, in_use, mapped = [], [], []
            for pid in self.checked:
                info = patterns_by_id.get(pid)
                if info is None or info.builtin:
                    continue
                if pid in in_mapping:
                    mapped.append(info.name)
                elif info.total > 0:
                    in_use.append(info.name)
                else:
                    to_delete.append(info)

            notes = []
            if in_use:
                notes.append(u"{} checked pattern(s) are in use and will be left alone. "
                             u"To get rid of them, merge them into another pattern."
                             .format(len(in_use)))
            if mapped:
                notes.append(u"{} checked pattern(s) are part of a pending mapping and will "
                             u"be left alone.".format(len(mapped)))

            if not to_delete:
                ui.alert(u"None of the checked patterns can be deleted.\n\n" +
                         (u"\n\n".join(notes) or u"Rescan the model and try again."),
                         title=TITLE)
                return

            to_delete.sort(key=lambda p: p.name.lower())
            shown = [u"  \u2022 " + p.name for p in to_delete[:15]]
            if len(to_delete) > 15:
                shown.append(u"  and {} more".format(len(to_delete) - 15))
            msg = (u"Delete {} unused line pattern(s)?\n\n{}\n\n{} Ctrl+Z undoes the delete."
                   ).format(len(to_delete), u"\n".join(shown), BLIND_SPOTS)
            if notes:
                msg += u"\n\n" + u"\n\n".join(notes)
            if not ui.confirm(msg, title=TITLE, yes_text=u"Delete"):
                return
            queue('purge', [p.id_int for p in to_delete])

        def _carry_mappings(self):
            """The scan was replaced, so point the pending mappings at the new
            PatternInfo objects instead of dropping them: a purge or a rescan has no
            reason to cost the user their merge plan. Only a mapping whose source
            or target no longer exists goes."""
            kept = {}
            for pid, tgt in self.mappings.items():
                if pid not in patterns_by_id:
                    continue
                if tgt.id_int == SOLID_INT:
                    kept[pid] = SOLID
                elif tgt.id_int in patterns_by_id:
                    kept[pid] = patterns_by_id[tgt.id_int]
            self.mappings = kept
            self.checked  = set()

        def after_purge(self, deleted, now_used, failed):
            """Called from the handler after the delete."""
            self._carry_mappings()
            self.rebuild_all()

            msg = u"{} line pattern(s) deleted.".format(len(deleted))
            if now_used:
                msg += (u"\n\n{} pattern(s) were left because something started using them "
                        u"after the window opened:\n".format(len(now_used)) +
                        u"\n".join(u"  \u2022 " + n for n in sorted(now_used)))
            if failed:
                msg += (u"\n\n{} pattern(s) could not be deleted:\n".format(len(failed)) +
                        u"\n".join(u"  \u2022 {}  -  {}".format(n, e) for n, e in failed))
            ui.alert(msg, title=TITLE)

        def on_rescan(self, sender, args):
            queue('rescan', None)

        def after_rescan(self):
            self._carry_mappings()
            self.rebuild_all()
            self.set_note(u"Model rescanned")

        # ---------- pure UI events ----------
        def on_row_check(self, sender, args):
            pid = sender.Tag
            if sender.IsChecked:
                self.checked.add(pid)
            else:
                self.checked.discard(pid)
            self.sync_row_tints()
            self.update_status()

        def on_check_all(self, sender, args):
            for p in self._visible_sources():
                self.checked.add(p.id_int)
            self.rebuild_source()
            self.update_status()

        def on_check_none(self, sender, args):
            self.checked = set()
            self.rebuild_source()
            self.update_status()

        def on_target_selection(self, sender, args):
            """Paint the chosen target with the lib's selection tint."""
            chosen = self.lb_target.SelectedItem
            for tid, row in self._tgt_rows.items():
                row.Background = brush(ui.ROW_SEL) if row is chosen else Media.Brushes.Transparent

        def on_search_src(self, sender, args):
            self.rebuild_source()
            self.update_status()

        def on_search_tgt(self, sender, args):
            self.rebuild_target()

        def on_map(self, sender, args):
            if not self.checked:
                ui.alert(u"Check at least one pattern in the left column first.",
                         title=TITLE)
                return
            tgt_item = self.lb_target.SelectedItem
            if tgt_item is None:
                ui.alert(u"Pick the pattern you want to keep in the middle column.",
                         title=TITLE)
                return
            target = SOLID if tgt_item.Tag == SOLID_INT else patterns_by_id[tgt_item.Tag]

            skipped_self  = []
            skipped_chain = []
            for pid in list(self.checked):
                p = patterns_by_id[pid]
                if p.id_int == target.id_int:
                    skipped_self.append(p.name)
                    continue
                # A into B is invalid when B into C already exists, because B gets deleted.
                if target.id_int in self.mappings:
                    skipped_chain.append(p.name)
                    continue
                self.mappings[p.id_int] = target

            # A pattern that just became a source can no longer be someone else's target
            for src_id, tgt in list(self.mappings.items()):
                if tgt.id_int in self.mappings:
                    del self.mappings[src_id]
                    skipped_chain.append(patterns_by_id[src_id].name)

            self.checked = set()
            self.rebuild_source()
            self.rebuild_pending()
            self.update_status()

            notes = []
            if skipped_self:
                notes.append(u"Skipped (same pattern as the target): " + u", ".join(skipped_self))
            if skipped_chain:
                notes.append(u"Skipped (the target is itself mapped into another pattern, so it "
                             u"will be deleted): " + u", ".join(sorted(set(skipped_chain))))
            if notes:
                ui.alert(u"\n\n".join(notes), title=TITLE)

        def on_unmap(self, sender, args):
            if not self.checked:
                ui.alert(u"Check the mapped patterns you want to unmap.",
                         title=TITLE)
                return
            for pid in self.checked:
                if pid in self.mappings:
                    del self.mappings[pid]
            self.checked = set()
            self.rebuild_source()
            self.rebuild_pending()
            self.update_status()

        def on_clear(self, sender, args):
            if not self.mappings:
                return
            if ui.confirm(u"Discard all {} pending mapping(s)?".format(len(self.mappings)),
                          title=TITLE, yes_text=u"Discard"):
                self.mappings = {}
                self.rebuild_source()
                self.rebuild_pending()
                self.update_status()

        def on_close(self, sender, args):
            self.win.Close()


    def on_window_closed(sender, args):
        """Drop the cross references so the persistent engine does not hold the
        window, the handler and the whole pattern scan alive after closing."""
        try:
            handler.controller = None
            handler.action     = None
            handler.payload    = None
        except:
            pass


    tool = PatternTool()
    handler.controller = tool
    tool.win.Closed += on_window_closed
    tool.win.Show()     # modeless: Revit stays usable while the window is open

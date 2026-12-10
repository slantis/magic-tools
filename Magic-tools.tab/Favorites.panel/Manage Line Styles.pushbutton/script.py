# -*- coding: utf-8 -*-
__title__ = "Manage Line\nStyles"
__doc__ = "Lists every Line Style with its usage, deletes the ones no line uses, flags visual duplicates, and merges the ones you pick into the style you keep. Elements inside groups cannot be edited by the API: the tool points you to them so you can edit them by hand."

# Required for modeless windows. Without it pyRevit tears the engine down as soon
# as the script returns (which happens immediately, since Show() does not block)
# and its cleanup deletes every global, so the window's event handlers end up
# referencing names that no longer exist and silently do nothing.
__persistentengine__ = True

import traceback

# The WPF assemblies have to be referenced before System.Windows.* can be
# imported. pyrevit.forms used to do this for us; slantisui does it too, but
# only once its own import runs, which is after these lines.
import clr
clr.AddReference('PresentationFramework')
clr.AddReference('PresentationCore')
clr.AddReference('WindowsBase')

import System
import System.Collections.Generic
import System.Windows
import System.Windows.Controls as Controls
import System.Windows.Media as Media
import System.Windows.Shapes as Shapes

from Autodesk.Revit import UI

from pyrevit import revit, DB, script
from collections import defaultdict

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

    TITLE = u"Manage Line Styles"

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

    MAGNIFIER     = u"\uE721"   # Segoe MDL2 Assets search glyph
    GROUP_ROW_CAP = 60          # group rows rendered per style
    LINE_ROW_CAP  = 20          # line rows rendered per group

    # --------------------------------------------------
    # Version-safe ElementId integer
    # Revit 2026 removed ElementId.IntegerValue in favour of .Value
    # --------------------------------------------------
    def eid_int(element_id):
        try:
            return element_id.Value
        except AttributeError:
            return element_id.IntegerValue

    SOLID_PATTERN_IDS = {-1, -3000010}  # InvalidElementId and Revit built-in solid

    # --------------------------------------------------
    # Style data
    # --------------------------------------------------
    def get_style_signature(gs):
        """Visual fingerprint: (color, pattern, weight). Used to flag duplicates."""
        cat        = gs.GraphicsStyleCategory
        color      = cat.LineColor
        pattern_id = cat.GetLinePatternId(DB.GraphicsStyleType.Projection)
        weight     = cat.GetLineWeight(DB.GraphicsStyleType.Projection)
        color_tuple = (color.Red, color.Green, color.Blue) if (color and color.IsValid) else (0, 0, 0)
        # Normalize every "solid" representation to one token. Revit reports solid as
        # either InvalidElementId (-1) OR the built-in id (-3000010), so two identical
        # solid styles would otherwise get different signatures and never match.
        if pattern_id is None:
            pattern_int = -1
        else:
            pid = eid_int(pattern_id)
            pattern_int = -1 if pid in SOLID_PATTERN_IDS else pid
        try:
            weight_int = int(weight) if weight is not None else -1
        except:
            weight_int = -1
        return (color_tuple, pattern_int, weight_int)


    def get_pattern_name(pattern_int):
        if pattern_int is None or pattern_int in SOLID_PATTERN_IDS or pattern_int < 0:
            return "Solid"
        try:
            pattern = doc.GetElement(_make_eid(pattern_int))
            return pattern.Name if pattern else "Solid"
        except:
            return "Solid"


    class StyleInfo(object):
        """Everything the UI needs about one line style."""
        def __init__(self, gs, subcat):
            self.gs          = gs
            self.subcat      = subcat
            self.id_int      = eid_int(gs.Id)
            self.name        = revit.query.get_name(gs)
            # Thin Lines, Medium Lines and the rest of Revit's own styles carry a
            # negative id. They can be merge targets, but never purged.
            self.builtin     = eid_int(subcat.Id) < 0
            self.signature   = get_style_signature(gs)
            self.color       = self.signature[0]
            self.pattern     = self.signature[1]
            self.weight      = self.signature[2]
            self.pat_name    = get_pattern_name(self.pattern)
            self.n_normal    = 0
            self.n_grouped   = 0
            self.dup_count   = 0
            self.group_ids   = []    # unique outermost group instances, scan order
            self._group_seen = set()
            self.by_group    = {}    # group_id_int -> [ElementId of lines inside it]
            self.grouped_ids = []    # every grouped line ElementId, flat
            self.normal_ids  = []    # plain, editable ElementIds outside any group
            # Filled region boundaries are sketch curves: el.LineStyle cannot be
            # assigned on them, they are remapped through FilledRegion.SetLineStyleId.
            self.fr_free     = set()  # filled region ids (int) outside any group
            self.n_fr        = 0      # boundary curves using this style, anywhere

        def add_grouped(self, gid, el_id):
            key = eid_int(gid)
            if key not in self._group_seen:
                self._group_seen.add(key)
                self.group_ids.append(gid)
                self.by_group[key] = []
            self.by_group[key].append(el_id)
            self.grouped_ids.append(el_id)

        @property
        def total(self):
            return self.n_normal + self.n_grouped + len(self.fr_free)

        def meta_text(self):
            r, g, b = self.color
            return u"RGB({},{},{})   |   {}   |   W{}".format(
                r, g, b, self.pat_name, self.weight if self.weight >= 0 else "-")

        def usage_text(self):
            if self.total == 0:
                return u"unused"
            parts = []
            if self.n_normal:
                parts.append(u"{} element(s)".format(self.n_normal))
            if self.fr_free:
                parts.append(u"{} filled region boundary(ies)".format(len(self.fr_free)))
            return u"   |   ".join(parts) if parts else u"only inside groups"


    def collect_styles():
        lines_category = doc.Settings.Categories.get_Item(DB.BuiltInCategory.OST_Lines)
        found = []
        for subcat in lines_category.SubCategories:
            gs = subcat.GetGraphicsStyle(DB.GraphicsStyleType.Projection)
            if not gs:
                continue
            name = revit.query.get_name(gs)
            if name.startswith("<"):    # <Sketch>, <Hidden> and friends are not editable
                continue
            found.append(StyleInfo(gs, subcat))
        found.sort(key=lambda s: s.name.lower())
        return found


    FR_OF_CURVE = {}    # curve id int  -> filled region id int
    FR_STYLES   = {}    # filled region id int -> set of line style ids used
    FR_GROUP    = {}    # filled region id int -> owning group ElementId, or None


    def scan_filled_regions():
        """Map every filled region boundary curve back to its region.

        Boundary curves are sketch curves, so they cannot be reached from the region
        by geometry: GetDependentElements is what links them."""
        FR_OF_CURVE.clear()
        FR_STYLES.clear()
        FR_GROUP.clear()
        cfilter = DB.ElementClassFilter(DB.CurveElement)
        for fr in DB.FilteredElementCollector(doc).OfClass(DB.FilledRegion):
            frid = eid_int(fr.Id)
            try:
                gid = fr.GroupId
                FR_GROUP[frid] = gid if (gid and gid != DB.ElementId.InvalidElementId) else None
            except:
                FR_GROUP[frid] = None
            FR_STYLES[frid] = set()
            try:
                for cid in fr.GetDependentElements(cfilter):
                    FR_OF_CURVE[eid_int(cid)] = frid
            except:
                pass


    def scan_usage(style_list):
        """One pass over CurveElement only: .LineStyle exists only on CurveElement
        subclasses, and OfClass() is a quick filter that runs natively before
        elements are loaded into managed memory.

        Grouped elements are attributed to their OUTERMOST group, since that is the
        group the user actually has to open."""
        by_id = {}
        for s in style_list:
            by_id[s.id_int] = s

        def outermost(gid):
            result = gid
            parent = doc.GetElement(gid)
            while parent is not None:
                try:
                    pgid = parent.GroupId
                    if pgid and pgid != DB.ElementId.InvalidElementId:
                        result = pgid
                        parent = doc.GetElement(pgid)
                    else:
                        break
                except:
                    break
            return result

        for el in DB.FilteredElementCollector(doc).OfClass(DB.CurveElement):
            try:
                info = by_id.get(eid_int(el.LineStyle.Id))
                if info is None:
                    continue

                # Filled region boundary? Those are sketch curves: el.LineStyle is
                # not assignable on them, the region owns the style. Route them to
                # the region and never into normal_ids, or the tool would promise a
                # remap it cannot perform.
                fr_id = FR_OF_CURVE.get(eid_int(el.Id))
                if fr_id is not None:
                    FR_STYLES.setdefault(fr_id, set()).add(info.id_int)
                    info.n_fr += 1
                    fr_group = FR_GROUP.get(fr_id)
                    if fr_group is None:
                        info.fr_free.add(fr_id)
                    else:
                        info.n_grouped += 1
                        info.add_grouped(outermost(fr_group), el.Id)
                    continue

                gid = None
                try:
                    gid = el.GroupId
                except:
                    gid = None
                if gid and gid != DB.ElementId.InvalidElementId:
                    info.n_grouped += 1
                    info.add_grouped(outermost(gid), el.Id)
                else:
                    info.n_normal += 1
                    info.normal_ids.append(el.Id)
            except:
                pass
        return by_id


    def mark_duplicates(style_list):
        sig_map = defaultdict(list)
        for s in style_list:
            sig_map[s.signature].append(s)
        for sig, group in sig_map.items():
            for s in group:
                s.dup_count = len(group) - 1


    styles = collect_styles()
    if not styles:
        ui.alert(u"No editable Line Styles found in this project.", title=TITLE)
        script.exit()

    scan_filled_regions()
    styles_by_id = scan_usage(styles)
    mark_duplicates(styles)

    # --------------------------------------------------
    # Line preview
    # --------------------------------------------------
    def get_dash_array(pattern_int):
        """Revit LinePattern to a WPF StrokeDashArray. None means solid."""
        if pattern_int is None or pattern_int in SOLID_PATTERN_IDS or pattern_int < 0:
            return None
        try:
            pattern = doc.GetElement(_make_eid(pattern_int))
            if pattern is None:
                return None
            vals = []
            try:
                for seg in pattern.GetSegments():
                    try:
                        type_str = seg.Type.ToString()
                        length   = float(seg.Length)
                        if type_str == 'Dot':
                            vals.append(('dot', 0.0))
                        elif type_str == 'Space':
                            vals.append(('space', length))
                        else:
                            vals.append(('dash', length))
                    except:
                        pass
            except:
                pass

            if vals:
                dash_lengths = [v for t, v in vals if t == 'dash' and v > 0]
                ref = max(dash_lengths) if dash_lengths else 0.01
                scale = 8.0 / ref
                da = Media.DoubleCollection()
                for seg_type, length in vals:
                    if seg_type == 'dot':
                        da.Add(0.6)
                    elif seg_type == 'space':
                        da.Add(max(length * scale, 1.0))
                    else:
                        da.Add(max(length * scale, 0.6))
                if da.Count % 2 != 0:
                    da.Add(1.0)
                return da

            # Non-solid but segments unreadable: generic dash so it does not read as solid
            da = Media.DoubleCollection()
            da.Add(6.0)
            da.Add(3.0)
            return da
        except:
            return None


    def make_preview(info, width=230, faded=False):
        """The line itself, drawn onto the row. Colors come from the Revit element,
        not from the theme, so no palette token applies here."""
        canvas = Controls.Canvas()
        canvas.Height              = 11
        canvas.Width               = width
        canvas.ClipToBounds        = True
        canvas.Margin              = System.Windows.Thickness(0, 3, 0, 2)
        canvas.HorizontalAlignment = System.Windows.HorizontalAlignment.Left

        r, g, b = info.color
        stroke = Media.SolidColorBrush(Media.Color.FromRgb(r, g, b))

        if info.weight and info.weight > 0:
            thickness = max(1.0, min(info.weight * 0.35, 4.0))
        else:
            thickness = 1.0

        dash = get_dash_array(info.pattern)

        if dash:
            # Ghost at true weight so thickness is still readable on dashed styles
            ghost = Shapes.Line()
            ghost.X1, ghost.Y1, ghost.X2, ghost.Y2 = 0, 5, width, 5
            ghost.Stroke          = stroke
            ghost.StrokeThickness = thickness
            ghost.Opacity         = 0.18
            canvas.Children.Add(ghost)

        line = Shapes.Line()
        line.X1, line.Y1, line.X2, line.Y2 = 0, 5, width, 5
        line.Stroke = stroke
        if dash:
            line.StrokeThickness = 1.0
            line.StrokeDashArray = dash
            line.StrokeDashCap   = Media.PenLineCap.Flat
        else:
            line.StrokeThickness = thickness
        canvas.Children.Add(line)

        if faded:
            canvas.Opacity = 0.35
        return canvas

    # --------------------------------------------------
    # External event plumbing
    #
    # The window is modeless so Revit stays usable while it is open. That means
    # button handlers run OUTSIDE a valid Revit API context, where transactions,
    # selection changes and PostCommand are all illegal. Everything that touches
    # Revit is therefore queued here and executed by Revit through an
    # ExternalEvent, which does run in a valid context.
    # --------------------------------------------------
    class RevitActionHandler(UI.IExternalEventHandler):
        def __init__(self):
            self.action     = None    # 'select' | 'edit_group' | 'apply' | 'purge' | 'rescan'
            self.payload    = None
            self.controller = None

        def GetName(self):
            return "Magic Tools - Manage Line Styles"

        def Execute(self, app):
            try:
                if self.action == 'select':
                    self._select(self.payload)
                elif self.action == 'edit_group':
                    self._edit_group(app, self.payload)
                elif self.action == 'apply':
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

        def _to_id_list(self, element_ids):
            ids = System.Collections.Generic.List[DB.ElementId]()
            for eid in element_ids:
                ids.Add(eid)
            return ids

        def _owner_view(self, el_id):
            """The view a view-specific element lives in, or None for model elements.

            Detail lines belong to exactly one view. ShowElements cannot find them
            from an unrelated view, which is why the magnifier looked dead."""
            try:
                el = doc.GetElement(el_id)
                if el is None:
                    return None
                vid = el.OwnerViewId
                if vid is None or vid == DB.ElementId.InvalidElementId:
                    return None
                view = doc.GetElement(vid)
                if isinstance(view, DB.View) and not view.IsTemplate:
                    return view
            except:
                pass
            return None

        def _select(self, element_ids):
            if not element_ids:
                return

            # Activate the owning view BEFORE selecting: changing the active view
            # clears the selection, and a view-specific element is invisible (and
            # unreachable for ShowElements) from anywhere else.
            view = self._owner_view(element_ids[0])
            opened = None
            if view is not None:
                try:
                    if uidoc.ActiveView is None or uidoc.ActiveView.Id != view.Id:
                        uidoc.ActiveView = view
                        opened = view.Name
                except Exception as ex:
                    ui.alert(u"Could not open the view that owns this element "
                             u"({}).\n\n{}".format(view.Name, str(ex)),
                             title=TITLE)
                    return

            ids = self._to_id_list(element_ids)
            uidoc.Selection.SetElementIds(ids)
            try:
                uidoc.ShowElements(ids)
            except Exception:
                # Revit raises when it cannot find a good view to zoom into. The
                # elements are still selected, so say so instead of going quiet.
                ui.alert(u"Selected {} element(s), but Revit could not zoom to them.\n\n"
                         u"They may be hidden in the current view or filtered out by "
                         u"a view template. Use Modify > Selection to step through "
                         u"them.".format(len(element_ids)),
                         title=TITLE)
                return

            if opened:
                # Silent success is confusing when the window covers the drawing
                # area, so name the view that was opened.
                self.controller_note(u"Opened view: {}".format(opened))

        def controller_note(self, text):
            if self.controller is not None:
                try:
                    self.controller.set_note(text)
                except:
                    pass

        def _edit_group(self, app, payload):
            """Select the lines, then post Revit's own Edit Group command.

            Group edit mode is not exposed in the Revit API (Autodesk change request
            REVIT-99372), so posting the native command is the only way in.
            PostCommand takes no arguments, so it acts on the current selection.
            """
            group_id, element_ids = payload

            # Zoom to the LINES, not the group: it puts the view on the exact spot
            # and leaves the drawing area showing what has to be fixed.
            self._select(element_ids)

            # Then leave the GROUP selected, which is what Edit Group acts on.
            try:
                ids = self._to_id_list([group_id])
                uidoc.Selection.SetElementIds(ids)
            except:
                pass

            # The enum member is not the same across releases and may not exist at
            # all, so probe instead of assuming one name.
            cmd_id = None
            for name in ('EditGroup', 'EditSelectedGroup', 'GroupEdit'):
                cmd_enum = getattr(UI.PostableCommand, name, None)
                if cmd_enum is None:
                    continue
                try:
                    candidate = UI.RevitCommandId.LookupPostableCommandId(cmd_enum)
                except:
                    candidate = None
                if candidate is not None:
                    cmd_id = candidate
                    break

            if cmd_id is None:
                ui.alert(u"Revit does not expose Edit Group to the API in this version, "
                         u"so it cannot be opened automatically.\n\nThe view is now on the "
                         u"group and the group is selected: press Edit Group on the ribbon "
                         u"(or double click the group) and fix the lines there.",
                         title=TITLE)
                return

            try:
                if not app.CanPostCommand(cmd_id):
                    raise Exception("Revit will not accept the command right now.")
                app.PostCommand(cmd_id)
            except Exception as ex:
                ui.alert(u"Could not open group edit mode automatically.\n\n{}\n\nThe view "
                         u"is on the group and the group is selected: press Edit Group on "
                         u"the ribbon instead.".format(str(ex)),
                         title=TITLE)

        def _rescan(self):
            """Re-read the model.

            This has to run in here rather than straight from the button: a
            FilteredElementCollector called outside a valid API context hands back
            cached results, so the style list refreshed while the element counts
            stayed frozen at whatever they were when the window opened.
            """
            global styles, styles_by_id
            styles = collect_styles()
            scan_filled_regions()
            styles_by_id = scan_usage(styles)
            mark_duplicates(styles)
            if self.controller is not None:
                self.controller.after_rescan()

        def _purge(self, style_ids):
            """Delete the given styles, but only the ones still unused right now.

            The window is modeless, so lines may have been drawn since the scan the
            user looked at. Rescan here, where the collector is reliable, and judge
            each style on fresh counts: doc.Delete() on a style that something still
            uses does not refuse, it silently moves those lines to Thin Lines.
            """
            global styles, styles_by_id
            styles = collect_styles()
            scan_filled_regions()
            styles_by_id = scan_usage(styles)
            mark_duplicates(styles)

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

            t = DB.Transaction(doc, "Delete Unused Line Styles")
            t.Start()
            try:
                for sid in style_ids:
                    info = styles_by_id.get(sid)
                    if info is None or info.builtin or sid in spoken_for:
                        continue
                    if info.total > 0:
                        now_used.append(info.name)
                        continue
                    try:
                        doc.Delete(info.subcat.Id)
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

            styles = collect_styles()
            scan_filled_regions()
            styles_by_id = scan_usage(styles)
            mark_duplicates(styles)

            if self.controller is not None:
                self.controller.after_purge(deleted, now_used, failed)

        def _apply(self, mappings):
            # Declared first: Python 3 refuses a global after the name is used.
            global styles, styles_by_id
            updated        = 0
            fr_updated     = 0
            fr_mixed       = []      # (StyleInfo, filled region id) left untouched
            deleted        = []
            kept_in_groups = []
            failed         = []

            # Elements inside groups are never touched: Revit blocks edits to grouped
            # elements outside group edit mode, and worse, doc.Delete() on a style
            # still referenced inside a group silently reassigns those elements to
            # Thin Lines instead of raising. So a style survives whenever it still
            # has grouped usage.
            t = DB.Transaction(doc, "Merge Line Styles")
            t.Start()
            try:
                for src_id, target in mappings.items():
                    src    = styles_by_id[src_id]
                    new_gs = doc.GetElement(target.gs.Id)
                    for el_id in src.normal_ids:
                        try:
                            el = doc.GetElement(el_id)
                            if el is None:
                                continue
                            # Hard guard: never touch elements inside any group
                            try:
                                gid = el.GroupId
                                if gid and gid != DB.ElementId.InvalidElementId:
                                    continue
                            except:
                                pass
                            el.LineStyle = new_gs
                            updated += 1
                        except:
                            pass

                # Filled region boundaries: the region owns the style, so it is
                # remapped through SetLineStyleId. That call rewrites EVERY boundary
                # of the region, so it is only safe when all the styles the region
                # uses are heading to the same target. Anything mixed is left alone
                # and reported, rather than silently flattening the other boundary.
                for src_id, target in mappings.items():
                    src = styles_by_id[src_id]
                    for fr_id in src.fr_free:
                        used = FR_STYLES.get(fr_id, set())
                        targets = set()
                        for sid in used:
                            tgt = mappings.get(sid)
                            targets.add(tgt.id_int if tgt is not None else sid)
                        if len(targets) != 1:
                            fr_mixed.append((src, fr_id))
                            continue
                        try:
                            fr = doc.GetElement(_make_eid(fr_id))
                            if fr is None:
                                continue
                            fr.SetLineStyleId(target.gs.Id)
                            fr_updated += 1
                        except Exception as ex:
                            fr_mixed.append((src, fr_id))

                mixed_ids = set()
                for src, fr_id in fr_mixed:
                    mixed_ids.add(src.id_int)

                for src_id, target in mappings.items():
                    src = styles_by_id[src_id]
                    # Anything still referencing the style blocks the delete: Revit
                    # would silently reassign those elements to Thin Lines instead
                    # of refusing.
                    if src.n_grouped > 0 or src_id in mixed_ids:
                        kept_in_groups.append((src, target.name))
                        continue
                    try:
                        doc.Delete(src.subcat.Id)
                        deleted.append(src.name)
                    except Exception as ex:
                        failed.append((src.name, str(ex)))

                t.Commit()
            except Exception:
                t.RollBack()
                ui.alert(u"Merge rolled back:\n\n{}".format(traceback.format_exc()),
                         title=TITLE)
                return

            details = report(fr_mixed, kept_in_groups, failed)

            summary = u"{} element(s) remapped\n{} filled region(s) remapped\n" \
                      u"{} style(s) deleted".format(updated, fr_updated, len(deleted))
            if kept_in_groups:
                summary += u"\n{} style(s) kept (still in use)".format(len(kept_in_groups))
            if fr_mixed:
                summary += u"\n{} filled region(s) left untouched".format(len(fr_mixed))
            if failed:
                summary += u"\n{} style(s) failed to delete".format(len(failed))

            # Still inside the external event, so the collector is reliable here:
            # refresh now instead of leaving stale counts on screen.
            styles = collect_styles()
            scan_filled_regions()
            styles_by_id = scan_usage(styles)
            mark_duplicates(styles)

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
    # Plain text for the /slantis report dialog, not the pyRevit output window. The
    # grouped block is shared with the other Manage tools (lib/groupreport.py).
    # --------------------------------------------------
    def report(fr_mixed, kept_in_groups, failed):
        """Lines that need the user's attention, empty when the run was clean."""
        lines = []
        if fr_mixed:
            # SetLineStyleId rewrites every boundary of a filled region at once, so
            # a region that mixes the merged style with another one is left alone.
            lines.append(u"{} filled region(s) left untouched: their boundary also uses a style".format(
                len(fr_mixed)))
            lines.append(u"that is not going to the same target, and Revit changes every boundary")
            lines.append(u"of a region at once. Fix them by hand:")
            for src, fr_id in sorted(fr_mixed, key=lambda x: x[0].name.lower()):
                others = []
                for sid in FR_STYLES.get(fr_id, set()):
                    other = styles_by_id.get(sid)
                    if other is not None and sid != src.id_int:
                        others.append(other.name)
                line = u"    - \"{}\" in filled region ID {}".format(src.name, fr_id)
                if others:
                    line += u" (also uses: {})".format(u", ".join(sorted(others)))
                lines.append(line)
            lines.append(u"")
        # A style kept only for a mixed region is already explained above.
        grouped = [k for k in kept_in_groups if k[0].n_grouped]
        return (lines + groupreport.kept_lines(doc, grouped, u"line(s)") +
                groupreport.failed_lines(failed, u"style(s)"))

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
               Text="Purge: tick Unused only, check the styles to remove and press Delete unused.   Merge: check the styles you want to get rid of, pick the style to keep in the middle column and press Map styles. Repeat as needed, then Apply all. Revit stays usable while this window is open."/>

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
          <TextBlock Text="ALL LINE STYLES" Style="{StaticResource SectionHead}"/>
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
                   ToolTip="Type to filter by name"/>
          <CheckBox x:Name="cb_dupes_only" Grid.Column="1" Margin="12,0,0,0"
                    VerticalAlignment="Center" Content="Duplicates only"/>
          <CheckBox x:Name="cb_unused_only" Grid.Column="2" Margin="12,0,0,0"
                    VerticalAlignment="Center" Content="Unused only"
                    ToolTip="Show only the styles no line, detail line or filled region boundary uses"/>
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
                  ToolTip="Delete the checked styles that nothing uses. Styles in use are left alone."/>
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
        <TextBlock Grid.Row="0" Text="STYLE TO KEEP (TARGET)" Style="{StaticResource SectionHead}"/>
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
          <Button x:Name="btn_map" Content="Map styles"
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

    # --------------------------------------------------
    # Controller
    # --------------------------------------------------
    class MergeTool(object):
        def __init__(self):
            self.win = ui.parse(
                title    = TITLE,
                subtitle = u"Delete the line styles nobody uses, merge the duplicates into the one you keep",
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

            self.ghost_style = self.win.FindResource("BtnGhost")

            self.mappings  = {}      # source_id_int -> target StyleInfo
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

        def _mini_button(self, content, tooltip, tag, click, width=24, glyph=False):
            """Icon-sized ghost button. Reuses the lib's BtnGhost look and only
            tightens the padding, which is geometry, not colour."""
            btn = Controls.Button()
            btn.Content = content
            btn.Style   = self.ghost_style
            if glyph:
                btn.FontFamily = Media.FontFamily("Segoe MDL2 Assets")
            btn.FontSize = 10
            btn.Width    = width
            btn.Height   = 20
            btn.Padding  = System.Windows.Thickness(0)
            btn.Margin   = System.Windows.Thickness(0, 0, 6, 0)
            btn.ToolTip  = tooltip
            btn.Tag      = tag
            btn.Click   += click
            return btn

        def _magnifier(self, element_ids, tooltip):
            return self._mini_button(MAGNIFIER, tooltip, element_ids,
                                     self.on_show_elements, glyph=True)

        def _dup_badge(self, count, faded=False):
            """Semantic, not decoration: it warns that other styles look identical.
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
            badge.ToolTip = u"Other style(s) share this exact color, pattern and weight"
            return badge

        def _view_name(self, el_id):
            """Name of the view a view-specific element belongs to, or empty for
            model elements (which exist everywhere)."""
            try:
                el = doc.GetElement(el_id)
                if el is None:
                    return u""
                vid = el.OwnerViewId
                if vid is None or vid == DB.ElementId.InvalidElementId:
                    return u""
                view = doc.GetElement(vid)
                return view.Name if view is not None else u""
            except:
                return u""

        def _group_expander(self, info):
            """Header only. Rows are built on first expand, because a style can sit
            in hundreds of groups and building them all up front is slow."""
            exp = Controls.Expander()
            exp.Loaded += no_focus_box
            exp.Margin     = System.Windows.Thickness(0, 3, 0, 0)
            exp.Foreground = brush(ui.TEXT_DIM)
            exp.FontSize   = 10
            exp.Header     = u"{} line(s) inside {} group instance(s)".format(
                info.n_grouped, len(info.group_ids))
            exp.ToolTip    = (u"Revit blocks edits to grouped elements outside group edit mode. "
                              u"Expand to open each group and select its lines.")
            exp.Tag        = info.id_int
            exp.Expanded  += self.on_group_expanded
            return exp

        def on_group_expanded(self, sender, args):
            if sender.Content is not None:
                return
            info = styles_by_id.get(sender.Tag)
            if info is None:
                return

            inner = Controls.StackPanel()
            inner.Margin = System.Windows.Thickness(12, 4, 0, 4)

            for gid in info.group_ids[:GROUP_ROW_CAP]:
                key    = eid_int(gid)
                el_ids = info.by_group.get(key, [])

                gname = ""
                try:
                    grp = doc.GetElement(gid)
                    if grp is not None:
                        gname = grp.Name
                except:
                    pass

                grow = Controls.StackPanel()
                grow.Orientation = Controls.Orientation.Horizontal
                grow.Margin      = System.Windows.Thickness(0, 4, 0, 1)

                grow.Children.Add(self._mini_button(
                    u"Edit in group",
                    u"Select this group and open Revit's Edit Group mode",
                    (gid, list(el_ids)),
                    self.on_edit_group,
                    width=84))

                grow.Children.Add(self._magnifier(
                    list(el_ids),
                    u"Select the {} line(s) of this style inside this group".format(len(el_ids))))

                glabel = u"group {}".format(key)
                if gname:
                    glabel += u"  ({})".format(gname)
                glabel += u"   -   {} line(s)".format(len(el_ids))
                vname = self._view_name(el_ids[0]) if el_ids else u""
                if vname:
                    glabel += u"   -   view: {}".format(vname)
                gtxt = self._label(glabel, 10, ui.TEXT)
                gtxt.VerticalAlignment = System.Windows.VerticalAlignment.Center
                grow.Children.Add(gtxt)

                inner.Children.Add(grow)

                for el_id in el_ids[:LINE_ROW_CAP]:
                    lrow = Controls.StackPanel()
                    lrow.Orientation = Controls.Orientation.Horizontal
                    lrow.Margin      = System.Windows.Thickness(26, 1, 0, 1)

                    # A filled region boundary is a sketch curve: selecting the
                    # curve is useless, the region is what the user can act on.
                    fr_id = FR_OF_CURVE.get(eid_int(el_id))
                    if fr_id is not None:
                        lrow.Children.Add(self._magnifier(
                            [_make_eid(fr_id)],
                            u"Select and zoom to filled region {}".format(fr_id)))
                    else:
                        lrow.Children.Add(self._magnifier(
                            [el_id], u"Select and zoom to this line"))

                    ltext = u"ID {}".format(eid_int(el_id))
                    if fr_id is not None:
                        ltext += u"   -   filled region boundary, FR {}".format(fr_id)
                    lview = self._view_name(el_id)
                    if lview:
                        ltext += u"   -   {}".format(lview)
                    clr = ui.STATUS_WARN if fr_id is not None else ui.TEXT_MUTED
                    ltxt = self._label(ltext, 10, clr)
                    ltxt.VerticalAlignment = System.Windows.VerticalAlignment.Center
                    lrow.Children.Add(ltxt)
                    inner.Children.Add(lrow)

                hidden_lines = len(el_ids) - min(len(el_ids), LINE_ROW_CAP)
                if hidden_lines > 0:
                    note = self._label(u"      and {} more line(s) in this group".format(
                        hidden_lines), 10, ui.TEXT_HIDDEN)
                    note.Margin = System.Windows.Thickness(26, 1, 0, 1)
                    inner.Children.Add(note)

            hidden_groups = len(info.group_ids) - min(len(info.group_ids), GROUP_ROW_CAP)
            if hidden_groups > 0:
                note = self._label(
                    u"and {} more group instance(s).".format(hidden_groups), 10, ui.TEXT_HIDDEN)
                note.TextWrapping = System.Windows.TextWrapping.Wrap
                note.Margin       = System.Windows.Thickness(0, 4, 0, 0)
                inner.Children.Add(note)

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

            stack.Children.Add(self._label(info.meta_text(), 10.5, meta_clr))
            stack.Children.Add(make_preview(info, width=230, faded=is_mapped))

            if info.n_normal or not info.n_grouped:
                stack.Children.Add(self._label(info.usage_text(), 10.5, meta_clr))
            if info.n_grouped:
                stack.Children.Add(self._group_expander(info))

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
            stack.Children.Add(self._label(info.meta_text(), 10.5, ui.TEXT_DIM))
            stack.Children.Add(make_preview(info, width=200))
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
        def _filter(self, text, dupes_only=False, unused_only=False):
            text = (text or u"").strip().lower()
            out = []
            for s in styles:
                if dupes_only and s.dup_count == 0:
                    continue
                if unused_only and s.total > 0:
                    continue
                if text and text not in s.name.lower():
                    continue
                out.append(s)
            return out

        def _visible_sources(self):
            return self._filter(self.tb_search_src.Text,
                                bool(self.cb_dupes_only.IsChecked),
                                bool(self.cb_unused_only.IsChecked))

        def rebuild_all(self):
            self.rebuild_source()
            self.rebuild_target()
            self.rebuild_pending()
            self.update_status()

        def rebuild_source(self):
            self._src_rows = {}
            self.lb_source.Items.Clear()
            shown = self._visible_sources()
            if self.cb_dupes_only.IsChecked:
                # Clusters of identical styles together, biggest first, so each
                # merge decision sits on one screen.
                clusters = defaultdict(list)
                for s in shown:
                    clusters[s.signature].append(s)
                ordered = sorted(clusters.values(),
                                 key=lambda g: (-len(g), g[0].name.lower()))
                for idx, group in enumerate(ordered, 1):
                    self.lb_source.Items.Add(self._cluster_header(idx, len(group)))
                    for s in group:
                        self._add_source_row(s)
            else:
                for s in shown:
                    self._add_source_row(s)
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
                u"SAME SETTINGS  {}   |   {} styles".format(index, count), 10.5, ui.TEXT)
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
                self.tb_src_count.Text = u"SHOWING: {}/{}".format(n_shown, len(styles))
            else:
                self.tb_src_count.Text = u"TOTAL: {}".format(len(styles))

        def rebuild_target(self):
            self._tgt_rows = {}
            self.lb_target.Items.Clear()
            for s in self._filter(self.tb_search_tgt.Text):
                row = self._make_target_row(s)
                self._tgt_rows[s.id_int] = row
                self.lb_target.Items.Add(row)

        def rebuild_pending(self):
            self.lb_pending.Items.Clear()
            for src_id in sorted(self.mappings.keys(),
                                 key=lambda i: styles_by_id[i].name.lower()):
                self.lb_pending.Items.Add(
                    self._make_pending_row(styles_by_id[src_id], self.mappings[src_id]))
            self.tb_pending_hdr.Text = u"PENDING MAPPINGS ({})".format(len(self.mappings))

        def sync_row_tints(self):
            """Selection tint for checked rows, the fainter hover tint for rows that
            duplicate a checked one. Both come from the lib so they follow ACCENT."""
            sigs = set()
            for sid in self.checked:
                info = styles_by_id.get(sid)
                if info is not None and info.dup_count > 0:
                    sigs.add(info.signature)

            for sid, row in self._src_rows.items():
                info = styles_by_id[sid]
                if sid in self.checked:
                    row.Background = brush(ui.ROW_SEL)
                elif sigs and info.signature in sigs:
                    row.Background = brush(ui.ROW_HOVER)
                else:
                    row.Background = Media.Brushes.Transparent

        def _status_text(self):
            unused = len([s for s in styles if s.total == 0])
            return (u"{} style(s) in project   |   {} unused   |   {} checked   |   "
                    u"{} mapping(s) pending").format(
                len(styles), unused, len(self.checked), len(self.mappings))

        def update_status(self):
            self.tb_status.Text = self._status_text()

        def set_note(self, text):
            """Transient message appended to the footer, used to confirm navigation
            that happens behind this window."""
            self.tb_status.Text = u"{}   |   {}".format(self._status_text(), text)

        # ---------- Revit-touching events (queued through the external event) ----------
        def on_show_elements(self, sender, args):
            queue('select', sender.Tag)

        def on_edit_group(self, sender, args):
            queue('edit_group', sender.Tag)

        def on_apply(self, sender, args):
            if not self.mappings:
                ui.alert(u"No mappings to apply.", title=TITLE)
                return
            queue('apply', dict(self.mappings))

        def after_apply(self, summary, details):
            """Called from the handler once the transaction committed. The cached
            scan is now stale (styles deleted, elements remapped), so reset."""
            self.mappings = {}
            self.checked  = set()
            self.rebuild_all()
            groupreport.show(TITLE, summary, details, doc.Title)


        def on_purge(self, sender, args):
            if not self.checked:
                ui.alert(u"Check the styles you want to delete first. Tick Unused only "
                         u"to see just the ones nothing uses.", title=TITLE)
                return

            # A style in a pending mapping is spoken for: deleting a target would
            # leave the mapping pointing at nothing, deleting a source would make
            # Apply all fail on it. Leave both to the merge.
            in_mapping = set(self.mappings.keys())
            for tgt in self.mappings.values():
                in_mapping.add(tgt.id_int)

            to_delete, in_use, mapped, builtin = [], [], [], []
            for sid in self.checked:
                info = styles_by_id.get(sid)
                if info is None:
                    continue
                if info.builtin:
                    builtin.append(info.name)
                elif sid in in_mapping:
                    mapped.append(info.name)
                elif info.total > 0:
                    in_use.append(info.name)
                else:
                    to_delete.append(info)

            notes = []
            if in_use:
                notes.append(u"{} checked style(s) are in use and will be left alone. "
                             u"To get rid of them, merge them into another style."
                             .format(len(in_use)))
            if mapped:
                notes.append(u"{} checked style(s) are part of a pending mapping and will "
                             u"be left alone.".format(len(mapped)))
            if builtin:
                notes.append(u"{} checked style(s) are Revit's own ({}) and cannot be "
                             u"deleted.".format(len(builtin), u", ".join(sorted(builtin))))

            if not to_delete:
                ui.alert(u"None of the checked styles can be deleted.\n\n" +
                         (u"\n\n".join(notes) or u"Rescan the model and try again."),
                         title=TITLE)
                return

            to_delete.sort(key=lambda s: s.name.lower())
            shown = [u"  \u2022 " + s.name for s in to_delete[:15]]
            if len(to_delete) > 15:
                shown.append(u"  and {} more".format(len(to_delete) - 15))
            # Only lines drawn in the project are counted. A style used solely by
            # the lines inside a loaded family (a detail component, say) reads as
            # unused, and deleting it may change how those lines look.
            msg = (u"Delete {} unused line style(s)?\n\n{}\n\nUsage counts the lines "
                   u"drawn in the project, not the lines inside loaded families: a style "
                   u"used only there may change how those lines look. Ctrl+Z undoes the delete."
                   ).format(len(to_delete), u"\n".join(shown))
            if notes:
                msg += u"\n\n" + u"\n\n".join(notes)
            if not ui.confirm(msg, title=TITLE, yes_text=u"Delete"):
                return
            queue('purge', [s.id_int for s in to_delete])

        def after_purge(self, deleted, now_used, failed):
            """Called from the handler after the delete. The scan was replaced, so
            point the pending mappings at the new StyleInfo objects instead of
            dropping them: a purge has no reason to cost the user their merge plan."""
            kept = {}
            for sid, tgt in self.mappings.items():
                if sid in styles_by_id and tgt.id_int in styles_by_id:
                    kept[sid] = styles_by_id[tgt.id_int]
            self.mappings = kept
            self.checked  = set()
            self.rebuild_all()

            msg = u"{} line style(s) deleted.".format(len(deleted))
            if now_used:
                msg += (u"\n\n{} style(s) were left because something started using them "
                        u"after the window opened:\n".format(len(now_used)) +
                        u"\n".join(u"  \u2022 " + n for n in sorted(now_used)))
            if failed:
                msg += (u"\n\n{} style(s) could not be deleted:\n".format(len(failed)) +
                        u"\n".join(u"  \u2022 {}  -  {}".format(n, e) for n, e in failed))
            ui.alert(msg, title=TITLE)

        def on_rescan(self, sender, args):
            queue('rescan', None)

        def after_rescan(self):
            """The scan was replaced under us, so pending mappings and checks point
            at StyleInfo objects that no longer exist. Drop them."""
            self.mappings = {}
            self.checked  = set()
            self.rebuild_all()
            self.set_note(u"Model rescanned")

        # ---------- pure UI events ----------
        def on_row_check(self, sender, args):
            sid = sender.Tag
            if sender.IsChecked:
                self.checked.add(sid)
            else:
                self.checked.discard(sid)
            self.sync_row_tints()
            self.update_status()

        def on_check_all(self, sender, args):
            for s in self._visible_sources():
                self.checked.add(s.id_int)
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
                ui.alert(u"Check at least one style in the left column first.",
                         title=TITLE)
                return
            tgt_item = self.lb_target.SelectedItem
            if tgt_item is None:
                ui.alert(u"Pick the style you want to keep in the middle column.",
                         title=TITLE)
                return
            target = styles_by_id[tgt_item.Tag]

            skipped_self  = []
            skipped_chain = []
            for sid in list(self.checked):
                s = styles_by_id[sid]
                if s.id_int == target.id_int:
                    skipped_self.append(s.name)
                    continue
                # A into B is invalid when B into C already exists, because B gets deleted.
                if target.id_int in self.mappings:
                    skipped_chain.append(s.name)
                    continue
                self.mappings[s.id_int] = target

            # A style that just became a source can no longer be someone else's target
            for src_id, tgt in list(self.mappings.items()):
                if tgt.id_int in self.mappings:
                    del self.mappings[src_id]
                    skipped_chain.append(styles_by_id[src_id].name)

            self.checked = set()
            self.rebuild_source()
            self.rebuild_pending()
            self.update_status()

            notes = []
            if skipped_self:
                notes.append(u"Skipped (same style as the target): " + u", ".join(skipped_self))
            if skipped_chain:
                notes.append(u"Skipped (the target is itself mapped into another style, so it "
                             u"will be deleted): " + u", ".join(sorted(set(skipped_chain))))
            if notes:
                ui.alert(u"\n\n".join(notes), title=TITLE)

        def on_unmap(self, sender, args):
            if not self.checked:
                ui.alert(u"Check the mapped styles you want to unmap.",
                         title=TITLE)
                return
            for sid in self.checked:
                if sid in self.mappings:
                    del self.mappings[sid]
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
        window, the handler and the whole style scan alive after closing."""
        try:
            handler.controller = None
            handler.action     = None
            handler.payload    = None
        except:
            pass


    tool = MergeTool()
    handler.controller = tool
    tool.win.Closed += on_window_closed
    tool.win.Show()     # modeless: Revit stays usable while the window is open
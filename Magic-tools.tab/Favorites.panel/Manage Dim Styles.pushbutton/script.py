# -*- coding: utf-8 -*-
__title__ = "Manage\nDim Styles"
__doc__ = "Lists every Dimension Type (linear, angular, radial, spot and the rest) with the settings you choose to compare, flags the ones that look the same, deletes the ones nothing uses and merges the ones you pick into the type you keep, always within the same kind of dimension. Dimensions and the project defaults move to that type; dimensions inside groups cannot be edited by the API, so the tool points you to those groups to fix them by hand."
__author__ = "slantis"

# Required for modeless windows. Without it pyRevit tears the engine down as soon
# as the script returns (which happens immediately, since Show() does not block)
# and its cleanup deletes every global, so the window's event handlers end up
# referencing names that no longer exist and silently do nothing.
__persistentengine__ = True

import traceback

# The WPF assemblies have to be referenced before System.Windows.* can be
# imported. slantisui does it too, but only once its own import runs.
import clr
clr.AddReference('PresentationFramework')
clr.AddReference('PresentationCore')
clr.AddReference('WindowsBase')

import System
import System.Collections.Generic
import System.Windows
import System.Windows.Controls as Controls
import System.Windows.Documents as Documents
import System.Windows.Media as Media
import System.Windows.Shapes as Shapes

from Autodesk.Revit import UI

from pyrevit import revit, DB, script
from collections import defaultdict

from slantisui import ui
import groupreport
import usage

with usage.tool_run(__file__) as run:


    doc    = revit.doc
    uidoc  = revit.uidoc

    TITLE = u"Manage Dim Styles"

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
    GROUP_ROW_CAP = 60          # group rows rendered per type

    # Kind of dimension, by DimensionStyleType name. A dimension only takes a type
    # of its own kind, so duplicates, targets and merges never cross these.
    # Arc length types read as Linear in the API, and Revit is fine with that.
    STYLE_LABELS = [
        ('Linear',                'Linear'),
        ('LinearFixed',           'Linear Fixed'),
        ('Angular',               'Angular'),
        ('Radial',                'Radial'),
        ('Diameter',              'Diameter'),
        ('ArcLength',             'Arc Length'),
        ('SpotElevation',         'Spot Elevation'),
        ('SpotCoordinate',        'Spot Coordinate'),
        ('SpotSlope',             'Spot Slope'),
        ('AlignmentStationLabel', 'Alignment Station Label'),
    ]
    STYLE_NAMES = dict(STYLE_LABELS)
    STYLE_ORDER = dict((k, i) for i, (k, _) in enumerate(STYLE_LABELS))

    # What the preview writes on the dimension line, per kind.
    SAMPLE_TEXT = {
        'Angular':        u"45\u00B0",
        'Radial':         u"R 2' - 6\"",
        'Diameter':       u"\u00D8 1' - 0\"",
        'SpotElevation':  u"EL 100' - 0\"",
        'SpotCoordinate': u"N 120' - 0\"",
        'SpotSlope':      u"2.00%",
    }
    SAMPLE_DEFAULT = u"12' - 6\""
    SPOT_STYLES    = ('SpotElevation', 'SpotCoordinate', 'SpotSlope', 'AlignmentStationLabel')

    # Project defaults (the type a new dimension of each kind starts with). Probed
    # by name: not every release has every member.
    DEFAULT_GROUPS = (
        'LinearDimensionType', 'AngularDimensionType', 'RadialDimensionType',
        'DiameterDimensionType', 'ArcLengthDimensionType', 'SpotElevationType',
        'SpotCoordinateType', 'SpotSlopeType',
    )

    # --------------------------------------------------
    # Version-safe ElementId integer
    # Revit 2026 removed ElementId.IntegerValue in favour of .Value
    # --------------------------------------------------
    def eid_int(element_id):
        try:
            return element_id.Value
        except AttributeError:
            return element_id.IntegerValue

    # --------------------------------------------------
    # Parameters
    #
    # Every type parameter that is not read-only can be compared. They all start
    # unchecked: what makes two types "the same" is the user's call, and nothing is
    # flagged as a duplicate until they tick something.
    # --------------------------------------------------
    SKIP_PARAMS = {
        'Type Id', 'Type Name', 'Family Name', 'Type Mark', 'Category',
        'Design Option', 'Assembly Code', 'Assembly Description',
        'OmniClass Number', 'OmniClass Title', 'Keynote', 'URL', 'Description',
        'Type Image', 'Model', 'Manufacturer', 'Cost',
    }

    # Display order for the usual suspects; anything else follows alphabetically.
    PARAM_ORDER = [
        'Text Font', 'Text Size', 'Width Factor', 'Bold', 'Italic', 'Underline',
        'Color', 'Line Weight', 'Tick Mark', 'Tick Mark Line Weight',
        'Text Background', 'Text Offset', 'Dimension Line Extension',
        'Witness Line Control', 'Witness Line Extension', 'Witness Line Gap to Element',
        'Dimension Prefix', 'Dimension Suffix',
    ]


    def _bip(param):
        try:
            return param.Definition.BuiltInParameter
        except:
            return None


    def color_rgb(value):
        """Revit stores text color as one integer, red in the low byte."""
        return (value & 0xFF, (value >> 8) & 0xFF, (value >> 16) & 0xFF)


    def read_param(param):
        """(key, display) for one parameter, or None when it has no value.

        The key is what gets compared, the display is what the user reads.
        Doubles are rounded so two sizes typed the same way compare equal."""
        if param is None or not param.HasValue:
            return None
        st = param.StorageType
        if st == DB.StorageType.String:
            val = param.AsString() or u""
            return (val, val if val else u"(empty)")
        if st == DB.StorageType.Integer:
            val = param.AsInteger()
            if _bip(param) == DB.BuiltInParameter.LINE_COLOR:
                return (val, u"RGB({},{},{})".format(*color_rgb(val)))
            shown = None
            try:
                shown = param.AsValueString()
            except:
                pass
            return (val, shown or unicode(val))
        if st == DB.StorageType.Double:
            val = round(param.AsDouble(), 6)
            shown = None
            try:
                shown = param.AsValueString()
            except:
                pass
            return (val, shown or u"{:g}".format(val))
        if st == DB.StorageType.ElementId:
            eid = param.AsElementId()
            shown = None
            try:
                shown = param.AsValueString()
            except:
                pass
            if not shown:
                el = doc.GetElement(eid)
                shown = revit.query.get_name(el) if el is not None else u"None"
            return (eid_int(eid), shown)
        return None


    # --------------------------------------------------
    # Type data
    # --------------------------------------------------
    def style_key(dt):
        """'Linear', 'SpotElevation'... The enum member's name, so a member an
        older release does not have never breaks the import."""
        try:
            return str(dt.StyleType)
        except:
            return 'Other'


    def is_internal(dt):
        """Revit keeps hidden dimension types with an EMPTY Type Name, which it
        shows under their family's name ("Linear Dimension Style", "Diameter
        Dimension Style"). They carry the invisible dimensions behind locked
        alignments and constraints (over a thousand in the Snowdon sample) and
        never show in the Type Selector, so they are not listed, not merged and
        never deleted."""
        try:
            p = dt.get_Parameter(DB.BuiltInParameter.SYMBOL_NAME_PARAM)
            return p is not None and not p.AsString()
        except:
            return False


    class TypeInfo(object):
        """Everything the UI needs about one dimension type."""
        def __init__(self, tt):
            self.tt          = tt
            self.id_int      = eid_int(tt.Id)
            self.name        = revit.query.get_name(tt)
            self.style       = style_key(tt)
            self.style_name  = STYLE_NAMES.get(self.style, self.style)
            self.props       = {}    # param name -> (key, display)
            self.color       = None  # (r, g, b) when the type has a color
            for p in tt.Parameters:
                pname = p.Definition.Name
                if pname in SKIP_PARAMS or p.IsReadOnly:
                    continue
                got = read_param(p)
                if got is None:
                    continue
                self.props[pname] = got
                if _bip(p) == DB.BuiltInParameter.LINE_COLOR:
                    self.color = color_rgb(got[0])
            self.font      = self._bip_str(DB.BuiltInParameter.TEXT_FONT)
            self.bold      = self._bip_int(DB.BuiltInParameter.TEXT_STYLE_BOLD) == 1
            self.italic    = self._bip_int(DB.BuiltInParameter.TEXT_STYLE_ITALIC) == 1
            self.underline = self._bip_int(DB.BuiltInParameter.TEXT_STYLE_UNDERLINE) == 1
            self.width     = self._bip_dbl(DB.BuiltInParameter.TEXT_WIDTH_SCALE) or 1.0

            self.defaults    = []    # ElementTypeGroup names this type is the default of
            self.free_ids    = []    # dimensions outside any group
            self.n_grouped   = 0
            self.group_ids   = []    # unique outermost group instances, scan order
            self._group_seen = set()
            self.by_group    = {}    # group_id_int -> [ElementId of dimensions inside it]
            self.grouped_ids = []
            self.multirefs   = []    # MultiReferenceAnnotationType ElementIds using it
            self.signature   = ()
            self.dup_count   = 0

        def _bip_str(self, bip):
            try:
                return self.tt.get_Parameter(bip).AsString()
            except:
                return None

        def _bip_int(self, bip):
            try:
                return self.tt.get_Parameter(bip).AsInteger()
            except:
                return 0

        def _bip_dbl(self, bip):
            try:
                return self.tt.get_Parameter(bip).AsDouble()
            except:
                return None

        def add_grouped(self, gid, el_id):
            key = eid_int(gid)
            if key not in self._group_seen:
                self._group_seen.add(key)
                self.group_ids.append(gid)
                self.by_group[key] = []
            self.by_group[key].append(el_id)
            self.grouped_ids.append(el_id)
            self.n_grouped += 1

        @property
        def is_default(self):
            return bool(self.defaults)

        @property
        def total(self):
            return len(self.free_ids) + self.n_grouped + len(self.multirefs)

        @property
        def unused(self):
            # A project default counts as a use: deleting it leaves the Dimension
            # tool pointing wherever Revit decides.
            return self.total == 0 and not self.is_default

        def usage_text(self):
            parts = []
            if self.free_ids:
                parts.append(u"{} dimension(s)".format(len(self.free_ids)))
            if self.multirefs:
                parts.append(u"{} multi-rebar annotation type(s)".format(len(self.multirefs)))
            if self.is_default:
                parts.append(u"project default")
            if parts:
                return u"   |   ".join(parts)
            return u"only inside groups" if self.n_grouped else u"unused"


    def _outermost(gid):
        """Grouped dimensions are attributed to their OUTERMOST group, since that
        is the group the user actually has to open."""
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


    def _default_groups():
        """[(name, ElementTypeGroup)] for the dimension defaults this release has."""
        out = []
        for name in DEFAULT_GROUPS:
            grp = getattr(DB.ElementTypeGroup, name, None)
            if grp is not None:
                out.append((name, grp))
        return out


    def _multiref_types():
        """MultiReferenceAnnotationType points at a dimension type too. Only in
        releases and models that have rebar annotations, hence the guard."""
        cls = getattr(DB, 'MultiReferenceAnnotationType', None)
        if cls is None:
            return []
        try:
            return list(DB.FilteredElementCollector(doc).OfClass(cls))
        except:
            return []


    def full_scan():
        """Read every dimension type, then one pass over dimensions.

        OfClass(Dimension) already returns the spot dimensions (SpotDimension
        derives from Dimension), so one collector covers every kind; collecting
        SpotDimension again would count each spot twice."""
        found = [TypeInfo(tt) for tt in
                 DB.FilteredElementCollector(doc).OfClass(DB.DimensionType)
                 if not is_internal(tt)]
        found.sort(key=lambda t: (STYLE_ORDER.get(t.style, 99), t.name.lower()))
        by_id = dict((t.id_int, t) for t in found)

        for name, grp in _default_groups():
            try:
                default_id = eid_int(doc.GetDefaultElementTypeId(grp))
                if default_id in by_id:
                    by_id[default_id].defaults.append(name)
            except:
                pass

        for dim in DB.FilteredElementCollector(doc).OfClass(DB.Dimension) \
                     .WhereElementIsNotElementType():
            try:
                info = by_id.get(eid_int(dim.GetTypeId()))
                if info is None:
                    continue
                gid = dim.GroupId
                if gid and gid != DB.ElementId.InvalidElementId:
                    info.add_grouped(_outermost(gid), dim.Id)
                else:
                    info.free_ids.append(dim.Id)
            except:
                pass

        for mra in _multiref_types():
            try:
                info = by_id.get(eid_int(mra.DimensionStyleId))
                if info is not None:
                    info.multirefs.append(mra.Id)
            except:
                pass
        return found, by_id

    def all_param_names(type_list):
        """Comparable parameters, the known ones first."""
        names = set()
        for t in type_list:
            names.update(t.props.keys())
        ordered = [n for n in PARAM_ORDER if n in names]
        ordered += sorted(n for n in names if n not in PARAM_ORDER)
        return ordered


    def mark_duplicates(type_list, compare):
        """Signature = the kind of dimension, then the values of the compared
        parameters, in order. Two types of the same kind that match on all of them
        are duplicates of each other; a linear and an angular type never are."""
        sig_map = defaultdict(list)
        for t in type_list:
            t.signature = (t.style,) + tuple(t.props.get(p, (None,))[0] for p in compare)
            sig_map[t.signature].append(t)
        for group in sig_map.values():
            for t in group:
                t.dup_count = len(group) - 1 if compare else 0


    types, types_by_id = full_scan()
    if not types:
        ui.alert(u"No Dimension Types found in this project.", title=TITLE)
        script.exit()

    PARAMS = all_param_names(types)
    # The color parameter's name in this Revit language, for the swatch in its chip.
    _color_p = types[0].tt.get_Parameter(DB.BuiltInParameter.LINE_COLOR)
    COLOR_NAME = _color_p.Definition.Name if _color_p is not None else None

    # --------------------------------------------------
    # External event plumbing
    #
    # The window is modeless so Revit stays usable while it is open. That means
    # button handlers run OUTSIDE a valid Revit API context, where transactions,
    # selection changes and PostCommand are all illegal. Everything that touches
    # Revit is therefore queued here and executed by Revit through an
    # ExternalEvent, which does run in a valid context.
    # --------------------------------------------------
    def live_counts():
        """{type id int: uses} for dimensions and multi-rebar annotation types, in
        one pass. Only reliable inside the external event.

        It is the last guard before doc.Delete(), which takes every dimension of
        the type with it. A reference it cannot read marks every type as used
        (key None), so nothing is deleted on a guess."""
        counts = defaultdict(int)
        for dim in DB.FilteredElementCollector(doc).OfClass(DB.Dimension) \
                     .WhereElementIsNotElementType():
            try:
                counts[eid_int(dim.GetTypeId())] += 1
            except Exception:
                counts[None] += 1
        for mra in _multiref_types():
            try:
                counts[eid_int(mra.DimensionStyleId)] += 1
            except Exception:
                counts[None] += 1
        return counts


    class RevitActionHandler(UI.IExternalEventHandler):
        def __init__(self):
            self.action     = None    # 'select' | 'edit_group' | 'apply' | 'purge' | 'rescan'
            self.payload    = None
            self.controller = None

        def GetName(self):
            return "Magic Tools - Manage Dim Styles"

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
            """The view a dimension lives in. ShowElements cannot find a
            view-specific element from an unrelated view."""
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
            # clears the selection.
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
                    return False

            ids = self._to_id_list(element_ids)
            uidoc.Selection.SetElementIds(ids)
            try:
                uidoc.ShowElements(ids)
            except Exception:
                # Still selected, so Edit Group can go on from here.
                ui.alert(u"Selected {} element(s), but Revit could not zoom to them.\n\n"
                         u"They may be hidden in the current view or filtered out by "
                         u"a view template.".format(len(element_ids)),
                         title=TITLE)
                return True

            if opened and self.controller is not None:
                try:
                    self.controller.set_note(u"Opened view: {}".format(opened))
                except:
                    pass
            return True

        def _edit_group(self, app, payload):
            """Select the dimensions, then post Revit's own Edit Group command.

            Group edit mode is not exposed in the Revit API, so posting the native
            command is the only way in. PostCommand acts on the current selection.
            """
            group_id, element_ids = payload
            if not self._select(element_ids):
                return
            try:
                uidoc.Selection.SetElementIds(self._to_id_list([group_id]))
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
                         u"(or double click the group) and change the dimension type there.",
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
            """Re-read the model. Has to run in here: a FilteredElementCollector
            called outside a valid API context hands back cached results."""
            global types, types_by_id
            types, types_by_id = full_scan()
            if self.controller is not None:
                self.controller.after_rescan()

        def _purge(self, type_ids):
            """Delete the given types, but only the ones still unused right now.

            doc.Delete() on a dimension type does not refuse when something uses it: it
            deletes every dimension of that type with it. So each type is judged
            again here, on fresh counts, right before it goes."""
            global types, types_by_id
            types, types_by_id = full_scan()
            counts = live_counts()

            spoken_for = set()
            if self.controller is not None:
                for src_id, tgt in self.controller.mappings.items():
                    spoken_for.add(src_id)
                    spoken_for.add(tgt.id_int)

            deleted  = []
            now_used = []
            failed   = []

            t = DB.Transaction(doc, "Delete Unused Dimension Types")
            t.Start()
            try:
                for tid in type_ids:
                    info = types_by_id.get(tid)
                    if info is None or tid in spoken_for:
                        continue
                    if not info.unused or counts[tid] + counts[None] > 0:
                        now_used.append(info.name)
                        continue
                    try:
                        doc.Delete(info.tt.Id)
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

            types, types_by_id = full_scan()
            if self.controller is not None:
                self.controller.after_purge(deleted, now_used, failed)

        def _move(self, el, target):
            """Dimension.DimensionType is the documented setter; ChangeTypeId is
            the fallback for a release that refuses it."""
            try:
                el.DimensionType = target.tt
            except Exception:
                el.ChangeTypeId(target.tt.Id)

        def _apply(self, mappings):
            global types, types_by_id
            dims_moved     = 0
            mra_moved      = 0
            defaults_moved = []
            deleted        = []
            kept_in_groups = []
            failed         = []

            # Dimensions inside groups are never touched: Revit blocks edits to
            # grouped elements outside group edit mode, and ungrouping and
            # regrouping breaks a group that has more than one instance (each one
            # would end up as its own group type). Worse, doc.Delete() on a type
            # still used inside a group deletes those dimensions. So a type
            # survives whenever it still has grouped usage.
            # The window is modeless: dimensions may have been placed since it
            # opened, so work from a fresh scan, not from the one on screen.
            types, types_by_id = full_scan()
            fresh = {}
            for src_id, target in mappings.items():
                src = types_by_id.get(src_id)
                tgt = types_by_id.get(target.id_int)
                if src is None or tgt is None:
                    failed.append((src.name if src is not None else target.name,
                                   u"skipped: it or its target is no longer in the project"))
                    continue
                if src.style != tgt.style:
                    failed.append((src.name, u"skipped: {} is a {} type and {} is {}".format(
                        src.name, src.style_name, tgt.name, tgt.style_name)))
                    continue
                fresh[src_id] = tgt
            mappings = fresh

            t = DB.Transaction(doc, "Merge Dimension Types")
            t.Start()
            try:
                for src_id, target in mappings.items():
                    src = types_by_id[src_id]
                    for el_id in src.free_ids:
                        try:
                            el = doc.GetElement(el_id)
                            if el is None:
                                continue
                            gid = el.GroupId
                            if gid and gid != DB.ElementId.InvalidElementId:
                                continue
                            self._move(el, target)
                            dims_moved += 1
                        except:
                            pass
                    for mra_id in src.multirefs:
                        try:
                            mra = doc.GetElement(mra_id)
                            if mra is not None and eid_int(mra.DimensionStyleId) == src.id_int:
                                mra.DimensionStyleId = target.tt.Id
                                mra_moved += 1
                        except:
                            pass
                    for name in src.defaults:
                        try:
                            doc.SetDefaultElementTypeId(getattr(DB.ElementTypeGroup, name),
                                                        target.tt.Id)
                            defaults_moved.append(target.name)
                        except:
                            pass

                defaults_now = set()
                for name, grp in _default_groups():
                    try:
                        defaults_now.add(eid_int(doc.GetDefaultElementTypeId(grp)))
                    except:
                        pass

                counts = live_counts()
                for src_id, target in mappings.items():
                    src = types_by_id[src_id]
                    if src.n_grouped > 0:
                        kept_in_groups.append((src, target.name))
                        continue
                    if src_id in defaults_now:
                        failed.append((src.name, u"kept: Revit would not move the project "
                                                 u"default away from it"))
                        continue
                    left = counts[src_id] + counts[None]
                    if left > 0:
                        # Something refused the change (a workshared element owned
                        # by someone else, say): the type stays, and says why.
                        failed.append((src.name, u"kept: {} element(s) could not be moved "
                                                 u"to {}".format(left, target.name)))
                        continue
                    try:
                        doc.Delete(src.tt.Id)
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
                ui.alert(u"Revit did not commit the merge, so nothing changed.", title=TITLE)
                types, types_by_id = full_scan()
                if self.controller is not None:
                    self.controller.after_rescan()
                return

            details = report(kept_in_groups, failed)

            summary = u"{} dimension(s) moved\n{} type(s) deleted".format(
                dims_moved, len(deleted))
            if mra_moved:
                summary += u"\n{} multi-rebar annotation type(s) moved".format(mra_moved)
            for name in sorted(set(defaults_moved)):
                summary += u"\nProject default is now {}".format(name)
            if kept_in_groups:
                summary += u"\n{} type(s) kept (still used inside groups)".format(len(kept_in_groups))
            skipped = [f for f in failed if f[1].startswith(u"skipped")]
            if skipped:
                summary += u"\n{} mapping(s) skipped".format(len(skipped))
            if len(failed) > len(skipped):
                summary += u"\n{} type(s) could not be deleted".format(len(failed) - len(skipped))

            # Still inside the external event, so the collector is reliable here.
            types, types_by_id = full_scan()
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
        request = external_event.Raise()
        if request not in (UI.ExternalEventRequest.Accepted, UI.ExternalEventRequest.Pending):
            # Denied or TimedOut: Execute will never run to clear the slot.
            handler.action  = None
            handler.payload = None
            ui.alert(u"Revit did not accept the request ({}). Try again in a moment."
                     .format(request), title=TITLE)

    # --------------------------------------------------
    # Report
    #
    # Plain text for the /slantis report dialog, not the pyRevit output window. The
    # grouped block is shared with the other Manage tools (lib/groupreport.py).
    # --------------------------------------------------
    def report(kept_in_groups, failed):
        """Lines that need the user's attention, empty when the run was clean."""
        return (groupreport.kept_lines(doc, kept_in_groups, u"dimension(s)") +
                groupreport.failed_lines(failed, u"type(s)"))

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
               Text="Tick on the left the settings that make two types the same: nothing is compared until you do, and only types of the same kind (linear, angular, spot...) can match. Purge: tick Unused only, check the types to remove and press Delete unused.   Merge: check the types you want to get rid of, pick the type to keep on the right and press Map types. Repeat as needed, then Apply all. Revit stays usable while this window is open."/>

    <Grid Grid.Row="1">
      <Grid.ColumnDefinitions>
        <ColumnDefinition Width="200"/>
        <ColumnDefinition Width="*"/>
        <ColumnDefinition Width="310"/>
        <ColumnDefinition Width="250"/>
      </Grid.ColumnDefinitions>

      <Grid Grid.Column="0" Margin="0,0,14,0">
        <Grid.RowDefinitions>
          <RowDefinition Height="Auto"/>
          <RowDefinition Height="*"/>
          <RowDefinition Height="Auto"/>
        </Grid.RowDefinitions>
        <TextBlock Grid.Row="0" Text="COMPARE BY" Style="{StaticResource SectionHead}"/>
        <Border Grid.Row="1" CornerRadius="8" Background="__WIN_BG__"
                BorderBrush="__CARD_BD__" BorderThickness="1" ClipToBounds="True">
          <ScrollViewer VerticalScrollBarVisibility="Auto">
            <StackPanel x:Name="sp_params" Margin="10,8,10,8"/>
          </ScrollViewer>
        </Border>
        <StackPanel Grid.Row="2" Orientation="Horizontal" Margin="0,8,0,0">
          <Button x:Name="btn_params_all" Content="All"
                  Style="{StaticResource BtnGhost}" Margin="0,0,8,0"/>
          <Button x:Name="btn_params_reset" Content="None"
                  Style="{StaticResource BtnGhost}"
                  ToolTip="Uncheck every setting"/>
        </StackPanel>
      </Grid>

      <Grid Grid.Column="1" Margin="0,0,14,0">
        <Grid.RowDefinitions>
          <RowDefinition Height="Auto"/>
          <RowDefinition Height="Auto"/>
          <RowDefinition Height="*"/>
          <RowDefinition Height="Auto"/>
        </Grid.RowDefinitions>
        <Grid Grid.Row="0">
          <TextBlock Text="ALL DIMENSION TYPES" Style="{StaticResource SectionHead}"/>
          <TextBlock x:Name="tb_src_count" HorizontalAlignment="Right"
                     Style="{StaticResource SectionHead}"/>
        </Grid>
        <Grid Grid.Row="1" Margin="0,0,0,8">
          <Grid.ColumnDefinitions>
            <ColumnDefinition Width="*"/>
            <ColumnDefinition Width="Auto"/>
            <ColumnDefinition Width="Auto"/>
            <ColumnDefinition Width="Auto"/>
          </Grid.ColumnDefinitions>
          <TextBox x:Name="tb_search_src" Grid.Column="0" Height="34"
                   ToolTip="Type to filter by name"/>
          <ComboBox x:Name="cmb_style" Grid.Column="1" Width="150" Height="34"
                    Margin="12,0,0,0" ToolTip="Show only one kind of dimension"/>
          <CheckBox x:Name="cb_dupes_only" Grid.Column="2" Margin="12,0,0,0"
                    VerticalAlignment="Center" Content="Duplicates only"
                    ToolTip="Show only the types that match another one on every setting checked on the left, grouped together"/>
          <CheckBox x:Name="cb_unused_only" Grid.Column="3" Margin="12,0,0,0"
                    VerticalAlignment="Center" Content="Unused only"
                    ToolTip="Show only the types no dimension uses and that are not a project default"/>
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
                  ToolTip="Delete the checked types that nothing uses. Types in use are left alone."/>
          <Button x:Name="btn_rescan" Content="Rescan model"
                  Style="{StaticResource BtnGhost}"/>
        </StackPanel>
      </Grid>

      <Grid Grid.Column="2" Margin="0,0,14,0">
        <Grid.RowDefinitions>
          <RowDefinition Height="Auto"/>
          <RowDefinition Height="Auto"/>
          <RowDefinition Height="*"/>
          <RowDefinition Height="Auto"/>
        </Grid.RowDefinitions>
        <TextBlock Grid.Row="0" Text="TYPE TO KEEP (TARGET)" Style="{StaticResource SectionHead}"/>
        <Grid Grid.Row="1" Margin="0,0,0,8">
          <Grid.ColumnDefinitions>
            <ColumnDefinition Width="*"/>
            <ColumnDefinition Width="Auto"/>
          </Grid.ColumnDefinitions>
          <TextBox x:Name="tb_search_tgt" Grid.Column="0" Height="34"
                   ToolTip="Type to filter by name"/>
          <CheckBox x:Name="cb_diff_only" Grid.Column="1" Margin="12,0,0,0"
                    VerticalAlignment="Center" Content="Differences only"
                    ToolTip="Show only the settings that differ from the type checked in the middle column (the orange ones)"/>
        </Grid>
        <Border Grid.Row="2" CornerRadius="8" Background="__WIN_BG__"
                BorderBrush="__CARD_BD__" BorderThickness="1" ClipToBounds="True">
          <ListBox x:Name="lb_target" SelectionMode="Single"
                   Background="Transparent" BorderThickness="0"
                   ScrollViewer.HorizontalScrollBarVisibility="Disabled"
                   ScrollViewer.CanContentScroll="False"/>
        </Border>
        <Button x:Name="btn_map" Grid.Row="3" Content="Map types" Margin="0,8,0,0"
                Style="{StaticResource BtnPrimary}"/>
      </Grid>

      <Grid Grid.Column="3">
        <Grid.RowDefinitions>
          <RowDefinition Height="Auto"/>
          <RowDefinition Height="*"/>
          <RowDefinition Height="Auto"/>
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
        <StackPanel Grid.Row="2" Orientation="Horizontal" Margin="0,8,0,0">
          <Button x:Name="btn_unmap" Content="Unmap checked"
                  Style="{StaticResource BtnGhost}" Margin="0,0,8,0"/>
          <Button x:Name="btn_clear" Content="Clear all"
                  Style="{StaticResource BtnGhost}"/>
        </StackPanel>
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
        """A tool never writes a colour: it reads the lib's tokens."""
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
                subtitle = u"Compare dimension types by the settings you pick, delete the unused ones, merge the duplicates into the one you keep",
                body     = BODY,
                footer   = FOOTER,
                width    = 1440,
                height   = 760,
                context  = doc.Title)

            f = self.win.FindName
            self.sp_params        = f("sp_params")
            self.btn_params_all   = f("btn_params_all")
            self.btn_params_reset = f("btn_params_reset")
            self.tb_search_src    = f("tb_search_src")
            self.tb_src_count     = f("tb_src_count")
            self.cmb_style        = f("cmb_style")
            self.cb_dupes_only    = f("cb_dupes_only")
            self.cb_unused_only   = f("cb_unused_only")
            self.lb_source        = f("lb_source")
            self.btn_check_all    = f("btn_check_all")
            self.btn_check_none   = f("btn_check_none")
            self.btn_purge        = f("btn_purge")
            self.btn_rescan       = f("btn_rescan")
            self.tb_search_tgt    = f("tb_search_tgt")
            self.cb_diff_only     = f("cb_diff_only")
            self.lb_target        = f("lb_target")
            self.btn_map          = f("btn_map")
            self.btn_unmap        = f("btn_unmap")
            self.btn_clear        = f("btn_clear")
            self.tb_pending_hdr   = f("tb_pending_hdr")
            self.lb_pending       = f("lb_pending")
            self.tb_status        = f("tb_status")
            self.btn_close        = f("btn_close")
            self.btn_apply        = f("btn_apply")

            self.ghost_style = self.win.FindResource("BtnGhost")

            self.compare   = []
            self.mappings  = {}      # source_id_int -> target TypeInfo
            self.checked   = set()   # source_id_int currently checked
            self._src_rows = {}
            self._tgt_rows = {}
            self._param_cbs = {}
            self._style_keys = [None]   # combo index -> style key, None = all kinds
            self._styles_busy = False

            self.btn_params_all.Click   += self.on_params_all
            self.btn_params_reset.Click += self.on_params_reset
            self.tb_search_src.TextChanged   += self.on_search_src
            self.tb_search_tgt.TextChanged   += self.on_search_tgt
            self.cb_diff_only.Checked        += self.on_search_tgt
            self.cb_diff_only.Unchecked      += self.on_search_tgt
            self.cb_dupes_only.Checked       += self.on_search_src
            self.cb_dupes_only.Unchecked     += self.on_search_src
            self.cb_unused_only.Checked      += self.on_search_src
            self.cb_unused_only.Unchecked    += self.on_search_src
            self.cmb_style.SelectionChanged  += self.on_style_filter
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

            self.build_params()
            mark_duplicates(types, self.compare)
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

        def _dup_badge(self, count, faded=False):
            """Semantic, not decoration: it warns that other types look identical
            on the compared settings. Reads STATUS_WARN from the lib."""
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
            badge.ToolTip = u"Other type(s) match this one on every setting checked on the left"
            return badge

        def _sample(self, info, faded=False):
            """A small dimension drawn with the type's own font, color, bold,
            italic, underline and width factor: the value over a dimension line
            with its two witness lines and ticks. Spots get the value alone. The
            color comes from the Revit type, not from the theme, so no palette
            token applies here."""
            if info.color is not None:
                r, g, b = info.color
                ink = Media.SolidColorBrush(Media.Color.FromRgb(r, g, b))
            else:
                ink = brush(ui.TEXT)

            tb = Controls.TextBlock()
            tb.Text       = SAMPLE_TEXT.get(info.style, SAMPLE_DEFAULT)
            tb.FontSize   = 13
            tb.Foreground = ink
            tb.HorizontalAlignment = System.Windows.HorizontalAlignment.Center
            if info.font:
                tb.FontFamily = Media.FontFamily(info.font)
            if info.bold:
                tb.FontWeight = System.Windows.FontWeights.Bold
            if info.italic:
                tb.FontStyle = System.Windows.FontStyles.Italic
            if info.underline:
                tb.TextDecorations = System.Windows.TextDecorations.Underline
            if info.width and abs(info.width - 1.0) > 0.001:
                tb.LayoutTransform = Media.ScaleTransform(max(0.2, min(info.width, 3.0)), 1.0)

            drawing = Controls.StackPanel()
            drawing.Children.Add(tb)
            if info.style not in SPOT_STYLES:
                drawing.Children.Add(self._dim_line(ink))

            # On the dark theme a black type would vanish into the row, so the
            # sample sits on a patch of paper there: the sheet the dimension prints on.
            paper = Controls.Border()
            paper.Child   = drawing
            paper.Margin  = System.Windows.Thickness(0, 2, 0, 2)
            paper.HorizontalAlignment = System.Windows.HorizontalAlignment.Left
            if ui.THEME == "dark":
                paper.Background   = Media.Brushes.White
                paper.CornerRadius = System.Windows.CornerRadius(3)
                paper.Padding      = System.Windows.Thickness(6, 1, 6, 1)
            if faded:
                paper.Opacity = 0.35
            return paper

        def _dim_line(self, ink, width=150):
            """Dimension line, witness lines and diagonal ticks, in the type's ink."""
            canvas = Controls.Canvas()
            canvas.Width  = width
            canvas.Height = 12
            canvas.HorizontalAlignment = System.Windows.HorizontalAlignment.Center

            def seg(x1, y1, x2, y2, thick=1.0):
                ln = Shapes.Line()
                ln.X1, ln.Y1, ln.X2, ln.Y2 = x1, y1, x2, y2
                ln.Stroke          = ink
                ln.StrokeThickness = thick
                canvas.Children.Add(ln)

            mid = 4
            seg(0, mid, width, mid)                       # dimension line
            for x in (4, width - 4):
                seg(x, 0, x, 12)                          # witness line
                seg(x - 3, mid + 3, x + 3, mid - 3, 1.6)  # tick
            return canvas
        def _chip(self, pname, info, differs=False, faded=False):
            """One compared setting: dim name, value in full text colour. The
            value turns STATUS_WARN in the target column when it differs from the
            types being merged, so a merge that changes the look is visible."""
            key, shown = info.props.get(pname, (None, u"-"))
            chip = Controls.Border()
            chip.BorderBrush     = brush(ui.STATUS_WARN if differs else ui.CARD_BD)
            chip.BorderThickness = System.Windows.Thickness(1)
            chip.CornerRadius    = System.Windows.CornerRadius(4)
            chip.Padding         = System.Windows.Thickness(6, 1, 6, 1)
            chip.Margin          = System.Windows.Thickness(0, 3, 6, 0)

            row = Controls.StackPanel()
            row.Orientation = Controls.Orientation.Horizontal
            if pname == COLOR_NAME and info.color is not None:
                # The swatch paints the Revit color itself, not a theme token.
                r, g, b = info.color
                sw = Shapes.Rectangle()
                sw.Width, sw.Height = 9, 9
                sw.Fill   = Media.SolidColorBrush(Media.Color.FromRgb(r, g, b))
                sw.Stroke = brush(ui.CARD_BD)
                sw.Margin = System.Windows.Thickness(0, 0, 5, 0)
                sw.VerticalAlignment = System.Windows.VerticalAlignment.Center
                row.Children.Add(sw)

            tb = Controls.TextBlock()
            tb.FontSize = 10.5
            name_run = Documents.Run(pname + u"  ")
            name_run.Foreground = brush(ui.TEXT_MUTED)
            val_run = Documents.Run(shown)
            val_run.Foreground = brush(ui.STATUS_WARN if differs else ui.TEXT_DIM)
            tb.Inlines.Add(name_run)
            tb.Inlines.Add(val_run)
            row.Children.Add(tb)

            chip.Child = row
            if faded:
                chip.Opacity = 0.45
            return chip

        def _chips(self, info, reference=None, faded=False, only_diff=False):
            """only_diff drops the grey chips and keeps the orange ones: with
            dozens of settings ticked, the differences are what matters."""
            wrap = Controls.WrapPanel()
            for pname in self.compare:
                differs = False
                if reference is not None:
                    differs = (info.props.get(pname, (None,))[0] !=
                               reference.props.get(pname, (None,))[0])
                if only_diff and reference is not None and not differs:
                    continue
                wrap.Children.Add(self._chip(pname, info, differs, faded))
            return wrap

        def _view_name(self, el_id):
            view = handler._owner_view(el_id)
            return view.Name if view is not None else u""

        def _group_expander(self, info):
            """Header only. Rows are built on first expand: a type can sit in
            hundreds of groups and building them all up front is slow."""
            exp = Controls.Expander()
            exp.Loaded += no_focus_box
            exp.Margin     = System.Windows.Thickness(0, 3, 0, 0)
            exp.Foreground = brush(ui.TEXT_DIM)
            exp.FontSize   = 10
            exp.Header     = u"{} dimension(s) inside {} group instance(s)".format(
                info.n_grouped, len(info.group_ids))
            exp.ToolTip    = (u"Revit blocks edits to grouped elements outside group edit mode. "
                              u"Expand to open each group and change the type there.")
            exp.Tag        = info.id_int
            exp.Expanded  += self.on_group_expanded
            return exp

        def on_group_expanded(self, sender, args):
            if sender.Content is not None:
                return
            info = types_by_id.get(sender.Tag)
            if info is None:
                return

            inner = Controls.StackPanel()
            inner.Margin = System.Windows.Thickness(12, 4, 0, 4)

            for gid in info.group_ids[:GROUP_ROW_CAP]:
                key    = eid_int(gid)
                el_ids = info.by_group.get(key, [])

                gname = u""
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
                grow.Children.Add(self._mini_button(
                    MAGNIFIER,
                    u"Select the {} dimension(s) of this type inside this group".format(len(el_ids)),
                    list(el_ids),
                    self.on_show_elements,
                    glyph=True))

                glabel = u"group {}".format(key)
                if gname:
                    glabel += u"  ({})".format(gname)
                glabel += u"   -   {} dimension(s)".format(len(el_ids))
                vname = self._view_name(el_ids[0]) if el_ids else u""
                if vname:
                    glabel += u"   -   view: {}".format(vname)
                gtxt = self._label(glabel, 10, ui.TEXT)
                gtxt.VerticalAlignment = System.Windows.VerticalAlignment.Center
                grow.Children.Add(gtxt)
                inner.Children.Add(grow)

            hidden = len(info.group_ids) - min(len(info.group_ids), GROUP_ROW_CAP)
            if hidden > 0:
                note = self._label(u"and {} more group instance(s).".format(hidden),
                                   10, ui.TEXT_HIDDEN)
                note.Margin = System.Windows.Thickness(0, 4, 0, 0)
                inner.Children.Add(note)

            sender.Content = inner

        def _kind(self, info, color):
            """The kind of dimension, next to the name: it decides what the type
            can merge with."""
            return self._label(u"   {}".format(info.style_name), 10.5, color)

        def _cluster_header(self, index, count, style_name):
            """Divider between duplicate clusters when Duplicates only is on."""
            item = Controls.ListBoxItem()
            item.Focusable        = False
            item.IsHitTestVisible = False
            item.Padding          = System.Windows.Thickness(8, 6, 8, 6)
            # Shaded and dark, so it reads as the head of the rows below it and
            # not as one more faint line between them.
            item.Background       = brush(ui.CARD_BD)
            label = self._label(
                u"SAME SETTINGS  {}   |   {}   |   {} types".format(
                    index, style_name.upper(), count), 10.5, ui.TEXT)
            label.FontWeight = System.Windows.FontWeights.SemiBold
            item.Content = label
            return item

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
            name_row.Children.Add(self._kind(info, ui.TEXT_HIDDEN if is_mapped else ui.TEXT_MUTED))
            if is_mapped:
                name_row.Children.Add(
                    self._label(u"   \u2192   {}".format(self.mappings[info.id_int].name),
                                11.5, ui.ACCENT, italic=True))
            stack.Children.Add(name_row)

            stack.Children.Add(self._sample(info, faded=is_mapped))
            stack.Children.Add(self._chips(info, faded=is_mapped))

            if info.free_ids or info.multirefs or info.is_default or not info.n_grouped:
                usage = self._label(info.usage_text(), 10.5, meta_clr)
                usage.Margin = System.Windows.Thickness(0, 4, 0, 0)
                stack.Children.Add(usage)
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

        def _make_target_row(self, info, reference, matches):
            item = Controls.ListBoxItem()
            item.Tag     = info.id_int
            item.Padding = System.Windows.Thickness(10, 6, 10, 6)

            stack = Controls.StackPanel()
            name_row = Controls.StackPanel()
            name_row.Orientation = Controls.Orientation.Horizontal
            name_row.Children.Add(self._label(info.name, 13, ui.TEXT))
            name_row.Children.Add(self._kind(info, ui.TEXT_MUTED))
            if matches:
                name_row.Children.Add(self._label(u"   same settings", 10.5, ui.ACCENT))
            stack.Children.Add(name_row)
            stack.Children.Add(self._sample(info))
            only_diff = bool(self.cb_diff_only.IsChecked)
            chips = self._chips(info, reference=reference, only_diff=only_diff)
            if only_diff and reference is not None and chips.Children.Count == 0:
                if self.compare and not matches:
                    # Same as the reference, though not as every checked type.
                    note = self._label(u"same settings as {}".format(reference.name),
                                       10.5, ui.TEXT_MUTED)
                    note.Margin = System.Windows.Thickness(0, 3, 0, 0)
                    stack.Children.Add(note)
            else:
                stack.Children.Add(chips)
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

        # ---------- compare-by list ----------
        def build_params(self):
            self._param_cbs = {}
            self.sp_params.Children.Clear()
            for pname in PARAMS:
                cb = Controls.CheckBox()
                cb.Content   = pname
                cb.Tag       = pname
                cb.IsChecked = pname in self.compare
                cb.Margin    = System.Windows.Thickness(0, 3, 0, 3)
                cb.Checked   += self.on_param_check
                cb.Unchecked += self.on_param_check
                self._param_cbs[pname] = cb
                self.sp_params.Children.Add(cb)

        def _set_compare(self, names):
            self.compare = [p for p in PARAMS if p in names]
            mark_duplicates(types, self.compare)
            self.rebuild_source()
            self.rebuild_target()
            self.update_status()

        def on_param_check(self, sender, args):
            names = set(p for p, cb in self._param_cbs.items() if cb.IsChecked)
            self._set_compare(names)

        def _tick_params(self, names):
            # Untie the handler while ticking, or every box would rebuild the lists.
            for pname, cb in self._param_cbs.items():
                cb.Checked   -= self.on_param_check
                cb.Unchecked -= self.on_param_check
                cb.IsChecked = pname in names
                cb.Checked   += self.on_param_check
                cb.Unchecked += self.on_param_check
            self._set_compare(names)

        def on_params_all(self, sender, args):
            self._tick_params(set(PARAMS))

        def on_params_reset(self, sender, args):
            self._tick_params(set())

        # ---------- rebuilds ----------
        def _filter(self, text, dupes_only=False, unused_only=False, style=None):
            text = (text or u"").strip().lower()
            out = []
            for t in types:
                if style is not None and t.style != style:
                    continue
                if dupes_only and t.dup_count == 0:
                    continue
                if unused_only and not t.unused:
                    continue
                if text and text not in t.name.lower():
                    continue
                out.append(t)
            return out

        def _visible_sources(self):
            return self._filter(self.tb_search_src.Text,
                                bool(self.cb_dupes_only.IsChecked),
                                bool(self.cb_unused_only.IsChecked),
                                self._style_filter())

        def _style_filter(self):
            idx = self.cmb_style.SelectedIndex
            if 0 < idx < len(self._style_keys):
                return self._style_keys[idx]
            return None

        def build_styles(self):
            """The kind filter lists only the kinds this model has, each with its
            count. Rebuilt after every scan; the chosen kind survives if it is
            still there."""
            keep = self._style_filter()
            counts = defaultdict(int)
            for t in types:
                counts[t.style] += 1
            keys = sorted(counts.keys(), key=lambda k: (STYLE_ORDER.get(k, 99), k))
            self._styles_busy = True
            try:
                self.cmb_style.Items.Clear()
                self.cmb_style.Items.Add(u"All kinds ({})".format(len(types)))
                for k in keys:
                    self.cmb_style.Items.Add(u"{} ({})".format(STYLE_NAMES.get(k, k), counts[k]))
                self._style_keys = [None] + keys
                self.cmb_style.SelectedIndex = (self._style_keys.index(keep)
                                                if keep in self._style_keys else 0)
            finally:
                self._styles_busy = False

        def on_style_filter(self, sender, args):
            if not self._styles_busy:
                self.rebuild_source()
                self.update_status()

        def rebuild_all(self):
            self.build_styles()
            self.rebuild_source()
            self.rebuild_target()
            self.rebuild_pending()
            self.update_status()

        def rebuild_source(self):
            self._src_rows = {}
            self.lb_source.Items.Clear()
            shown = self._visible_sources()
            if self.cb_dupes_only.IsChecked:
                # Clusters of identical types together, biggest first, so each
                # merge decision sits on one screen.
                clusters = defaultdict(list)
                for t in shown:
                    clusters[t.signature].append(t)
                ordered = sorted(clusters.values(),
                                 key=lambda g: (-len(g), g[0].name.lower()))
                for idx, group in enumerate(ordered, 1):
                    self.lb_source.Items.Add(
                        self._cluster_header(idx, len(group), group[0].style_name))
                    for t in group:
                        self._add_source_row(t)
            else:
                for t in shown:
                    self._add_source_row(t)
            self.sync_row_tints()
            self.update_count(len(shown))

        def update_count(self, n_shown):
            """Total when nothing filters the list, Showing X/Y as soon as the
            search box or a checkbox does. Compare by only narrows the list
            through Duplicates only, which already counts as a filter."""
            filtered = (bool((self.tb_search_src.Text or u"").strip()) or
                        self._style_filter() is not None or
                        bool(self.cb_dupes_only.IsChecked) or
                        bool(self.cb_unused_only.IsChecked))
            if filtered:
                self.tb_src_count.Text = u"SHOWING: {}/{}".format(n_shown, len(types))
            else:
                self.tb_src_count.Text = u"TOTAL: {}".format(len(types))

        def _add_source_row(self, info):
            row = self._make_source_row(info)
            self._src_rows[info.id_int] = row
            self.lb_source.Items.Add(row)

        def _reference(self):
            """The first checked type, which the target column compares against."""
            for t in types:
                if t.id_int in self.checked:
                    return t
            return None

        def rebuild_target(self):
            """Only types of the same kind as the checked ones: a linear dimension
            cannot take an angular type. Those that match come first and say so,
            they are the safe targets. The rest follow by name."""
            selected_id = None
            if self.lb_target.SelectedItem is not None:
                selected_id = self.lb_target.SelectedItem.Tag

            reference = self._reference()
            # With nothing ticked under Compare by every signature is just the
            # kind, so everything would "match": no settings, no same settings.
            sigs = set()
            if self.compare:
                for sid in self.checked:
                    info = types_by_id.get(sid)
                    if info is not None:
                        sigs.add(info.signature)

            pool = self._filter(self.tb_search_tgt.Text,
                                style=reference.style if reference is not None else None)
            pool = [t for t in pool if t.id_int not in self.checked]
            if sigs:
                pool.sort(key=lambda t: (t.signature not in sigs, t.name.lower()))

            self._tgt_rows = {}
            self.lb_target.Items.Clear()
            for t in pool:
                row = self._make_target_row(t, reference, bool(sigs) and t.signature in sigs)
                self._tgt_rows[t.id_int] = row
                self.lb_target.Items.Add(row)
                if t.id_int == selected_id:
                    self.lb_target.SelectedItem = row

        def rebuild_pending(self):
            self.lb_pending.Items.Clear()
            for src_id in sorted(self.mappings.keys(),
                                 key=lambda i: types_by_id[i].name.lower()):
                self.lb_pending.Items.Add(
                    self._make_pending_row(types_by_id[src_id], self.mappings[src_id]))
            self.tb_pending_hdr.Text = u"PENDING MAPPINGS ({})".format(len(self.mappings))

        def sync_row_tints(self):
            """Selection tint for checked rows, the fainter hover tint for rows that
            duplicate a checked one. Both come from the lib so they follow ACCENT."""
            sigs = set()
            for sid in self.checked:
                info = types_by_id.get(sid)
                if info is not None and info.dup_count > 0:
                    sigs.add(info.signature)

            for sid, row in self._src_rows.items():
                info = types_by_id[sid]
                if sid in self.checked:
                    row.Background = brush(ui.ROW_SEL)
                elif sigs and info.signature in sigs:
                    row.Background = brush(ui.ROW_HOVER)
                else:
                    row.Background = Media.Brushes.Transparent

        def _status_text(self):
            unused = len([t for t in types if t.unused])
            dupes  = len([t for t in types if t.dup_count > 0])
            return (u"{} type(s)   |   {} unused   |   {} with duplicates   |   "
                    u"{} checked   |   {} mapping(s) pending").format(
                len(types), unused, dupes, len(self.checked), len(self.mappings))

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
            """Called from the handler once the transaction committed."""
            self.mappings = {}
            self.checked  = set()
            mark_duplicates(types, self.compare)
            self.rebuild_all()
            groupreport.show(TITLE, summary, details, doc.Title)

        def on_purge(self, sender, args):
            if not self.checked:
                ui.alert(u"Check the types you want to delete first. Tick Unused only "
                         u"to see just the ones nothing uses.", title=TITLE)
                return

            # A type in a pending mapping is spoken for: leave it to the merge.
            in_mapping = set(self.mappings.keys())
            for tgt in self.mappings.values():
                in_mapping.add(tgt.id_int)

            to_delete, in_use, mapped = [], [], []
            for sid in self.checked:
                info = types_by_id.get(sid)
                if info is None:
                    continue
                if sid in in_mapping:
                    mapped.append(info.name)
                elif not info.unused:
                    in_use.append(info.name)
                else:
                    to_delete.append(info)

            notes = []
            if in_use:
                notes.append(u"{} checked type(s) are in use (dimensions or a project "
                             u"default) and will be left alone. To get rid of them, merge them "
                             u"into another type.".format(len(in_use)))
            if mapped:
                notes.append(u"{} checked type(s) are part of a pending mapping and will "
                             u"be left alone.".format(len(mapped)))

            # Every kind keeps at least one type, or the next dimension of that
            # kind has nothing to start from. Kinds with a project default are
            # already safe (the default is never unused); the rest are not.
            per_style = defaultdict(int)
            for t in types:
                per_style[t.style] += 1
            going = defaultdict(list)
            for t in to_delete:
                going[t.style].append(t)
            last_one = []
            for style, lst in going.items():
                if len(lst) >= per_style[style]:
                    lst.sort(key=lambda t: t.name.lower())
                    last_one.append(lst[0])
            if last_one:
                to_delete = [t for t in to_delete if t not in last_one]
                notes.append(u"Kept {} so every kind of dimension still has a type.".format(
                    u", ".join(t.name for t in last_one)))

            if not to_delete:
                ui.alert(u"None of the checked types can be deleted.\n\n" +
                         (u"\n\n".join(notes) or u"Rescan the model and try again."),
                         title=TITLE)
                return

            to_delete.sort(key=lambda t: t.name.lower())
            shown = [u"  \u2022 " + t.name for t in to_delete[:15]]
            if len(to_delete) > 15:
                shown.append(u"  and {} more".format(len(to_delete) - 15))
            msg = (u"Delete {} unused dimension type(s)?\n\n{}\n\nCtrl+Z undoes the delete."
                   ).format(len(to_delete), u"\n".join(shown))
            if notes:
                msg += u"\n\n" + u"\n\n".join(notes)
            if not ui.confirm(msg, title=TITLE, yes_text=u"Delete"):
                return
            queue('purge', [t.id_int for t in to_delete])

        def _carry_mappings(self):
            """The scan was replaced, so point the pending mappings at the new
            TypeInfo objects instead of dropping them. Only a mapping whose source
            or target no longer exists goes."""
            kept = {}
            for sid, tgt in self.mappings.items():
                if sid in types_by_id and tgt.id_int in types_by_id:
                    kept[sid] = types_by_id[tgt.id_int]
            self.mappings = kept
            self.checked  = set()
            mark_duplicates(types, self.compare)

        def after_purge(self, deleted, now_used, failed):
            self._carry_mappings()
            self.rebuild_all()

            msg = u"{} dimension type(s) deleted.".format(len(deleted))
            if now_used:
                msg += (u"\n\n{} type(s) were left because something started using them "
                        u"after the window opened:\n".format(len(now_used)) +
                        u"\n".join(u"  \u2022 " + n for n in sorted(now_used)))
            if failed:
                msg += (u"\n\n{} type(s) could not be deleted:\n".format(len(failed)) +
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
            sid = sender.Tag
            if sender.IsChecked:
                self.checked.add(sid)
            else:
                self.checked.discard(sid)
            self.sync_row_tints()
            self.rebuild_target()
            self.update_status()

        def on_check_all(self, sender, args):
            for t in self._visible_sources():
                self.checked.add(t.id_int)
            self.rebuild_source()
            self.rebuild_target()
            self.update_status()

        def on_check_none(self, sender, args):
            self.checked = set()
            self.rebuild_source()
            self.rebuild_target()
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
                ui.alert(u"Check at least one type in the middle column first.",
                         title=TITLE)
                return
            tgt_item = self.lb_target.SelectedItem
            if tgt_item is None:
                ui.alert(u"Pick the type you want to keep in the right column.",
                         title=TITLE)
                return
            target = types_by_id[tgt_item.Tag]

            # A linear dimension cannot take an angular type: other kinds are
            # left out of the mapping, and said so.
            other_kind = [types_by_id[sid] for sid in self.checked
                          if types_by_id[sid].style != target.style]
            if len(other_kind) == len(self.checked):
                ui.alert(u"{} is a {} type, and none of the checked types is. A dimension "
                         u"can only move to a type of its own kind.".format(
                             target.name, target.style_name), title=TITLE)
                return

            # Merging into a type that looks different changes the dimensions on
            # the sheets. Allowed, but never by accident.
            differ = []
            for sid in self.checked:
                s = types_by_id[sid]
                if s.id_int == target.id_int or s in other_kind:
                    continue
                # Nothing ticked still deserves the warning: check every setting.
                diff = [p for p in (self.compare or PARAMS)
                        if s.props.get(p, (None,))[0] != target.props.get(p, (None,))[0]]
                if diff:
                    differ.append(u"  \u2022 {}  ({})".format(s.name, u", ".join(diff)))
            if differ:
                shown = differ[:12]
                if len(differ) > 12:
                    shown.append(u"  and {} more".format(len(differ) - 12))
                if not ui.confirm(
                        u"These types do not match {} on these settings, so their "
                        u"dimensions will change how they look:\n\n{}\n\nMap them anyway?".format(
                            target.name, u"\n".join(shown)),
                        title=TITLE, yes_text=u"Map anyway"):
                    return

            skipped_self  = []
            skipped_chain = []
            for sid in list(self.checked):
                s = types_by_id[sid]
                if s.id_int == target.id_int:
                    skipped_self.append(s.name)
                    continue
                if s in other_kind:
                    continue
                # A into B is invalid when B into C already exists, because B gets deleted.
                if target.id_int in self.mappings:
                    skipped_chain.append(s.name)
                    continue
                self.mappings[s.id_int] = target

            # A type that just became a source can no longer be someone else's target
            for src_id, tgt in list(self.mappings.items()):
                if tgt.id_int in self.mappings:
                    del self.mappings[src_id]
                    skipped_chain.append(types_by_id[src_id].name)

            self.checked = set()
            self.rebuild_source()
            self.rebuild_target()
            self.rebuild_pending()
            self.update_status()

            notes = []
            if skipped_self:
                notes.append(u"Skipped (same type as the target): " + u", ".join(skipped_self))
            if skipped_chain:
                notes.append(u"Skipped (the target is itself mapped into another type, so it "
                             u"will be deleted): " + u", ".join(sorted(set(skipped_chain))))
            if other_kind:
                notes.append(u"Skipped (not a {} type, so its dimensions cannot take {}): ".format(
                    target.style_name, target.name) +
                    u", ".join(sorted(s.name for s in other_kind)))
            if notes:
                ui.alert(u"\n\n".join(notes), title=TITLE)

        def on_unmap(self, sender, args):
            if not self.checked:
                ui.alert(u"Check the mapped types you want to unmap.", title=TITLE)
                return
            for sid in self.checked:
                if sid in self.mappings:
                    del self.mappings[sid]
            self.checked = set()
            self.rebuild_source()
            self.rebuild_target()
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
        window, the handler and the whole scan alive after closing."""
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

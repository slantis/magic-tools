# -*- coding: utf-8 -*-
"""Match Reference Sheet Plan: the engine.

Makes target plan sheets look like a reference sheet: the plan in the same
spot of the sheet, with the same crop (rectangle, drawn outline or scope box),
its title and the north arrow where the reference has them. The window lives
in the tool's script.py and lib/refsheet_ui.py; everything that reads or
writes the model is here.

The alignment registers a model point on the sheet, never the viewport box:
the center of the reference crop is a point of the building, and each target
plan is moved until that same point lands on the same spot of the sheet. So
the plans line up even when their crops differ.

Order inside one sheet, and it matters: crop, regenerate, move, regenerate,
title. The box only means something for the title once the view sits where it
will stay.

THE ROTATION CHECK. Comparing the crop frames (`CropBox.Transform.BasisX`)
skips RCPs and roof plans that print exactly like the reference: the crop
frame is internal, and a view whose crop frame is built differently can still
show the model the same way on paper. What has to match for "same model point,
same sheet point" to be a valid placement is how the model lands ON THE SHEET.
So the check takes model X and model Y through each view's model-to-sheet
transform and compares the two directions on the sheet (and with them the
handedness, which catches a mirrored view). The crop copy is consistent with
this: corners go through model coordinates and back into the target's own
frame, then min/max, so a frame with flipped axes still gets the same
rectangle.

pair_viewports pairs by detail number, then the only one of its view type on
both sheets, then the only view left on both. With one plan per sheet the
last rung is the one that applies.
"""

from Autodesk.Revit import DB

# 1/256 of an inch, in feet: below this a move or a title nudge is noise.
TOL = 1.0 / 12.0 / 256.0
# Two unit vectors closer than this are the same direction (about 0.006 deg).
ANG_TOL = 1e-4

PLAN_TYPES = (DB.ViewType.FloorPlan, DB.ViewType.CeilingPlan,
              DB.ViewType.AreaPlan, DB.ViewType.EngineeringPlan)

# A generic annotation on a sheet is a north arrow when its family name holds
# this. "NORTH ARROW" is the usual name; the shorter token also catches families
# named "North", "N Arrow - North" and the like.
NORTH_TOKEN = u"NORTH"

PAIR_DETAIL = u"detail number"
PAIR_TYPE = u"only one of its view type"
PAIR_ONLY = u"only view left on both"
PAIR_HAND = u"picked by hand"

NONE_LABEL = u"(none)"

TRANSACTION_NAME = u"Match Reference Sheet Plan"


# =============================================================================
#  Small helpers
# =============================================================================

def _id_val(eid):
    # ElementId value compat Revit 2022-2026 (IntegerValue removed in 2026)
    try:
        return eid.Value
    except AttributeError:
        return eid.IntegerValue


def _valid(eid):
    return eid is not None and _id_val(eid) != _id_val(DB.ElementId.InvalidElementId)


def _name(el):
    try:
        return el.Name
    except Exception:
        try:
            return DB.Element.Name.__get__(el)
        except Exception:
            return u""


def _msg(e):
    """The text of an exception, safe with non-ASCII messages (a Revit
    message in another language, a view name with accents): IronPython's
    u"{}".format(e) can itself raise on those."""
    m = getattr(e, "Message", None) or getattr(e, "message", None)
    if not m:
        try:
            m = e.args[0] if e.args else None
        except Exception:
            m = None
    if not m:
        return u"unknown error"
    try:
        return u"" + m
    except Exception:
        try:
            return m.decode("utf-8", "replace")
        except Exception:
            return u"unknown error"


def _xy(p):
    return DB.XYZ(p.X, p.Y, 0)


def _inches(ft):
    return ft * 12.0


# =============================================================================
#  Reading: sheets, viewports, where a model point lands on the sheet
# =============================================================================

class Slot(object):
    """One non-legend viewport of a sheet, with what pairing needs."""

    def __init__(self, doc, vp):
        self.vp = vp
        self.id = _id_val(vp.Id)
        self.view = doc.GetElement(vp.ViewId)
        p = vp.get_Parameter(DB.BuiltInParameter.VIEWPORT_DETAIL_NUMBER)
        self.detail = (p.AsString() if p is not None else u"") or u""
        self.view_type = self.view.ViewType
        self.type_key = u"{}".format(self.view_type)
        self.is_plan = self.view_type in PLAN_TYPES
        self.view_name = _name(self.view)
        self.dependent = False
        self.has_dependents = False
        try:
            self.dependent = _valid(self.view.GetPrimaryViewId())
            self.has_dependents = self.view.GetDependentViewIds().Count > 0
        except Exception:
            pass
        if self.detail:
            self.label = u"{}  {}".format(self.detail, self.view_name)
        else:
            self.label = self.view_name


def sheet_slots(doc, sheet):
    """The sheet's viewports that pair: legends are left out."""
    out = []
    for vpid in sheet.GetAllViewports():
        vp = doc.GetElement(vpid)
        if vp is None:
            continue
        view = doc.GetElement(vp.ViewId)
        if view is None or view.ViewType == DB.ViewType.Legend:
            continue
        out.append(Slot(doc, vp))
    out.sort(key=lambda s: (s.detail.zfill(6), s.view_name))
    return out


def list_sheets(doc):
    """Real sheets (no placeholders) with at least one viewport, by number."""
    out = []
    for s in DB.FilteredElementCollector(doc).OfClass(DB.ViewSheet):
        try:
            if s.IsPlaceholder or s.IsTemplate:
                continue
        except Exception:
            pass
        if s.GetAllViewports().Count == 0:
            continue
        out.append(s)
    out.sort(key=lambda s: s.SheetNumber)
    return out


# The plan kinds the tool works on, in the order a tie is broken. The tool is
# for plans only: a sheet is listed only when one of its
# viewports shows one of these, read from the view's ViewType, never its name.
PLAN_KINDS = ((DB.ViewType.FloorPlan, u"Floor plans", u"Floor"),
              (DB.ViewType.CeilingPlan, u"Ceiling plans", u"Ceiling"),
              (DB.ViewType.EngineeringPlan, u"Structural plans", u"Structural"),
              (DB.ViewType.AreaPlan, u"Area plans", u"Area"))


def plan_kind(doc, sheet):
    """The sheet's kind of plan, as (plural label, short label), or None when
    no viewport on it shows a plan. With several kinds on one sheet, the one
    with more viewports wins; a tie goes to the first in PLAN_KINDS."""
    counts = {}
    for vpid in sheet.GetAllViewports():
        vp = doc.GetElement(vpid)
        view = doc.GetElement(vp.ViewId) if vp is not None else None
        if view is None:
            continue
        vt = view.ViewType
        for i, k in enumerate(PLAN_KINDS):
            if vt == k[0]:
                counts[i] = counts.get(i, 0) + 1
                break
    if not counts:
        return None
    best = sorted(counts, key=lambda i: (-counts[i], i))[0]
    return PLAN_KINDS[best][1], PLAN_KINDS[best][2]


def model_to_sheet(view, vp, point):
    """Where a model point lands on the sheet, in sheet feet.

    None for a split crop (more than one model-to-projection transform): the
    point could land in either piece, so there is no single answer.
    """
    trs = view.GetModelToProjectionTransforms()
    if trs.Count != 1:
        return None
    q = trs[0].GetModelToProjectionTransform().OfPoint(point)
    return vp.GetProjectionToSheetTransform().OfPoint(q)


def placement_issue(view):
    """Why model_to_sheet returned None for this view."""
    try:
        if view.GetModelToProjectionTransforms().Count > 1:
            return u"split crop"
    except Exception:
        pass
    return u"could not read the view's placement"


def sheet_frame(view, vp, anchor):
    """The sheet directions of model X and model Y, as unit vectors.

    This is the rotation check (see the module docstring): two views whose
    model axes point the same way on paper are oriented alike, whatever their
    crop frames look like.
    """
    o = model_to_sheet(view, vp, anchor)
    if o is None:
        return None
    x = model_to_sheet(view, vp, anchor + DB.XYZ.BasisX)
    y = model_to_sheet(view, vp, anchor + DB.XYZ.BasisY)
    vx = _xy(x - o)
    vy = _xy(y - o)
    if vx.GetLength() < 1e-12 or vy.GetLength() < 1e-12:
        return None
    return vx.Normalize(), vy.Normalize()


def same_frame(fa, fb):
    if fa is None or fb is None:
        return False
    return (fa[0].IsAlmostEqualTo(fb[0], ANG_TOL)
            and fa[1].IsAlmostEqualTo(fb[1], ANG_TOL))


def crop_corners(view):
    """Two opposite corners of the crop box, in model coordinates."""
    cb = view.CropBox
    tf = cb.Transform
    return tf.OfPoint(cb.Min), tf.OfPoint(cb.Max)


def scope_box_id(view):
    p = view.get_Parameter(DB.BuiltInParameter.VIEWER_VOLUME_OF_INTEREST_CROP)
    if p is None:
        return None
    eid = p.AsElementId()
    return eid if _valid(eid) else None


def crop_kind(doc, slot):
    """What the reference's crop is, read on pick (cheap: two parameters and
    the shape manager, no regeneration), so the Crop tick can say what it will
    copy. Returns (kind, tick text): kind is scope, shape,
    rectangle, split or off. A dependent view with a scope box counts as a
    rectangle, the same way _match_crop handles it."""
    view = slot.view
    sid = scope_box_id(view)
    if sid is not None and not slot.dependent:
        return u"scope", u"Same scope box ({})".format(_name(doc.GetElement(sid)))
    try:
        on = bool(view.CropBoxActive)
    except Exception:
        on = True
    if not on:
        return u"off", u"Crop (off on the reference: not copied)"
    issue = crop_shape_issue(view)
    if issue == u"split crop":
        return u"split", u"Crop (split on the reference: not copied)"
    if issue:
        return u"shape", u"Crop shape (drawn outline)"
    return u"rectangle", u"Crop (rectangle)"


def crop_shape_issue(view):
    """Why this view's crop is not a plain rectangle, or None."""
    try:
        m = view.GetCropRegionShapeManager()
    except Exception:
        return None
    if m is None:
        return None
    if getattr(m, "Split", False):
        return u"split crop"
    if getattr(m, "ShapeSet", False):
        return u"non-rectangular crop"
    return None


def crop_outline(view):
    """The crop outline of a view with one drawn crop shape, as a CurveLoop
    in model coordinates, or None."""
    try:
        loops = view.GetCropRegionShapeManager().GetCropShape()
        if loops is not None and loops.Count == 1:
            return loops[0]
    except Exception:
        pass
    return None


def _loop_points(loop):
    return [c.GetEndPoint(0) for c in loop]


def _copy_shape(ref_loop, view, res):
    """Draw the reference's crop outline on this view (a crop drawn on one
    level goes to the others). The outline is in
    model coordinates on the reference's crop plane: it is lifted to this
    view's crop plane, same X and Y. True when the crop changed."""
    m = view.GetCropRegionShapeManager()
    if m is None or not getattr(m, "CanHaveShape", True):
        res.note(u"this view cannot take a drawn crop: crop not copied")
        return False
    if getattr(m, "Split", False):
        res.note(u"split crop on this view: crop not copied")
        return False
    # This view's crop plane, measured on its current outline (a rectangle
    # or a drawn shape, it lies on the same plane).
    here = crop_outline(view)
    if here is None:
        try:
            here = m.GetCropShape()[0]
        except Exception:
            here = None
    if here is None:
        res.note(u"could not read this view's crop: crop not copied")
        return False
    dz = _loop_points(here)[0].Z - _loop_points(ref_loop)[0].Z
    loop = DB.CurveLoop.CreateViaTransform(
        ref_loop, DB.Transform.CreateTranslation(DB.XYZ(0, 0, dz)))
    if getattr(m, "ShapeSet", False):
        a = _loop_points(here)
        b = _loop_points(loop)
        # Same outline whatever corner Revit starts it at or which way it
        # runs: every corner of one has a corner of the other on it.
        if len(a) == len(b) and all(any(p.DistanceTo(q) < TOL for q in b) for p in a):
            return False
    try:
        if not m.IsCropRegionShapeValid(loop):
            res.note(u"the reference crop shape does not fit this view: crop not copied")
            return False
    except Exception:
        pass
    m.SetCropShape(loop)
    return True


def annotation_crop_on(view):
    p = view.get_Parameter(DB.BuiltInParameter.VIEWER_ANNOTATION_CROP_ACTIVE)
    try:
        return p is not None and p.AsInteger() == 1
    except Exception:
        return False


def north_arrows(doc, sheet):
    """Generic annotations on the sheet whose family name says NORTH."""
    col = (DB.FilteredElementCollector(doc)
           .OfCategory(DB.BuiltInCategory.OST_GenericAnnotation)
           .WhereElementIsNotElementType()
           .WherePasses(DB.ElementOwnerViewFilter(sheet.Id)))
    out = []
    for el in col:
        try:
            fam = el.Symbol.FamilyName or u""
        except Exception:
            continue
        if NORTH_TOKEN not in fam.upper():
            continue
        loc = el.Location
        if loc is None or not hasattr(loc, "Point"):
            continue
        out.append(el)
    return out


def titleblock(doc, sheet):
    """(type id, location point, element id) of the sheet's first titleblock,
    or None."""
    col = (DB.FilteredElementCollector(doc)
           .OfCategory(DB.BuiltInCategory.OST_TitleBlocks)
           .WhereElementIsNotElementType()
           .WherePasses(DB.ElementOwnerViewFilter(sheet.Id)))
    for tb in col:
        loc = tb.Location
        if loc is not None and hasattr(loc, "Point"):
            return tb.GetTypeId(), loc.Point, tb.Id
    return None


# =============================================================================
#  Pairing
# =============================================================================

def _unique_by(items, key_fn):
    """{key: item} keeping only the keys that appear exactly once."""
    seen = {}
    for item in items:
        key = key_fn(item)
        if key is None or key == u"" or key == u"-1":
            continue
        seen.setdefault(key, []).append(item)
    out = {}
    for key, hits in seen.items():
        if len(hits) == 1:
            out[key] = hits[0]
    return out


def pair_viewports(ref_slots, other_slots):
    """Match the viewports of one sheet against the reference sheet's.

    Rungs, in this order:

      1. by detail number.
      2. by being the only one of its view type on BOTH sheets.
      3. by being the only view left on both sheets.
      4. unpaired, and SAID so: that view is left alone and reported.

    Rung 4 is what keeps this honest. A guess here does not produce a wrong
    number, it produces a confident alignment between two drawings that have
    nothing to do with each other, which is worse than no answer.

    Returns (pairs, ref_left, other_left) where a pair is
    (ref_slot, other_slot, rung).
    """
    pairs = []
    ref_left = list(ref_slots)
    other_left = list(other_slots)

    rungs = ((PAIR_DETAIL, lambda s: s.detail),
             (PAIR_TYPE, lambda s: s.type_key))
    for rung, key_fn in rungs:
        if not ref_left or not other_left:
            break
        ref_map = _unique_by(ref_left, key_fn)
        other_map = _unique_by(other_left, key_fn)
        for key in sorted(ref_map.keys(), key=lambda k: u"{0}".format(k)):
            if key not in other_map:
                continue
            a, b = ref_map[key], other_map[key]
            pairs.append((a, b, rung))
            ref_left.remove(a)
            other_left.remove(b)

    if len(ref_left) == 1 and len(other_left) == 1:
        pairs.append((ref_left[0], other_left[0], PAIR_ONLY))
        ref_left, other_left = [], []

    return pairs, ref_left, other_left


# =============================================================================
#  The reference, read once on the clean model
# =============================================================================

class RefView(object):
    """What one reference viewport hands to its pairs, measured before any
    change (reading boxes on a clean model is cheap; after a change it
    regenerates the sheet)."""

    def __init__(self, slot):
        """Each part is read on its own: one view the API cannot read (a
        broken crop, a viewport with no box) must not take the whole
        reference down. What failed stays None and is said in .error; its
        pairs are skipped with that reason, the rest of the sheet works."""
        self.slot = slot
        vp, view = slot.vp, slot.view
        self.error = None
        self.title = None
        self.line = None
        self.type_id = None
        self.scale = None
        self.corners = None
        self.anchor = None
        self.anchor_sheet = None
        self.frame = None
        self.crop_on = False
        self.scope_id = None
        self.shape_issue = None
        self.shape = None   # the reference's crop outline, when not a rectangle
        self.annotation_crop = False
        self.dependent = slot.dependent
        problems = []
        try:
            out = vp.GetBoxOutline()
            off = vp.LabelOffset
            self.title = (out.MinimumPoint.X + off.X, out.MinimumPoint.Y + off.Y)
            self.type_id = vp.GetTypeId()
        except Exception as e:
            problems.append(u"title ({})".format(_msg(e)))
        try:
            self.line = vp.LabelLineLength
        except Exception:
            self.line = None
        try:
            self.scale = view.Scale
        except Exception as e:
            problems.append(u"scale ({})".format(_msg(e)))
        try:
            a, b = crop_corners(view)
            self.corners = (a, b)
            self.anchor = DB.XYZ((a.X + b.X) / 2.0, (a.Y + b.Y) / 2.0, (a.Z + b.Z) / 2.0)
            if slot.is_plan:
                self.anchor_sheet = model_to_sheet(view, vp, self.anchor)
                self.frame = sheet_frame(view, vp, self.anchor)
            self.crop_on = bool(view.CropBoxActive)
            self.scope_id = scope_box_id(view)
            self.shape_issue = crop_shape_issue(view)
            if self.shape_issue == u"non-rectangular crop":
                self.shape = crop_outline(view)
            self.annotation_crop = annotation_crop_on(view)
        except Exception as e:
            self.corners = None
            self.anchor = None
            problems.append(u"crop ({})".format(_msg(e)))
        if problems:
            self.error = u"could not read the reference view's " + u", ".join(problems)


class Reference(object):
    """The reference sheet. Picking it reads only its viewports (cheap); what
    gets copied (crop, title spot, view position, north arrows) is measured
    the first time Compare or Apply asks for it, before any transaction.
    Measuring on pick took over a second on a large model and made the window
    feel stuck while choosing."""

    def __init__(self, doc, sheet):
        self.doc = doc
        self.sheet = sheet
        self.number = sheet.SheetNumber
        self.slots = sheet_slots(doc, sheet)
        self._views = None

    def _measure(self):
        if self._views is not None:
            return
        self._views = [RefView(s) for s in self.slots]
        self._by_label = dict((r.slot.label, r) for r in self._views)
        self._by_id = dict((r.slot.id, r) for r in self._views)
        self._titleblock = titleblock(self.doc, self.sheet)
        self._arrows = []   # (point, nearest ref slot id or None)
        for el in north_arrows(self.doc, self.sheet):
            pt = el.Location.Point
            self._arrows.append((pt, _nearest_slot(self._views, pt)))

    @property
    def views(self):
        self._measure()
        return self._views

    @property
    def by_label(self):
        self._measure()
        return self._by_label

    @property
    def by_id(self):
        self._measure()
        return self._by_id

    @property
    def titleblock(self):
        self._measure()
        return self._titleblock

    @property
    def arrows(self):
        self._measure()
        return self._arrows

    @property
    def labels(self):
        return [s.label for s in self.slots]

    def warnings(self):
        """What the window should say about the reference before Compare."""
        out = []
        bad = [r for r in self.views if r.error]
        if bad:
            out.append(u"{} reference view(s) could not be read; their pairs will be skipped".format(len(bad)))
        off = [r for r in self.views if r.slot.is_plan and r.corners is not None
               and not r.crop_on and r.scope_id is None]
        if off:
            out.append(u"crop is off on the reference view {}: its crop is not copied".format(
                u", ".join(r.slot.view_name for r in off[:2]) + (u"..." if len(off) > 2 else u"")))
        if any(r.annotation_crop for r in self.views):
            out.append(u"the annotation crop is not copied")
        return out


def _anchor_on_sheet(view, vp):
    """The center of a view's crop on the sheet (for 'which view is this north
    arrow next to'). No box read, so no regeneration."""
    try:
        a, b = crop_corners(view)
        mid = DB.XYZ((a.X + b.X) / 2.0, (a.Y + b.Y) / 2.0, (a.Z + b.Z) / 2.0)
        return model_to_sheet(view, vp, mid)
    except Exception:
        return None


def _nearest_slot(ref_views, pt):
    best, best_d = None, None
    for r in ref_views:
        c = r.anchor_sheet if r.anchor_sheet is not None else _anchor_on_sheet(r.slot.view, r.slot.vp)
        if c is None:
            continue
        d = _xy(c - pt).GetLength()
        if best_d is None or d < best_d:
            best, best_d = r.slot.id, d
    return best


def scale_label(view):
    """The view's scale as Revit writes it (1/8" = 1'-0"), or 1:96."""
    for bip in (DB.BuiltInParameter.VIEW_SCALE_PULLDOWN_IMPERIAL,
                DB.BuiltInParameter.VIEW_SCALE_PULLDOWN_METRIC):
        try:
            p = view.get_Parameter(bip)
            txt = (p.AsValueString() or p.AsString()) if p is not None else None
            if txt and txt.lower() != u"custom":
                return txt.strip()
        except Exception:
            pass
    return u"1:{}".format(view.Scale)


# =============================================================================
#  Doing it
# =============================================================================

class Job(object):
    """One target sheet: its pairs (ref RefView, target Slot, how) and the
    target views that stayed without one."""

    def __init__(self, sheet, pairs, unpaired):
        self.sheet = sheet
        self.pairs = pairs
        self.unpaired = unpaired


class Result(object):
    """One line of the report."""

    def __init__(self, sheet, what, ref_label=u"", vp_id=None):
        self.sheet = sheet
        self.what = what
        self.ref_label = ref_label
        self.vp_id = vp_id
        self.moved = None        # inches, or None when not measured
        self.notes = []
        self.status = u"ok"      # ok | skip | fail | warn
        self.changed = False     # something in the model actually changed
        # Which check the next notes belong to (position, crop, title), so the
        # window can show one column per check. None: the sheet.
        self.aspect = None
        self.parts = {}

    def _keep(self, what):
        self.parts.setdefault(self.aspect, []).append(what)

    def did(self, what):
        """A real change (counts as matched)."""
        self.changed = True
        self.notes.append(what)
        self._keep(what)

    def note(self, what):
        """Information only: does not make the row count as matched."""
        if what not in self.notes:
            self.notes.append(what)
            self._keep(what)

    def skip(self, why):
        self.status = u"skip"
        self.notes.append(why)
        self._keep(why)

    def fail(self, why):
        self.status = u"fail"
        self.notes.append(why)
        self._keep(why)

    @property
    def text(self):
        if self.status == u"ok" and not self.changed:
            return u", ".join([u"already matches"] + self.notes)
        if self.notes:
            return u", ".join(self.notes)
        return u"already matches"


class _QuietWarnings(DB.IFailuresPreprocessor):
    """Deletes warnings and lets errors through. Never ProceedWithCommit with
    a warning left in place."""

    def PreprocessFailures(self, fa):
        try:
            for f in list(fa.GetFailureMessages()):
                if f.GetSeverity() == DB.FailureSeverity.Warning:
                    fa.DeleteWarning(f)
        except Exception:
            pass
        return DB.FailureProcessingResult.Continue


def _blocked(doc, eid):
    """Why a workshared element cannot be edited now, or None."""
    if not doc.IsWorkshared:
        return None
    try:
        st = DB.WorksharingUtils.GetCheckoutStatus(doc, eid)
        if st == DB.CheckoutStatus.OwnedByOtherUser:
            who = u"another user"
            try:
                who = DB.WorksharingUtils.GetWorksharingTooltipInfo(doc, eid).Owner or who
            except Exception:
                pass
            return u"in use by {} (worksharing)".format(who)
        up = DB.WorksharingUtils.GetModelUpdatesStatus(doc, eid)
        if up in (DB.ModelUpdatesStatus.UpdatedInCentral,
                  DB.ModelUpdatesStatus.DeletedInCentral):
            return u"changed in central: sync first"
    except Exception:
        pass
    return None


def _unpinned(el, fn, res):
    """Run fn with el unpinned, pinning it back after."""
    was = False
    try:
        was = bool(el.Pinned)
    except Exception:
        pass
    if was:
        el.Pinned = False
    try:
        fn()
    finally:
        if was:
            el.Pinned = True
    if was:
        res.note(u"was pinned, pinned again")


def _copy_crop(corners, view):
    """Give the view the reference crop rectangle, keeping its own depth.
    True when the crop changed."""
    a, b = corners
    tcb = view.CropBox
    inv = tcb.Transform.Inverse
    la, lb = inv.OfPoint(a), inv.OfPoint(b)
    new_min = DB.XYZ(min(la.X, lb.X), min(la.Y, lb.Y), tcb.Min.Z)
    new_max = DB.XYZ(max(la.X, lb.X), max(la.Y, lb.Y), tcb.Max.Z)
    if new_min.DistanceTo(tcb.Min) < TOL and new_max.DistanceTo(tcb.Max) < TOL:
        return False
    nb = DB.BoundingBoxXYZ()
    nb.Transform = tcb.Transform
    nb.Min = new_min
    nb.Max = new_max
    view.CropBox = nb
    return True


def _match_crop(doc, ref, slot, res):
    """Crop or scope box of the reference onto the target view.

    A DEPENDENT reference view is handled as a plain rectangular crop even
    when a scope box shows on it: its rectangle is a piece of the scope box
    (or of its primary's), and handing the whole scope box over would frame
    the target with the full area instead of that piece.
    """
    view = slot.view
    if ref.scope_id is not None and not ref.dependent:
        p = view.get_Parameter(DB.BuiltInParameter.VIEWER_VOLUME_OF_INTEREST_CROP)
        if p is None or p.IsReadOnly:
            if slot.dependent:
                res.note(u"scope box is read-only on this dependent view: crop not changed")
            else:
                res.note(u"scope box not set (locked by its view template)")
            return
        if _id_val(p.AsElementId()) != _id_val(ref.scope_id):
            p.Set(ref.scope_id)
            res.did(u"scope box {}".format(_name(doc.GetElement(ref.scope_id))))
        if ref.crop_on and not view.CropBoxActive:
            # a scope box only frames the view when the crop is on
            view.CropBoxActive = True
            res.did(u"crop was off: turned on")
        return
    if not ref.crop_on:
        res.note(u"reference crop is off: crop not copied")
        return
    if scope_box_id(view) is not None:
        res.note(u"kept its own scope box ({}): it sets this view's crop"
                 .format(_name(doc.GetElement(scope_box_id(view)))))
        return
    if ref.shape is not None:
        changed = _copy_shape(ref.shape, view, res)
        if not view.CropBoxActive:
            view.CropBoxActive = True
            res.did(u"crop was off: turned on with the reference shape")
        elif changed:
            res.did(u"shape copied")
        return
    if ref.shape_issue:
        res.note(u"reference has a {}: crop not copied".format(ref.shape_issue))
        return
    issue = crop_shape_issue(view)
    reshaped = False
    if issue == u"non-rectangular crop":
        # The reference is a rectangle: this view's drawn shape goes back
        # to a rectangle so it can take the reference's.
        view.GetCropRegionShapeManager().RemoveCropRegionShape()
        reshaped = True
    elif issue:
        res.note(u"{}: crop not copied".format(issue))
        return
    changed = _copy_crop(ref.corners, view) or reshaped
    if not view.CropBoxActive:
        view.CropBoxActive = True
        res.did(u"crop was off: turned on with the reference crop")
    elif changed:
        res.did(u"crop")


def _skip_reason(doc, ref, slot, opts):
    for eid in (slot.vp.Id, slot.view.Id):
        why = _blocked(doc, eid)
        if why:
            return why
    placing = opts.get("position") or opts.get("crop")
    if ref.error:
        if placing and (ref.corners is None or ref.scale is None):
            return u"skipped: " + ref.error
        if opts.get("title") and ref.title is None and not placing:
            return u"skipped: " + ref.error
    if not placing:
        return None
    if slot.view.Scale != ref.scale:
        return u"skipped: scale 1:{} vs reference 1:{}".format(slot.view.Scale, ref.scale)
    if slot.is_plan and ref.slot.is_plan:
        if ref.frame is None:
            return u"skipped: reference view: " + placement_issue(ref.slot.view)
        frame = sheet_frame(slot.view, slot.vp, ref.anchor)
        if frame is None:
            return u"skipped: " + placement_issue(slot.view)
        if not same_frame(frame, ref.frame):
            return u"skipped: rotated or mirrored differently on the sheet"
    return None


def _sheet_blocked(doc, sheet, mine):
    """Worksharing check on the sheet and its titleblock: moving viewports
    edits the sheet, so a sheet someone else holds is left whole."""
    ids = [sheet.Id]
    if mine is not None:
        ids.append(mine[2])
    for eid in ids:
        why = _blocked(doc, eid)
        if why:
            return why
    return None


def _do_sheet(doc, ref, job, opts, arrows):
    out = []
    num = job.sheet.SheetNumber
    mine = titleblock(doc, job.sheet)

    why = _sheet_blocked(doc, job.sheet, mine)
    if why:
        r = Result(num, u"(sheet)")
        r.skip(u"sheet left alone: " + why)
        out.append(r)
        return out

    # Titleblock: never moved. Everything is placed relative to it
    # when this sheet's titleblock sits elsewhere than
    # the reference's, the plan, its title and the north arrow go that much
    # further too, so they land in the same spot OF THE TITLEBLOCK.
    shift = DB.XYZ(0, 0, 0)
    shift_note = None
    if mine is not None and ref.titleblock is not None:
        if _id_val(mine[0]) != _id_val(ref.titleblock[0]):
            r = Result(num, u"(titleblock)")
            r.status = u"warn"
            r.notes.append(u"different titleblock type than the reference: placed as on the "
                           u"reference sheet, check it by eye")
            out.append(r)
        else:
            shift = _xy(mine[1] - ref.titleblock[1])
            if shift.GetLength() > TOL:
                shift_note = (u"titleblock {:.2f} in off the reference's: placed relative to it"
                              .format(_inches(shift.GetLength())))
            else:
                shift = DB.XYZ(0, 0, 0)

    for slot in job.unpaired:
        r = Result(num, slot.view_name, NONE_LABEL, slot.id)
        r.skip(u"no view on the reference to match it with: left as it is")
        out.append(r)

    work = []
    for rv, slot, how in job.pairs:
        r = Result(num, slot.view_name, rv.slot.label, slot.id)
        why = _skip_reason(doc, rv, slot, opts)
        if why:
            r.skip(why)
            out.append(r)
            continue
        if how == PAIR_HAND:
            r.note(u"pair picked by hand")
        if opts.get("crop") and slot.is_plan:
            r.aspect = u"crop"
            # its crop change shows in the views that hang from it, or it
            # hangs from another one: said, not skipped
            if slot.dependent:
                r.note(u"dependent view")
            elif slot.has_dependents:
                r.note(u"has dependent views")
            r.aspect = None
        if shift_note:
            r.note(shift_note)
        work.append((rv, slot, r))
        out.append(r)

    # Unpinned ONCE for all of this sheet's steps (type, crop, move, title)
    # and pinned back in the finally, whatever fails in between.
    pinned = []
    for rv, slot, r in work:
        try:
            if slot.vp.Pinned:
                slot.vp.Pinned = False
                pinned.append((slot.vp, r))
        except Exception as e:
            r.fail(u"could not unpin: {}".format(_msg(e)))
    try:
        _steps(doc, work, opts, shift)
    finally:
        for vp, r in pinned:
            r.aspect = None   # about the viewport, not one check
            try:
                vp.Pinned = True
                r.note(u"was pinned, pinned again")
            except Exception as e:
                r.fail(u"could not pin it back: {}".format(_msg(e)))

    # 4. north arrows
    if opts.get("north"):
        out.extend(_do_arrows(doc, ref, job, arrows.get(_id_val(job.sheet.Id), []), shift))

    return out


def _steps(doc, work, opts, shift=None):
    """crop + viewport type, regenerate, move, regenerate, title. shift is
    how far this sheet's titleblock sits from the reference's: every sheet
    position copied from the reference moves by it."""
    if shift is None:
        shift = DB.XYZ(0, 0, 0)
    # 1. crop and viewport type
    for rv, slot, r in work:
        if r.status == u"fail":
            continue
        try:
            r.aspect = u"crop"
            if opts.get("crop"):
                if slot.is_plan and rv.slot.is_plan:
                    _match_crop(doc, rv, slot, r)
                else:
                    r.note(u"not a plan view: crop not changed")
            r.aspect = u"title"
            if opts.get("title") and rv.type_id is not None \
                    and _id_val(slot.vp.GetTypeId()) != _id_val(rv.type_id):
                slot.vp.ChangeTypeId(rv.type_id)
                r.did(u"viewport type")
        except Exception as e:
            r.fail(u"crop failed: {}".format(_msg(e)))
    if work:
        doc.Regenerate()

    # 2. move: the reference crop center lands where it lands on the reference
    if opts.get("position"):
        for rv, slot, r in work:
            r.aspect = u"position"
            if r.status == u"fail":
                continue
            if not (slot.is_plan and rv.slot.is_plan):
                r.note(u"not a plan view: not moved")
                continue
            try:
                here = model_to_sheet(slot.view, slot.vp, rv.anchor)
                if here is None:
                    r.note(placement_issue(slot.view) + u": not moved")
                    continue
                if rv.anchor_sheet is None:
                    r.note(u"reference view: " + placement_issue(rv.slot.view) + u": not moved")
                    continue
                delta = _xy(rv.anchor_sheet + shift - here)
                r.moved = _inches(delta.GetLength())
                if delta.GetLength() > TOL:
                    slot.vp.SetBoxCenter(slot.vp.GetBoxCenter() + delta)
                    r.did(u"moved")
            except Exception as e:
                r.fail(u"move failed: {}".format(_msg(e)))
        if work:
            doc.Regenerate()

    # 3. title: absolute position anchored to the box's MinimumPoint, line length
    if opts.get("title"):
        for rv, slot, r in work:
            r.aspect = u"title"
            if r.status == u"fail":
                continue
            if rv.title is None:
                r.note(u"reference title could not be read: title not changed")
                continue
            vp = slot.vp
            try:
                box = vp.GetBoxOutline()
                need = DB.XYZ(rv.title[0] + shift.X - box.MinimumPoint.X,
                              rv.title[1] + shift.Y - box.MinimumPoint.Y, 0)
                if vp.LabelOffset.DistanceTo(need) > TOL:
                    vp.LabelOffset = need
                    r.did(u"title")
            except Exception as e:
                r.fail(u"title failed: {}".format(_msg(e)))
                continue
            # The line on its own: a title without a line (or a Revit that
            # refuses the length) is not a failed title.
            if rv.line is None:
                continue
            try:
                if abs(vp.LabelLineLength - rv.line) > TOL:
                    vp.LabelLineLength = rv.line
                    if u"title" not in r.notes:
                        r.did(u"title line")
            except Exception:
                r.note(u"title line not set")


def _do_arrows(doc, ref, job, mine, shift=None):
    """Move this sheet's north arrows onto the reference's.

    One against one: straight across. Several: each arrow belongs to the view
    it sits next to, and goes where the reference arrow of that view's pair
    is (AB2.10 has one per segment). Anything else is reported, not guessed.
    """
    out = []
    num = job.sheet.SheetNumber
    if shift is None:
        shift = DB.XYZ(0, 0, 0)
    if not mine or not ref.arrows:
        if mine and not ref.arrows:
            r = Result(num, u"(north arrow)")
            r.skip(u"the reference has no north arrow")
            out.append(r)
        return out

    moves = []   # (element, target point)
    if len(mine) == 1 and len(ref.arrows) == 1:
        moves.append((mine[0][0], ref.arrows[0][0]))
    else:
        paired = dict((slot.id, rv.slot.id) for rv, slot, how in job.pairs)
        for el, near in mine:
            ref_slot = paired.get(near)
            hits = [pt for pt, rnear in ref.arrows if rnear is not None and rnear == ref_slot]
            if ref_slot is None or len(hits) != 1:
                r = Result(num, u"(north arrow)")
                r.skip(u"could not tell which reference north arrow is its match")
                out.append(r)
                continue
            moves.append((el, hits[0]))

    for el, target in moves:
        r = Result(num, u"(north arrow)")
        why = _blocked(doc, el.Id)
        if why:
            r.skip(why)
            out.append(r)
            continue
        try:
            delta = _xy(target + shift - el.Location.Point)
            r.moved = _inches(delta.GetLength())
            if delta.GetLength() > TOL:
                eid = el.Id
                _unpinned(el, lambda eid=eid, d=delta:
                          DB.ElementTransformUtils.MoveElement(doc, eid, d), r)
                r.did(u"moved")
        except Exception as e:
            r.fail(u"move failed: {}".format(_msg(e)))
        out.append(r)
    return out


def read_arrows(doc, jobs):
    """{sheet id: [(element, nearest target slot id)]} on the clean model,
    before the transaction: which view each north arrow belongs to is read by
    the crop center on the sheet, never by the box, so nothing regenerates."""
    out = {}
    for job in jobs:
        els = north_arrows(doc, job.sheet)
        if not els:
            continue
        slots = [slot for rv, slot, how in job.pairs] + list(job.unpaired)
        lst = []
        for el in els:
            pt = el.Location.Point
            best, best_d = None, None
            for s in slots:
                c = _anchor_on_sheet(s.view, s.vp)
                if c is None:
                    continue
                d = _xy(c - pt).GetLength()
                if best_d is None or d < best_d:
                    best, best_d = s.id, d
            lst.append((el, best))
        out[_id_val(job.sheet.Id)] = lst
    return out


def run(doc, ref, jobs, opts, commit):
    """Do the whole thing in ONE transaction.

    commit=False is the preview (Compare): the same steps run for real so the
    numbers are the real ones (the move can only be measured after the crop
    changed and the view regenerated), then everything is rolled back. The
    rollback is in a finally, so a failure halfway leaves nothing behind.

    Returns the list of Result.
    """
    arrows = read_arrows(doc, jobs) if opts.get("north") else {}
    t = DB.Transaction(doc, TRANSACTION_NAME)
    fho = t.GetFailureHandlingOptions()
    fho.SetFailuresPreprocessor(_QuietWarnings())
    t.SetFailureHandlingOptions(fho)
    t.Start()
    done = False
    results = []
    try:
        for job in jobs:
            results.extend(_do_sheet(doc, ref, job, opts, arrows))
        done = True
    finally:
        if commit and done:
            status = t.Commit()
            if status != DB.TransactionStatus.Committed:
                raise RuntimeError(u"Revit did not keep the change ({}).".format(status))
        elif t.GetStatus() == DB.TransactionStatus.Started:
            t.RollBack()
    return results

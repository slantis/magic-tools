# -*- coding: utf-8 -*-
"""The engine behind Replace In-Place: everything that reads or writes the model.

Replace In-Place swaps Model In-Place families for loadable ones, in one of two
ways. Both start the same way: collect the in-place instances, read their solids,
sign each family by its shape, and merge the families that are one shape (moved
or turned about Z) into a Unit. They differ in what goes in the model:

    new family       build_family + convert_new      one .rfa per unit
    existing family  convert_existing                a family already loaded

The window code (lists, questions, report) is the pushbutton's script.py. Every
function here takes the document it works on: this module lives as long as
Revit does, so it holds no document of its own.

Ids go through id_val / make_eid because Revit 2026 dropped IntegerValue and
Revit 2022 has no Int64 ElementId.
"""
import math
import os
import re
import traceback

from pyrevit import DB


REVIEW_VIEW = u"Replace In-Place"

# Two instances count as "the same shape" when their bounding boxes match to
# within this, in feet (1/32").
BOX_TOL = 1.0 / 384.0

# Two in-place families are copies of one shape when their vertices line up
# to within this, in feet (about 3 mm), after a move plus a turn about Z.
MATCH_TOL = 0.01
# A horizontal edge shorter than this, or off level by more than the second
# figure, says nothing about which way a shape is turned.
MIN_EDGE = 0.05
LEVEL_TOL = 1e-4
# Above this many vertices a shape is not compared: it converts on its own.
VERTEX_LIMIT = 6000
# Longest horizontal edges tried as the "same edge" when looking for the turn.
MAX_EDGE_TRIES = 32


# -- Small helpers -------------------------------------------------------------

def id_val(element_id):
    """ElementId -> int. Revit 2024+ has .Value, older ones .IntegerValue."""
    try:
        return element_id.Value
    except AttributeError:
        return element_id.IntegerValue


def make_eid(value):
    """int -> ElementId on Revit 2022-2026 (2026 has no Int32 constructor, 2022
    no Int64 one, and a bare Python int is ambiguous)."""
    from System import Int32, Int64
    try:
        return DB.ElementId(Int64(value))
    except Exception:
        return DB.ElementId(Int32(value))


def name_of(el):
    try:
        return el.Name
    except Exception:
        pass
    for bip in (DB.BuiltInParameter.SYMBOL_NAME_PARAM,
                DB.BuiltInParameter.ALL_MODEL_TYPE_NAME):
        try:
            p = el.get_Parameter(bip)
            if p is not None and p.AsString():
                return p.AsString()
        except Exception:
            pass
    return u''


def to_text(text):
    """Text -> unicode, whatever bytes a Revit or Python error carried."""
    if isinstance(text, bytes):
        return text.decode('utf-8', 'replace')
    return text


def err_text(exc):
    """The message of an exception as safe unicode."""
    try:
        text = u'{}'.format(exc)
    except Exception:
        text = repr(exc)
    return to_text(text)


def stem(name):
    """The name without its trailing number: 'FURNITURE PAD26' -> 'FURNITURE
    PAD', 'Casework 12' -> 'Casework'. Kept as it is when nothing is left."""
    cut = re.sub(r'[\s_\-]*\d+$', u'', name or u'').strip()
    return cut or name


def sanitize(text):
    """A family name Windows and Revit will both accept."""
    clean = re.sub(r'[\\/:*?"<>|{}\[\]]', u' ', text or u'')
    clean = re.sub(r'\s+', u' ', clean).strip()
    return clean[:180] or u'Converted Family'


def free_name(base, taken):
    """A family name not in `taken`: the base, else '<base> Loadable', else
    '<base> Loadable 2', and so on."""
    proposed = sanitize(base)
    if proposed in taken:
        proposed = sanitize(proposed + u' Loadable')
        suffix = 2
        while proposed in taken:
            proposed = sanitize(base + u' Loadable ' + str(suffix))
            suffix += 1
    return proposed


def base_name(unit):
    """The name a unit's family starts from: the stem when several in-place
    families become one, the in-place name when it is one on its own."""
    return stem(unit.lead.name) if len(unit.entries) > 1 else unit.lead.name


def bbox_of(el):
    """Model-space bounding box of an element, or None."""
    try:
        return el.get_BoundingBox(None)
    except Exception:
        return None


def bbox_center(el):
    """Bounding-box centre in model coordinates, or None. The only reliable
    position of an in-place instance (its Location is often 0,0,0)."""
    bb = bbox_of(el)
    if bb is None:
        return None
    return DB.XYZ((bb.Min.X + bb.Max.X) / 2.0, (bb.Min.Y + bb.Max.Y) / 2.0,
                  (bb.Min.Z + bb.Max.Z) / 2.0)


def ref_point(bbox):
    """Where a family origin sits: centre in plan, bottom in Z."""
    return DB.XYZ((bbox.Min.X + bbox.Max.X) / 2.0,
                  (bbox.Min.Y + bbox.Max.Y) / 2.0,
                  bbox.Min.Z)


def _extents(bbox):
    return (bbox.Max.X - bbox.Min.X, bbox.Max.Y - bbox.Min.Y,
            bbox.Max.Z - bbox.Min.Z)


def same_extents(a, b):
    return all(abs(x - y) <= BOX_TOL for x, y in zip(_extents(a), _extents(b)))


def bic_of(category):
    """Category -> BuiltInCategory, or None when it does not map to one."""
    if category is None:
        return None
    try:
        value = id_val(category.Id)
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


def default_folder(doc):
    try:
        folder = os.path.dirname(doc.PathName or u'')
        if folder and os.path.isdir(folder):
            return folder
    except Exception:
        pass
    return os.path.join(os.path.expanduser('~'), 'Documents')


def default_template(app):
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


# -- Collecting in-place instances ---------------------------------------------

def is_in_place(fi):
    try:
        return bool(fi.Symbol.Family.IsInPlace)
    except Exception:
        return False


def all_in_place(doc):
    """{family id: (family, [instances])} for every in-place family here."""
    found = {}
    collector = (DB.FilteredElementCollector(doc)
                 .OfClass(DB.FamilyInstance)
                 .WhereElementIsNotElementType())
    for fi in collector:
        if not is_in_place(fi):
            continue
        fam = fi.Symbol.Family
        key = id_val(fam.Id)
        if key not in found:
            found[key] = (fam, [])
        found[key][1].append(fi)
    return found


def selected_in_place(doc, uidoc):
    """The in-place instances the user had selected, in selection order."""
    try:
        ids = list(uidoc.Selection.GetElementIds())
    except Exception:
        ids = []
    found = []
    for i in ids:
        el = doc.GetElement(i)
        if isinstance(el, DB.FamilyInstance) and is_in_place(el):
            found.append(el)
    return found


def instances_from_ids(doc, text):
    """Pasted element ids -> ([in-place instances], [(text, reason)] skipped)."""
    found = []
    skipped = []
    for tok in re.split(r'[,\s]+', (text or u'').strip()):
        if not tok:
            continue
        try:
            eid = make_eid(int(tok))
        except Exception:
            skipped.append((tok, u"not a valid integer id"))
            continue
        el = doc.GetElement(eid)
        if el is None:
            skipped.append((tok, u"no element with this id"))
        elif not isinstance(el, DB.FamilyInstance):
            skipped.append((tok, u"not a family instance"))
        elif not is_in_place(el):
            skipped.append((tok, u"not an in-place family"))
        else:
            found.append(el)
    return found, skipped


def family_names(doc):
    out = set()
    for f in DB.FilteredElementCollector(doc).OfClass(DB.Family):
        out.add(name_of(f))
    return out


def find_family(doc, name):
    for f in DB.FilteredElementCollector(doc).OfClass(DB.Family):
        if name_of(f) == name:
            return f
    return None


def loadable_families(doc):
    """The families already loaded that have at least one type, by name."""
    fams = []
    for f in DB.FilteredElementCollector(doc).OfClass(DB.Family):
        try:
            if f.IsInPlace or not list(f.GetFamilySymbolIds()):
                continue
        except Exception:
            continue
        fams.append(f)
    fams.sort(key=lambda f: name_of(f).lower())
    return fams


# -- Entries and units ---------------------------------------------------------

class Entry(object):
    """One in-place family and the instances of it that are being replaced.

    instances: the ones to replace (all of them from the list, only the
    selected or pasted ones otherwise). all_count: how many the family has in
    the model, so the family is only deleted when none is left.
    """

    def __init__(self, family, instances, all_count=None):
        self.family = family
        self.instances = instances
        self.source = instances[0]       # the instance its geometry is read from
        self.all_count = all_count if all_count is not None else len(instances)
        self.key = id_val(family.Id)
        self.name = name_of(family)
        try:
            self.category = family.FamilyCategory
        except Exception:
            self.category = None
        try:
            self.category_name = self.category.Name
        except Exception:
            self.category_name = u'No category'
        self.box = bbox_of(self.source)
        self.n_solids = 0
        self.meshes = 0
        self.skip = u''          # why this family cannot be converted
        self.sig = None          # shape signature, None when unreadable


class Unit(object):
    """One shape: every in-place family that is a copy of it.

    placements: [(entry, turn in radians, origin)], the first being the family
    the geometry is read from. `turn` carries the representative onto that
    entry; `origin` is where a family built from the representative has its
    origin so that it lands on the entry's first instance.

    included: None for every placement, else the set of entry keys that take
    part in this run (the copies the user left unticked are out). The
    representative still gives the geometry even when it is out.
    """

    def __init__(self, rep):
        self.rep = rep
        origin = ref_point(rep.box) if rep.box is not None else None
        self.placements = [(rep, 0.0, origin)]
        self.included = None
        self.note = u''
        self.name = u''

    @property
    def active(self):
        """The placements that take part in this run."""
        if self.included is None:
            return list(self.placements)
        return [p for p in self.placements if p[0].key in self.included]

    @property
    def entries(self):
        return [p[0] for p in self.active]

    @property
    def lead(self):
        """The first family taking part: what the unit is called."""
        act = self.active
        return act[0][0] if act else self.rep

    @property
    def skip(self):
        return self.rep.skip

    def instance_count(self):
        return sum(len(e.instances) for e in self.entries)


def restrict(unit, keys):
    """A copy of the unit that only covers the entries whose key is in `keys`,
    or None when none of them is. Same representative, so the family is still
    built from the same geometry."""
    out = Unit(unit.rep)
    out.placements = list(unit.placements)
    out.note = unit.note
    out.included = set(p[0].key for p in unit.placements if p[0].key in keys)
    if not out.included:
        return None
    return out


def entries_from_instances(instances, catalogue):
    """One Entry per family of these instances, in the order met."""
    order = []
    by_key = {}
    for fi in instances:
        key = id_val(fi.Symbol.Family.Id)
        if key not in by_key:
            by_key[key] = []
            order.append(key)
        by_key[key].append(fi)
    out = []
    for key in order:
        family = by_key[key][0].Symbol.Family
        total = len(catalogue[key][1]) if key in catalogue else None
        out.append(Entry(family, by_key[key], total))
    return out


def entries_from_catalogue(catalogue):
    """One Entry per in-place family of the model, every instance included."""
    entries = [Entry(f, i) for f, i in catalogue.values() if i]
    entries.sort(key=lambda e: (e.category_name.lower(), stem(e.name).lower(),
                                e.name.lower()))
    return entries


# -- Reading shapes ------------------------------------------------------------

def collect_solids(element):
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


def sign(entry):
    """Read the geometry of one family: whether it can be converted at all,
    and its signature. The signature does not change when the shape is moved,
    rotated or mirrored: category, solid count, face count, edge count, total
    volume (3 decimals) and total surface area (2 decimals)."""
    if entry.box is None:
        entry.skip = u"no bounding box, so there is no reliable origin"
        return
    solids, meshes = collect_solids(entry.source)
    entry.meshes = meshes
    entry.n_solids = len(solids)
    if not solids:
        entry.skip = u"no solid geometry (lines, symbolic or mesh-only)"
        return
    try:
        entry.sig = (entry.category_name, len(solids),
                     sum(sd.Faces.Size for sd in solids),
                     sum(sd.Edges.Size for sd in solids),
                     round(sum(sd.Volume for sd in solids), 3),
                     round(sum(sd.SurfaceArea for sd in solids), 2))
    except Exception:
        entry.sig = None


def _shape_data(entry):
    """What the comparison needs of one family: its vertices, the volume
    centroid and its horizontal edges as (length, direction), longest first.
    None when it cannot be read or is too big to compare."""
    solids, _meshes = collect_solids(entry.source)
    if not solids:
        return None
    verts = []
    horizontal = []
    weight = 0.0
    cx = cy = cz = 0.0
    try:
        for solid in solids:
            vol = solid.Volume
            c = solid.ComputeCentroid()
            cx += c.X * vol
            cy += c.Y * vol
            cz += c.Z * vol
            weight += vol
            for edge in solid.Edges:
                crv = edge.AsCurve()
                a = crv.GetEndPoint(0)
                b = crv.GetEndPoint(1)
                verts.append((a.X, a.Y, a.Z))
                verts.append((b.X, b.Y, b.Z))
                if isinstance(crv, DB.Line):
                    dx, dy, dz = b.X - a.X, b.Y - a.Y, b.Z - a.Z
                    length = math.sqrt(dx * dx + dy * dy)
                    if length > MIN_EDGE and abs(dz) <= LEVEL_TOL:
                        horizontal.append((length, math.atan2(dy, dx)))
            if len(verts) > VERTEX_LIMIT:
                return None
    except Exception:
        return None
    if weight <= 0:
        return None
    horizontal.sort(reverse=True)
    return {'verts': verts, 'centroid': (cx / weight, cy / weight, cz / weight),
            'horizontal': horizontal, 'grid': None}


def _grid_of(points):
    """Points in a hash of MATCH_TOL-sized cells, for nearest-point checks."""
    grid = {}
    for p in points:
        key = (int(math.floor(p[0] / MATCH_TOL)), int(math.floor(p[1] / MATCH_TOL)),
               int(math.floor(p[2] / MATCH_TOL)))
        grid.setdefault(key, []).append(p)
    return grid


def _has_near(grid, x, y, z):
    ix = int(math.floor(x / MATCH_TOL))
    iy = int(math.floor(y / MATCH_TOL))
    iz = int(math.floor(z / MATCH_TOL))
    limit = MATCH_TOL * MATCH_TOL
    for i in (ix - 1, ix, ix + 1):
        for j in (iy - 1, iy, iy + 1):
            for k in (iz - 1, iz, iz + 1):
                for p in grid.get((i, j, k), ()):
                    if ((p[0] - x) ** 2 + (p[1] - y) ** 2 +
                            (p[2] - z) ** 2) <= limit:
                        return True
    return False


def _turned(point, centre, angle, target):
    """`point`, turned by `angle` about the vertical through `centre`, then
    moved so `centre` lands on `target`."""
    ca, sa = math.cos(angle), math.sin(angle)
    dx, dy = point[0] - centre[0], point[1] - centre[1]
    return (target[0] + dx * ca - dy * sa,
            target[1] + dx * sa + dy * ca,
            target[2] + point[2] - centre[2])


def _candidate_angles(rep, mem):
    """Angles to try, in order: the one that lines the longest horizontal
    edge of the representative up with each equally long edge of the member,
    each followed by +90, +180 and +270 degrees, then 0/90/180/270."""
    full = 2.0 * math.pi
    out = []

    def add(angle):
        angle = angle % full
        for other in out:
            d = abs(angle - other)
            if min(d, full - d) < 1e-4:
                return
        out.append(angle)

    if rep['horizontal'] and mem['horizontal']:
        top_len, top_dir = rep['horizontal'][0]
        ties = []
        for length, direction in mem['horizontal']:
            if length < top_len - MATCH_TOL:
                break
            if length <= top_len + MATCH_TOL:
                ties.append(direction)
        for direction in ties[:MAX_EDGE_TRIES]:
            for k in range(4):
                add(direction - top_dir + k * math.pi / 2.0)
    for k in range(4):
        add(k * math.pi / 2.0)
    return out


def _vertices_match(rep, mem, angle):
    """True when turning the representative by `angle` and moving it onto the
    member puts every vertex within MATCH_TOL of a vertex of the other, both
    ways round."""
    if mem['grid'] is None:
        mem['grid'] = _grid_of(mem['verts'])
    moved = []
    for v in rep['verts']:
        q = _turned(v, rep['centroid'], angle, mem['centroid'])
        if not _has_near(mem['grid'], q[0], q[1], q[2]):
            return False
        moved.append(q)
    back = _grid_of(moved)
    for v in mem['verts']:
        if not _has_near(back, v[0], v[1], v[2]):
            return False
    return True


def _find_turn(rep, mem):
    """The turn about Z (radians) that carries the representative onto the
    member, or None when there is none: a mirrored copy, a tilted one, or a
    shape that only looked the same."""
    for angle in _candidate_angles(rep, mem):
        if _vertices_match(rep, mem, angle):
            return angle if angle <= math.pi else angle - 2.0 * math.pi
    return None


def build_units(entries, tick=None):
    """Group the families by signature, then confirm each candidate against
    the group's representative by its geometry. Whatever does not match
    becomes a unit of its own, so it never gets a wrong shape. A family that
    cannot be read (entry.skip) is a unit of its own too, flagged."""
    by_sig = {}
    order = []
    units = []
    for e in entries:
        if e.skip:
            units.append(Unit(e))
            continue
        if e.sig not in by_sig:
            by_sig[e.sig] = []
            order.append(e.sig)
        by_sig[e.sig].append(e)

    for sig in order:
        pending = list(by_sig[sig])
        later_round = False
        while pending:
            rep = pending.pop(0)
            unit = Unit(rep)
            units.append(unit)
            if tick:
                tick(rep)
            if later_round:
                unit.note = (u"Its shape signature matched other families, but "
                             u"its geometry did not line up with them (mirrored, "
                             u"tilted or just different), so it is its own shape.")
            if not pending:
                break
            rep_shape = _shape_data(rep) if sig is not None else None
            if rep_shape is None:
                for other in pending:
                    nxt = Unit(other)
                    nxt.note = (u"Could not be compared with the families that "
                                u"share its signature, so it is its own shape.")
                    units.append(nxt)
                    if tick:
                        tick(other)
                break
            leftover = []
            origin = ref_point(rep.box)
            origin = (origin.X, origin.Y, origin.Z)
            for other in pending:
                if tick:
                    tick(other)
                mem_shape = _shape_data(other)
                angle = _find_turn(rep_shape, mem_shape) if mem_shape else None
                if angle is None:
                    leftover.append(other)
                    continue
                # Where the new family's origin goes so the copy lands exactly
                # on the member: the origin, turned and moved like everything else.
                q = _turned(origin, rep_shape['centroid'], angle,
                            mem_shape['centroid'])
                unit.placements.append((other, angle, DB.XYZ(q[0], q[1], q[2])))
            pending = leftover
            later_round = True
    return units


# -- Targets: where each original is ---------------------------------------------

class Target(object):
    """One in-place instance to replace.

    point: where a family built from the unit's representative has its origin
    (new-family path). turn: radians the instance is turned from the
    representative. oriented: False when the instance is a further instance of
    its family whose box differs from the family's first one, so it was
    probably rotated or mirrored and `turn` is a guess.
    """

    def __init__(self, entry, fi, point, turn, oriented):
        self.entry = entry
        self.fi = fi
        self.point = point
        self.turn = turn
        self.oriented = oriented


def unit_targets(unit):
    """-> (targets, warnings): every instance of the unit with its origin and
    turn. A further instance of a family goes where the family's first one is,
    moved by the difference of their boxes; when the boxes differ in size it is
    placed at its own box, unturned, and a warning says so."""
    out = []
    warn = []
    for entry, turn, point in unit.active:
        src_id = id_val(entry.source.Id)
        for fi in entry.instances:
            if id_val(fi.Id) == src_id:
                out.append(Target(entry, fi, point, turn, True))
                continue
            bb = bbox_of(fi)
            if bb is None:
                warn.append(u"Element {} has no bounding box - not replaced."
                            .format(id_val(fi.Id)))
                continue
            if (entry.box is not None and point is not None
                    and same_extents(bb, entry.box)):
                moved = DB.XYZ(point.X + bb.Min.X - entry.box.Min.X,
                               point.Y + bb.Min.Y - entry.box.Min.Y,
                               point.Z + bb.Min.Z - entry.box.Min.Z)
                out.append(Target(entry, fi, moved, turn, True))
            else:
                out.append(Target(entry, fi, ref_point(bb), 0.0, False))
    return out, warn


def _new_result(unit):
    return {'unit': unit, 'mode': None, 'name': u'', 'path': u'', 'ok': False,
            'error': u'', 'trace': u'', 'made': 0, 'failed': 0, 'meshes': 0,
            'notes': [], 'warnings': [],
            'counts': {'placed': 0, 'failed': 0, 'rotated': 0, 'deleted': 0,
                       'family_purged': 0},
            'replaced': [],
            'new_ids': [],            # the new instances, for the report's Select / Show
            'given': {'phases': set(), 'worksets': set(), 'options': set(),
                      'unset': set(), 'unjoined': 0, 'joined': 0},
            'suppressed': [],         # Revit warnings dismissed while committing
            'family_type': u''}


def _inherit(doc, new, old, res):
    """Give the new instance what its original has: the phase it was created
    and demolished in (a new instance otherwise takes the view's phase, and the
    default phase filter hides it from a view in another one), its workset
    (otherwise the active workset, which may be hidden or somebody else's) and
    its Comments. Mark is NOT carried: the original still holds that value while
    both exist, and a duplicate Mark raises a warning. Each step is best
    effort; what could not be given goes in res['given']['unset']. Runs inside
    the placement transaction, so before the originals are deleted."""
    given = res['given']
    for bip, tag in ((DB.BuiltInParameter.PHASE_CREATED, u"created phase"),
                     (DB.BuiltInParameter.PHASE_DEMOLISHED, u"demolished phase")):
        try:
            po = old.get_Parameter(bip)
            pn = new.get_Parameter(bip)
            if po is None or pn is None:
                continue
            want = po.AsElementId()
            if pn.AsElementId() != want:
                if pn.IsReadOnly or not pn.Set(want):
                    given['unset'].add(tag)
                    continue
            if want != DB.ElementId.InvalidElementId:
                given['phases'].add(u"{} {}".format(
                    name_of(doc.GetElement(want)),
                    u"(created)" if bip == DB.BuiltInParameter.PHASE_CREATED
                    else u"(demolished)"))
        except Exception:
            given['unset'].add(tag)
    if doc.IsWorkshared:
        try:
            po = old.get_Parameter(DB.BuiltInParameter.ELEM_PARTITION_PARAM)
            pn = new.get_Parameter(DB.BuiltInParameter.ELEM_PARTITION_PARAM)
            want = po.AsInteger()
            if pn.AsInteger() != want:
                if pn.IsReadOnly or not pn.Set(want):
                    raise Exception(u"read-only")
            ws = doc.GetWorksetTable().GetWorkset(old.WorksetId)
            given['worksets'].add(ws.Name)
        except Exception:
            given['unset'].add(u"workset")
    try:
        bip = DB.BuiltInParameter.ALL_MODEL_INSTANCE_COMMENTS
        text = old.get_Parameter(bip).AsString()
        pn = new.get_Parameter(bip)
        if text and pn is not None and not pn.IsReadOnly:
            pn.Set(text)
    except Exception:
        pass
    try:
        opt = old.DesignOption
        if opt is not None and not opt.IsPrimary:
            label = name_of(opt)
            try:
                owner = doc.GetElement(opt.get_Parameter(
                    DB.BuiltInParameter.OPTION_SET_ID).AsElementId())
                label = u"{}: {}".format(name_of(owner), label)
            except Exception:
                pass
            given['options'].add(label)
    except Exception:
        pass


# Set by the tool: 'log' writes a line to the modeless log, 'hide' / 'show' take
# the Working panel (Topmost, so it would cover a Revit dialog) off the screen
# and back.
HOOKS = {'log': None, 'hide': None, 'show': None}


def trace(text):
    try:
        if HOOKS['log'] is not None:
            HOOKS['log'](text)
    except Exception:
        pass


class _Quiet(DB.IFailuresPreprocessor):
    """Dismiss the warnings Revit raises while the replacement commits. A new
    instance sitting on its original, a join that does not intersect and the
    like are warnings Revit may put in a dialog, and the Working panel is
    Topmost: the dialog opened behind it, nobody could answer it, and the
    conversion waited inside Commit for minutes (2026-12-10). Warnings go (their
    text is kept for the report); an error Revit cannot settle is left to it,
    with the panel hidden so the dialog can be seen."""

    def __init__(self, res):
        self.res = res

    def PreprocessFailures(self, accessor):
        try:
            hard = False
            for msg in accessor.GetFailureMessages():
                if msg.GetSeverity() == DB.FailureSeverity.Warning:
                    text = to_text(msg.GetDescriptionText())
                    trace(u"revit warning dismissed: {}".format(text))
                    if text not in self.res['suppressed']:
                        self.res['suppressed'].append(text)
                else:
                    hard = True
                    trace(u"revit ERROR left to the person: {}".format(
                        to_text(msg.GetDescriptionText())))
            accessor.DeleteAllWarnings()
            if hard and HOOKS['hide'] is not None:
                HOOKS['hide']()
        except Exception:
            pass
        return DB.FailureProcessingResult.Continue


def _quiet(t, res):
    """Put the warning-dismissing preprocessor on an open transaction."""
    try:
        opts = t.GetFailureHandlingOptions()
        opts.SetFailuresPreprocessor(_Quiet(res))
        t.SetFailureHandlingOptions(opts)
    except Exception:
        pass


def _joined_ids(doc, element):
    """Ids of the elements this one is joined to (empty when it cannot join)."""
    try:
        return set(id_val(i) for i in DB.JoinGeometryUtils.GetJoinedElements(doc, element))
    except Exception:
        return set()


def _match_joins(doc, pairs, res):
    """Make each new instance's joins the ones its original had. Revit joins a
    new column or wall instance to whatever it overlaps as it is created, and
    the join cuts it (a converted column came out at 53% of its volume), while
    the in-place original had no joins. So: unjoin what the original was not
    joined to; where the original WAS joined, join the new one to the same
    element (or to that element's own replacement). pairs: [(new, original)].
    Needs a regenerate first, since the automatic joins appear then. Runs in
    the placement transaction; every step best effort."""
    if not pairs:
        return
    try:
        doc.Regenerate()
    except Exception:
        pass
    trace(u"joins: regenerated, matching {} instance(s)".format(len(pairs)))
    given = res['given']
    newof = {}
    for new, old in pairs:
        try:
            newof[id_val(old.Id)] = new
        except Exception:
            pass
    for new, old in pairs:
        try:
            had = _joined_ids(doc, old)
            now = _joined_ids(doc, new)
            want = set()
            for j in had:
                other = newof.get(j)
                want.add(id_val(other.Id) if other is not None else j)
            for j in now - want:
                try:
                    other = doc.GetElement(make_eid(j))
                    if other is not None and DB.JoinGeometryUtils.AreElementsJoined(doc, new, other):
                        DB.JoinGeometryUtils.UnjoinGeometry(doc, new, other)
                        given['unjoined'] += 1
                except Exception:
                    pass
            for j in want - now:
                try:
                    other = doc.GetElement(make_eid(j))
                    if other is not None and not DB.JoinGeometryUtils.AreElementsJoined(doc, new, other):
                        DB.JoinGeometryUtils.JoinGeometry(doc, new, other)
                        given['joined'] += 1
                except Exception:
                    pass
        except Exception:
            pass


def _rotate_at(doc, element_id, point, angle):
    axis = DB.Line.CreateBound(point, DB.XYZ(point.X, point.Y, point.Z + 1.0))
    DB.ElementTransformUtils.RotateElement(doc, element_id, axis, angle)


# -- Path A: a new family from the geometry -----------------------------------------

def build_family(app, solids, origin, template, rfa_path, category, keep_category):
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
                bic = bic_of(category)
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
                                     .format(name_of(category) or u'that category'))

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


def _place_new(doc, unit, new_family, res):
    """Place the loadable family on every instance of the unit. Nothing is
    deleted here: that is a separate, asked step (delete_originals)."""
    counts = res['counts']
    symbol_ids = list(new_family.GetFamilySymbolIds())
    if not symbol_ids:
        raise Exception(u"The loaded family came in without a single type.")
    symbol = doc.GetElement(symbol_ids[0])
    res['family_type'] = u"{} : {}".format(name_of(new_family), name_of(symbol))

    targets, warn = unit_targets(unit)
    res['warnings'].extend(warn)
    counts['failed'] += len(warn)

    t = DB.Transaction(doc, "Replace in-place with loadable family")
    t.Start()
    _quiet(t, res)
    trace(u"placement (new family): transaction started, {} target(s)".format(len(targets)))
    try:
        if not symbol.IsActive:
            symbol.Activate()
            doc.Regenerate()
        pairs = []
        for tg in targets:
            try:
                new_inst = doc.Create.NewFamilyInstance(
                    tg.point, symbol, DB.Structure.StructuralType.NonStructural)
                if abs(tg.turn) > 1e-9:
                    _rotate_at(doc, new_inst.Id, tg.point, tg.turn)
                    counts['rotated'] += 1
                _inherit(doc, new_inst, tg.fi, res)
                pairs.append((new_inst, tg.fi))
                counts['placed'] += 1
                res['replaced'].append((tg.entry, tg.fi.Id))
                res['new_ids'].append(new_inst.Id)
                if not tg.oriented:
                    res['warnings'].append(
                        u"Element {} had a different bounding box - it was "
                        u"probably rotated or mirrored, so check its "
                        u"orientation.".format(id_val(tg.fi.Id)))
            except Exception as err:
                counts['failed'] += 1
                res['warnings'].append(u"Element {} could not be replaced: {}"
                                       .format(id_val(tg.fi.Id), err_text(err)))
        trace(u"placement (new family): matching joins")
        _match_joins(doc, pairs, res)
        trace(u"placement (new family): committing")
        t.Commit()
        trace(u"placement (new family): committed")
    except Exception:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        raise


def convert_new(doc, app, unit, new_name, folder, template, keep_category):
    """Build, load and place one loadable family for a unit. Never raises: a
    failure comes back in the result so the next unit can still run."""
    rep = unit.rep
    rfa_path = os.path.join(folder, new_name + u'.rfa')
    res = _new_result(unit)
    res['mode'] = 'new'
    res['name'] = new_name
    res['path'] = rfa_path

    solids, meshes = collect_solids(rep.source)
    res['meshes'] = meshes
    if not solids:
        res['error'] = (u"No solid geometry came back from '{}'. An in-place "
                        u"family made only of lines, symbolic geometry or "
                        u"meshes cannot be rebuilt as a loadable family."
                        .format(rep.name))
        if meshes:
            res['error'] += (u" {} mesh-only piece(s) were found - meshes have "
                             u"no free-form equivalent in the API.".format(meshes))
        return res

    try:
        made, failed, notes = build_family(app, solids, ref_point(rep.box),
                                           template, rfa_path, rep.category,
                                           keep_category)
    except Exception as err:
        res['error'] = (u"The family could not be built, nothing was changed: {}"
                        .format(err_text(err)))
        res['trace'] = to_text(traceback.format_exc())
        return res
    res['made'], res['failed'], res['notes'] = made, failed, notes

    # One undo step for the whole conversion: the load and the placing are
    # two transactions inside this group.
    group = DB.TransactionGroup(doc, "Replace In-Place")
    group.Start()
    try:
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

        new_family = find_family(doc, new_name)
        if not loaded or new_family is None:
            group.RollBack()
            res['error'] = (u"The family was written to {} but Revit did not "
                            u"load it back into the model. Load it by hand and "
                            u"place it yourself.".format(rfa_path))
            return res

        try:
            _place_new(doc, unit, new_family, res)
            res['ok'] = True
        except Exception as err:
            # The family stays loaded, as the report says; only the placing
            # rolled back.
            res['counts']['placed'] = 0
            res['counts']['rotated'] = 0
            res['replaced'] = []
            res['new_ids'] = []
            res['error'] = (u"The .rfa was saved and loaded, but the placing "
                            u"rolled back: {}".format(err_text(err)))
            res['trace'] = to_text(traceback.format_exc())
        group.Assimilate()
    except Exception as err:
        if group.GetStatus() == DB.TransactionStatus.Started:
            group.RollBack()
        res['ok'] = False
        res['counts']['placed'] = 0
        res['replaced'] = []
        res['new_ids'] = []
        res['error'] = u"Unexpected error: {}".format(err_text(err))
        res['trace'] = to_text(traceback.format_exc())
    return res


# -- Path B: a family that is already loaded ----------------------------------------

def _place_centered(doc, symbol, center, angle, calib):
    """Place `symbol` so the centre of its bounding box lands on `center`, then
    turn it by `angle` (radians) about the vertical through there, and put the
    box centre back (an axis-aligned box shifts under rotation). The first
    placement measures where the geometry sits against the family origin
    (calib['offset']); the rest use it. Raises, with the instance deleted, when
    something fails after it exists: its original stays, so it would be a
    duplicate."""
    inst = None
    try:
        if calib['offset'] is None:
            inst = doc.Create.NewFamilyInstance(
                center, symbol, DB.Structure.StructuralType.NonStructural)
            doc.Regenerate()
            c0 = bbox_center(inst)
            if c0 is None:
                raise Exception(u"placed family has no bounding box")
            calib['offset'] = (c0.X - center.X, c0.Y - center.Y, c0.Z - center.Z)
            off = calib['offset']
            DB.ElementTransformUtils.MoveElement(
                doc, inst.Id, DB.XYZ(-off[0], -off[1], -off[2]))
            doc.Regenerate()
        else:
            off = calib['offset']
            inst = doc.Create.NewFamilyInstance(
                DB.XYZ(center.X - off[0], center.Y - off[1], center.Z - off[2]),
                symbol, DB.Structure.StructuralType.NonStructural)
        if abs(angle) > 1e-9:
            _rotate_at(doc, inst.Id, center, angle)
            doc.Regenerate()
            c2 = bbox_center(inst)
            if c2 is not None:
                DB.ElementTransformUtils.MoveElement(
                    doc, inst.Id,
                    DB.XYZ(center.X - c2.X, center.Y - c2.Y, center.Z - c2.Z))
        return inst
    except Exception:
        if inst is not None:
            try:
                doc.Delete(inst.Id)
            except Exception:
                pass
        raise


def convert_existing(doc, unit, symbol, group_degrees, calib):
    """Place a loaded family type on every instance of one unit, each at the
    bounding-box centre of its original and turned by the unit's angle plus the
    turn detected for that copy. Never raises. Nothing is deleted here."""
    res = _new_result(unit)
    res['mode'] = 'existing'
    counts = res['counts']
    base = math.radians(group_degrees)

    targets, warn = unit_targets(unit)
    res['warnings'].extend(warn)
    counts['failed'] += len(warn)

    group = DB.TransactionGroup(doc, "Replace In-Place")
    group.Start()
    try:
        t = DB.Transaction(doc, "Replace In-Place")
        t.Start()
        _quiet(t, res)
        trace(u"placement (loaded family): transaction started, {} target(s)".format(len(targets)))
        try:
            if not symbol.IsActive:
                symbol.Activate()
                doc.Regenerate()
            pairs = []
            for tg in targets:
                center = bbox_center(tg.fi)
                if center is None:
                    counts['failed'] += 1
                    res['warnings'].append(u"Element {} has no bounding box - "
                                           u"not replaced.".format(id_val(tg.fi.Id)))
                    continue
                total = base + tg.turn
                try:
                    new_inst = _place_centered(doc, symbol, center, total, calib)
                except Exception as err:
                    counts['failed'] += 1
                    res['warnings'].append(u"Element {} could not be replaced: {}"
                                           .format(id_val(tg.fi.Id), err_text(err)))
                    continue
                _inherit(doc, new_inst, tg.fi, res)
                pairs.append((new_inst, tg.fi))
                counts['placed'] += 1
                if abs(total) > 1e-9:
                    counts['rotated'] += 1
                res['replaced'].append((tg.entry, tg.fi.Id))
                res['new_ids'].append(new_inst.Id)
                if not tg.oriented:
                    res['warnings'].append(
                        u"Element {} had a different bounding box from the rest "
                        u"of its family - it was probably rotated or mirrored, "
                        u"so check its orientation.".format(id_val(tg.fi.Id)))
            trace(u"placement (loaded family): matching joins")
            _match_joins(doc, pairs, res)
            trace(u"placement (loaded family): committing")
            t.Commit()
            trace(u"placement (loaded family): committed")
        except Exception:
            if t.HasStarted() and not t.HasEnded():
                t.RollBack()
            raise
        group.Assimilate()
        res['ok'] = True
    except Exception as err:
        if group.GetStatus() == DB.TransactionStatus.Started:
            group.RollBack()
        res['ok'] = False
        counts['placed'] = 0
        counts['rotated'] = 0
        res['replaced'] = []
        res['new_ids'] = []
        res['error'] = (u"Nothing was placed, the unit rolled back: {}"
                        .format(err_text(err)))
        res['trace'] = to_text(traceback.format_exc())
    return res


# -- The asked step: delete the originals --------------------------------------------

def delete_originals(doc, res):
    """Delete the originals this unit replaced, then every in-place family left
    with no instance in the model. Fills res['counts'] and res['warnings']."""
    counts = res['counts']
    unit = res['unit']
    if not res['replaced']:
        return
    t = DB.Transaction(doc, "Delete original in-place elements")
    t.Start()
    _quiet(t, res)
    trace(u"delete originals: transaction started")
    try:
        for entry in unit.entries:
            ids = [i for (e, i) in res['replaced'] if e is entry]
            if not ids:
                continue
            deleted_here = 0
            fam_id = entry.family.Id      # read before the family can go
            for eid in ids:
                try:
                    doc.Delete(eid)
                    counts['deleted'] += 1
                    deleted_here += 1
                except Exception:
                    res['warnings'].append(
                        u"Element {} could not be deleted - the new instance is "
                        u"sitting on top of it.".format(id_val(eid)))
            if deleted_here == entry.all_count:
                # Deleting the last instance of an in-place family can take the
                # family with it (it has no life without its element). Asking
                # Revit to delete it again then raised, and the report said it
                # was "still in the model" when it had already gone. Look first.
                try:
                    still = doc.GetElement(fam_id) is not None
                except Exception:
                    still = False
                if not still:
                    counts['family_purged'] += 1
                    continue
                try:
                    doc.Delete(fam_id)
                    counts['family_purged'] += 1
                except Exception as err:
                    res['warnings'].append(
                        u"The in-place family '{}' is still in the model, Revit "
                        u"would not delete it ({}) - purge it by hand."
                        .format(entry.name, err_text(err)))
        trace(u"delete originals: committing")
        t.Commit()
        trace(u"delete originals: committed")
    except Exception as err:
        if t.HasStarted() and not t.HasEnded():
            t.RollBack()
        counts['deleted'] = 0
        counts['family_purged'] = 0
        res['warnings'].append(u"The originals could not be deleted: {}"
                               .format(err_text(err)))


# -- Preview: a 3D review view that feeds the picking window's preview ----------------

def alive(doc, element):
    """True while this element is still in the model (a modeless window can sit
    open while the model changes underneath it)."""
    try:
        if not element.IsValidObject:
            return False
        return doc.GetElement(element.Id) is not None
    except Exception:
        return False


class PreviewNote(Exception):
    """A copy the preview cannot show, with the sentence to put in its place."""


ACCENT = (0xE8, 0x83, 0x3C)       # the /slantis orange: marks the copy being previewed


class Review(object):
    """The 3D view the picking window previews, one copy at a time.

    The view is called REVIEW_VIEW: reused when a 3D view (not a template) with
    that name exists, else made once from the model's 3D view type, and then
    deleted by finish() because this run made it. It is never made active: the
    window hosts it in a PreviewControl. The copy is not isolated (a temporary
    isolate makes the preview draw Revit's cyan frame and label): a tight
    section box frames it and a graphic override paints it in the accent
    orange, the neighbours inside the box staying as context. Every method
    that touches the model runs in a valid API context (the picking window gets
    one through an ExternalEvent) and in a short transaction of its own.
    """

    def __init__(self, doc):
        self.doc = doc
        self.view = None
        self.created = False      # this run made the view
        self.painted = []         # ElementIds carrying the override right now
        self._solid = None
        self._prepared = False

    def _find(self):
        for v in DB.FilteredElementCollector(self.doc).OfClass(DB.View3D):
            try:
                if not v.IsTemplate and v.Name == REVIEW_VIEW:
                    return v
            except Exception:
                pass
        return None

    def _create(self):
        vft = None
        for vt in DB.FilteredElementCollector(self.doc).OfClass(DB.ViewFamilyType):
            try:
                if vt.ViewFamily == DB.ViewFamily.ThreeDimensional:
                    vft = vt
                    break
            except Exception:
                pass
        if vft is None:
            raise Exception(u"This model has no 3D view type to make the preview "
                            u"view from.")
        t = DB.Transaction(self.doc, "Create preview view")
        t.Start()
        try:
            view = DB.View3D.CreateIsometric(self.doc, vft.Id)
            view.Name = REVIEW_VIEW
            t.Commit()
        except Exception:
            if t.HasStarted() and not t.HasEnded():
                t.RollBack()
            raise
        self.created = True
        return view

    def ensure_view(self):
        if self.view is None:
            self.view = self._find() or self._create()
        return self.view

    def _solid_fill(self):
        """The id of the solid drafting fill pattern, or None."""
        if self._solid is None:
            self._solid = False
            for fp in DB.FilteredElementCollector(self.doc).OfClass(DB.FillPatternElement):
                try:
                    pat = fp.GetFillPattern()
                    if pat.IsSolidFill and pat.Target == DB.FillPatternTarget.Drafting:
                        self._solid = fp.Id
                        break
                except Exception:
                    pass
        return self._solid or None

    def _accent(self):
        """The override that paints a copy orange: lines and a solid surface."""
        color = DB.Color(*ACCENT)
        ogs = DB.OverrideGraphicSettings()
        ogs.SetProjectionLineColor(color)
        ogs.SetCutLineColor(color)
        solid = self._solid_fill()
        if solid is not None:
            ogs.SetSurfaceForegroundPatternId(solid)
            ogs.SetSurfaceForegroundPatternColor(color)
            ogs.SetCutForegroundPatternId(solid)
            ogs.SetCutForegroundPatternColor(color)
        return ogs

    # Model categories that are not geometry: hidden in the review view next to
    # every annotation category, so only the building shows.
    _NOT_GEOMETRY = (
        "OST_VolumeOfInterest", "OST_Levels", "OST_Grids", "OST_CLines",
        "OST_ReferenceLines", "OST_SectionBox", "OST_Cameras", "OST_Viewers",
        "OST_Rooms", "OST_Areas", "OST_MEPSpaces", "OST_MEPSpaceSeparationLines",
        "OST_RoomSeparationLines", "OST_AreaSchemeLines", "OST_PointClouds",
        "OST_Sheets", "OST_ElevationMarks", "OST_SectionHeads", "OST_CalloutHeads",
    )

    def _tidy_view(self, view):
        """Once per run, inside the preview transaction: hide the annotation
        categories and the model ones that are not geometry, and set Fine detail
        and the Hidden Line style (a flat orange fill reads best against
        outlined neighbours). Each step is best effort."""
        hide = []
        try:
            for cat in self.doc.Settings.Categories:
                try:
                    if cat.CategoryType == DB.CategoryType.Annotation:
                        hide.append(cat.Id)
                except Exception:
                    pass
        except Exception:
            pass
        for name in self._NOT_GEOMETRY:
            bic = getattr(DB.BuiltInCategory, name, None)
            if bic is None:
                continue
            try:
                cat = DB.Category.GetCategory(self.doc, bic)
                if cat is not None:
                    hide.append(cat.Id)
            except Exception:
                pass
        for cid in hide:
            try:
                if view.CanCategoryBeHidden(cid):
                    view.SetCategoryHidden(cid, True)
            except Exception:
                pass
        try:
            view.DetailLevel = DB.ViewDetailLevel.Fine
        except Exception:
            pass
        try:
            view.DisplayStyle = DB.DisplayStyle.HLR
        except Exception:
            pass

    def _design_option_note(self, instances):
        """The sentence for a copy in a secondary design option, or None. A view
        has no API setting to show a given option (the API only reads the
        active one), and a new 3D view draws the main model and the primary
        options only."""
        for fi in instances:
            try:
                opt = fi.DesignOption
                if opt is None or opt.IsPrimary:
                    continue
                set_name = u""
                try:
                    par = opt.get_Parameter(DB.BuiltInParameter.OPTION_SET_ID)
                    owner = self.doc.GetElement(par.AsElementId())
                    set_name = name_of(owner)
                except Exception:
                    pass
                label = (u"{}: {}".format(set_name, name_of(opt)) if set_name
                         else name_of(opt))
                return (u"This copy is in design option {}, which the preview "
                        u"cannot show.".format(label))
            except Exception:
                continue
        return None

    def _show_all_filter(self):
        """A phase filter that shows every phase status (demolished included),
        found by what it does and not by its name, which is translated."""
        statuses = (DB.ElementOnPhaseStatus.Future, DB.ElementOnPhaseStatus.Temporary,
                    DB.ElementOnPhaseStatus.New, DB.ElementOnPhaseStatus.Existing,
                    DB.ElementOnPhaseStatus.Demolished, DB.ElementOnPhaseStatus.Past)
        for pf in DB.FilteredElementCollector(self.doc).OfClass(DB.PhaseFilter):
            try:
                if all(pf.GetPhaseStatusPresentation(st) != DB.PhaseStatusPresentation.DontShow
                       for st in statuses):
                    return pf.Id
            except Exception:
                pass
        return None

    def _reveal(self, view, instances):
        """So the copy can be seen in a new 3D view: its workset visible, the
        view in the phase the copy was created in, and a phase filter that shows
        everything (a demolished copy is hidden by the default one). Returns
        what had to change, for the log."""
        changed = []
        if self.doc.IsWorkshared:
            seen = set()
            for fi in instances:
                try:
                    wid = fi.WorksetId
                    if id_val(wid) in seen:
                        continue
                    seen.add(id_val(wid))
                    if view.GetWorksetVisibility(wid) != DB.WorksetVisibility.Visible:
                        view.SetWorksetVisibility(wid, DB.WorksetVisibility.Visible)
                        changed.append(u"workset")
                except Exception:
                    pass
        try:
            phase = instances[0].CreatedPhaseId
            par = view.get_Parameter(DB.BuiltInParameter.VIEW_PHASE)
            if (phase != DB.ElementId.InvalidElementId and par is not None
                    and not par.IsReadOnly and par.AsElementId() != phase):
                par.Set(phase)
                changed.append(u"phase")
        except Exception:
            pass
        try:
            fid = self._show_all_filter()
            par = view.get_Parameter(DB.BuiltInParameter.VIEW_PHASE_FILTER)
            if (fid is not None and par is not None and not par.IsReadOnly
                    and par.AsElementId() != fid):
                par.Set(fid)
                changed.append(u"phase filter")
        except Exception:
            pass
        return changed

    def _unpaint(self, view):
        blank = DB.OverrideGraphicSettings()
        for eid in self.painted:
            try:
                view.SetElementOverrides(eid, blank)
            except Exception:
                pass       # the element is gone: nothing to reset
        self.painted = []

    def show(self, instances):
        """Frame these instances with a tight section box and paint them
        orange, resetting the copy shown before, in one short transaction.
        Raises with a readable message when Revit will not."""
        note = self._design_option_note(instances)
        if note:
            raise PreviewNote(note)
        view = self.ensure_view()
        mode = DB.TemporaryViewMode.TemporaryHideIsolate
        changes = []
        t = DB.Transaction(self.doc, "Preview in-place copy")
        t.Start()
        try:
            # A template on the review view could hide the copy's category.
            try:
                if view.ViewTemplateId != DB.ElementId.InvalidElementId:
                    view.ViewTemplateId = DB.ElementId.InvalidElementId
            except Exception:
                pass
            # A view left isolated by an earlier version of the tool.
            try:
                if view.IsInTemporaryViewMode(mode):
                    view.DisableTemporaryViewMode(mode)
            except Exception:
                pass
            if not self._prepared:
                self._tidy_view(view)
            changes = self._reveal(view, instances)
            self._unpaint(view)
            box = self._box_around(instances)
            if box is not None:
                try:
                    view.SetSectionBox(box)
                    view.IsSectionBoxActive = True
                except Exception:
                    pass
            ogs = self._accent()
            for fi in instances:
                view.SetElementOverrides(fi.Id, ogs)
                self.painted.append(fi.Id)
            t.Commit()
            self._prepared = True
        except Exception:
            if t.HasStarted() and not t.HasEnded():
                t.RollBack()
            self.painted = []
            raise
        return changes

    def _box_around(self, instances, pad=1.0):
        """The model-space box of these instances, padded on every side."""
        lo = hi = None
        for fi in instances:
            try:
                bb = fi.get_BoundingBox(None)
            except Exception:
                bb = None
            if bb is None:
                continue
            if lo is None:
                lo = [bb.Min.X, bb.Min.Y, bb.Min.Z]
                hi = [bb.Max.X, bb.Max.Y, bb.Max.Z]
            else:
                lo = [min(lo[0], bb.Min.X), min(lo[1], bb.Min.Y), min(lo[2], bb.Min.Z)]
                hi = [max(hi[0], bb.Max.X), max(hi[1], bb.Max.Y), max(hi[2], bb.Max.Z)]
        if lo is None:
            return None
        box = DB.BoundingBoxXYZ()
        box.Min = DB.XYZ(lo[0] - pad, lo[1] - pad, lo[2] - pad)
        box.Max = DB.XYZ(hi[0] + pad, hi[1] + pad, hi[2] + pad)
        return box

    def clear(self):
        """Reset the override and put the section box away, on a view that was
        already in the model. One short transaction."""
        if self.view is None:
            return
        view = self.view
        t = DB.Transaction(self.doc, "Clear in-place preview")
        t.Start()
        try:
            self._unpaint(view)
            try:
                view.IsSectionBoxActive = False
            except Exception:
                pass
            t.Commit()
        except Exception:
            if t.HasStarted() and not t.HasEnded():
                t.RollBack()

    def finish(self):
        """Leave the model as found: the view goes if this run made it, else its
        override and section box are cleared. The PreviewControl must be
        disposed first. Never raises."""
        if self.view is None:
            return
        done = False
        if self.created:
            t = DB.Transaction(self.doc, "Remove preview view")
            t.Start()
            try:
                self.doc.Delete(self.view.Id)
                t.Commit()
                done = True
            except Exception:
                if t.HasStarted() and not t.HasEnded():
                    t.RollBack()
        if not done:
            try:
                self.clear()
            except Exception:
                pass
        self.view = None
        self.painted = []

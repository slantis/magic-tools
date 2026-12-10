# -*- coding: utf-8 -*-
__title__ = "Unplaced\nRooms"
__author__ = "slantis"
__doc__ = "Finds all unplaced or not-enclosed rooms and lists them in one table. Unplaced rooms have no location point. Not-enclosed rooms are placed but have 0 area, usually because walls are not properly bounding them. Pick rows and hit Select in Revit to act on them."

from pyrevit import revit, DB, script

from slantisui import ui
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


    def _id_val(eid):
        # ElementId value compat Revit 2022-2026 (IntegerValue removed in 2026)
        try:
            return eid.Value
        except AttributeError:
            return eid.IntegerValue


    doc   = revit.doc
    uidoc = revit.uidoc

    # Collect all rooms
    all_rooms = list(
        DB.FilteredElementCollector(doc)
        .OfCategory(DB.BuiltInCategory.OST_Rooms)
        .WhereElementIsNotElementType()
    )

    unplaced     = []
    not_enclosed = []

    for r in all_rooms:
        try:
            loc = r.Location
            if loc is None:
                unplaced.append(r)
            elif r.Area == 0:
                not_enclosed.append(r)
        except Exception:
            unplaced.append(r)

    total = len(unplaced) + len(not_enclosed)

    if total == 0:
        ui.alert("No unplaced or not-enclosed rooms found. Model is clean!",
                 title="Unplaced Rooms")
        script.exit()


    def get_room_info(r):
        try:
            number = r.get_Parameter(DB.BuiltInParameter.ROOM_NUMBER).AsString() or "---"
        except Exception:
            number = "---"
        try:
            name = r.get_Parameter(DB.BuiltInParameter.ROOM_NAME).AsString() or "---"
        except Exception:
            name = "---"
        try:
            level = doc.GetElement(r.LevelId)
            level_name = level.Name if level else "---"
        except Exception:
            level_name = "---"
        return number, name, level_name


    # One table with an Issue column instead of the two markdown tables the Noir
    # version printed: the same split reads as a sort or a filter here.
    rows = []
    for issue, group in (("Unplaced", unplaced), ("Not enclosed", not_enclosed)):
        for r in sorted(group, key=lambda x: _id_val(x.Id)):
            number, name, level = get_room_info(r)
            rows.append([issue, number, name, level, _id_val(r.Id)])

    picked = ui.show_table(
        rows,
        [("Issue", 130), ("Number", 110), ("Name", "2*"), ("Level", "1.4*"),
         ("Element ID", 110)],
        title="Unplaced Rooms",
        subtitle=u"{} room(s) to fix  •  unplaced have no location, not-enclosed have 0 area".format(total),
        summary=u"{} unplaced   |   {} not enclosed".format(len(unplaced), len(not_enclosed)),
        width=880, height=560, context=doc.Title,
        action_text=u"Select in Revit",
    )

    if picked:
        from System.Collections.Generic import List
        ids = List[DB.ElementId]()
        for r in picked:
            ids.Add(_make_eid(int(r[4])))
        uidoc.Selection.SetElementIds(ids)
        # No ShowElements here: an unplaced room cannot be brought into view, and
        # the call would throw on exactly the rows this tool is about.

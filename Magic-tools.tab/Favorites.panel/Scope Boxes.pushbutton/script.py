# -*- coding: utf-8 -*-
__title__ = "Scope\nBoxes"
__doc__ = "Finds the scope boxes no element uses (nothing in the model has them in its Scope Box parameter), lists them and deletes them after you confirm. Scope boxes still in use are never touched."


from pyrevit import revit, DB, script

from slantisui import ui
import usage

with usage.tool_run(__file__) as run:

    doc = revit.doc

    # ------------------------------------------------
    # Collect all Scope Boxes
    # ------------------------------------------------
    scope_boxes = DB.FilteredElementCollector(doc) \
        .OfCategory(DB.BuiltInCategory.OST_VolumeOfInterest) \
        .WhereElementIsNotElementType() \
        .ToElements()

    if not scope_boxes:
        ui.alert("No Scope Boxes found.", title="Scope Boxes")
        script.exit()

    # ------------------------------------------------
    # Collect all elements
    # ------------------------------------------------
    elements = DB.FilteredElementCollector(doc) \
        .WhereElementIsNotElementType() \
        .ToElements()

    used_scopebox_ids = set()

    # Built-in parameters first (language independent): views use
    # VIEWER_VOLUME_OF_INTEREST_CROP, grids/levels/ref planes use
    # DATUM_VOLUME_OF_INTEREST. The name lookup stays as a fallback.
    SCOPE_BOX_PARAMS = [
        DB.BuiltInParameter.VIEWER_VOLUME_OF_INTEREST_CROP,
        DB.BuiltInParameter.DATUM_VOLUME_OF_INTEREST,
    ]


    def scope_box_params(el):
        for bip in SCOPE_BOX_PARAMS:
            p = el.get_Parameter(bip)
            if p:
                yield p
        p = el.LookupParameter("Scope Box")
        if p:
            yield p


    for el in elements:
        for param in scope_box_params(el):
            if param.StorageType == DB.StorageType.ElementId:
                sb_id = param.AsElementId()
                if sb_id != DB.ElementId.InvalidElementId:
                    used_scopebox_ids.add(sb_id)

    # ------------------------------------------------
    # Find unused Scope Boxes
    # ------------------------------------------------
    unused_scope_boxes = [
        sb for sb in scope_boxes if sb.Id not in used_scopebox_ids
    ]

    if not unused_scope_boxes:
        ui.alert("All Scope Boxes are in use.", title="Scope Boxes")
        script.exit()

    # ------------------------------------------------
    # Split: what Revit lets us delete vs. what it doesn't
    # (pinned, inside a group, owned by another user...)
    # ------------------------------------------------
    def skip_reason(sb):
        if sb.Pinned:
            return "pinned"
        if sb.GroupId != DB.ElementId.InvalidElementId:
            return "inside a group"
        if not DB.DocumentValidation.CanDeleteElement(doc, sb.Id):
            return "Revit does not allow deleting it"
        return None


    deletable = []
    blocked = []
    for sb in unused_scope_boxes:
        reason = skip_reason(sb)
        if reason:
            blocked.append((sb.Name, reason))
        else:
            deletable.append(sb)


    def blocked_lines():
        return "\n".join(["- {} ({})".format(n, r) for n, r in blocked])


    if not deletable:
        ui.alert("No unused Scope Box can be deleted:\n\n" + blocked_lines(),
                 title="Scope Boxes")
        script.exit()

    # ------------------------------------------------
    # Confirm delete
    # ------------------------------------------------
    msg = "Unused Scope Boxes:\n\n"
    msg += "\n".join(["- {}".format(sb.Name) for sb in deletable])
    if blocked:
        msg += "\n\nThese will be skipped:\n\n" + blocked_lines()
    msg += "\n\nDelete them?"

    if not ui.confirm(msg, title="Scope Boxes", yes_text="Delete",
                      width=600, height=400, context=doc.Title):
        script.exit()

    # ------------------------------------------------
    # Delete one by one, so a single failure never stops the rest
    # ------------------------------------------------
    deleted = 0
    with revit.Transaction("Delete Unused Scope Boxes"):
        for sb in deletable:
            name = sb.Name
            try:
                doc.Delete(sb.Id)
                deleted += 1
            except Exception:
                run.error()
                blocked.append((name, "Revit refused the delete"))

    result = "{} Scope Boxes deleted.".format(deleted)
    if blocked:
        result += "\n\nNot deleted:\n\n" + blocked_lines()
    ui.alert(result, title="Scope Boxes")

# -*- coding: utf-8 -*-
__doc__ = "Finds Group Types (Model and Detail) that have only one placed instance, ungroups that instance and deletes the lonely Group Type. No elements are deleted - group members are released in place."
"""Purges lonely groups: ungroups single-instance groups and removes the orphan group type."""
__title__ = 'Purge\nLonely Groups'
__author__ = 'slantis'

from pyrevit import revit, DB, script

from slantisui import ui
import usage

with usage.tool_run(__file__) as run:

    def _id_val(eid):
        # ElementId value compat Revit 2022-2026 (IntegerValue removed in 2026)
        try:
            return eid.Value
        except AttributeError:
            return eid.IntegerValue


    doc = revit.doc


    def collect_group_instances(document):
        """Return all placed Group instances (model + detail)."""
        return list(
            DB.FilteredElementCollector(document)
              .OfClass(DB.Group)
              .WhereElementIsNotElementType()
              .ToElements()
        )


    def find_lonely_groups(document):
        """
        Build a map { GroupTypeId : [instance, ...] } and return only the
        types with exactly one instance.
        Returns a list of tuples: (group_instance, group_type_id, type_name, kind)
        where kind is 'Model' or 'Detail'.
        """
        by_type = {}
        for g in collect_group_instances(document):
            try:
                tid = g.GetTypeId()
                if tid is None or tid == DB.ElementId.InvalidElementId:
                    continue
                by_type.setdefault(_id_val(tid), []).append(g)
            except Exception:
                pass

        lonely = []
        for _, instances in by_type.items():
            if len(instances) != 1:
                continue
            g = instances[0]
            gtype = document.GetElement(g.GetTypeId())
            if gtype is None:
                continue
            try:
                name = DB.Element.Name.__get__(gtype)
            except Exception:
                name = '<unnamed>'
            # detail groups have category OST_IOSDetailGroups
            try:
                cat_id = _id_val(gtype.Category.Id) if gtype.Category else 0
            except Exception:
                cat_id = 0
            kind = 'Detail' if cat_id == int(DB.BuiltInCategory.OST_IOSAttachedDetailGroups) \
                              or cat_id == int(DB.BuiltInCategory.OST_IOSDetailGroups) \
                              else 'Model'
            lonely.append((g, gtype.Id, name, kind))
        return lonely


    # --- Collect ---
    lonely = find_lonely_groups(doc)

    if not lonely:
        ui.alert('No lonely groups found. Every group type has 2+ instances.',
                 title='Purge Lonely Groups')
        script.exit()

    # Sort: Model first, then Detail, alphabetical within kind
    lonely.sort(key=lambda r: (0 if r[3] == 'Model' else 1, r[2].lower()))

    preview_lines = [u'[{0}] {1}'.format(kind, name) for _, _, name, kind in lonely[:15]]
    preview = u'\n  • '.join(preview_lines)
    if len(lonely) > 15:
        preview += u'\n  • ... and {0} more'.format(len(lonely) - 15)

    confirm = ui.confirm(
        u'Found {0} lonely group(s):\n\n  • {1}\n\n'
        u'They will be ungrouped (members stay in place) and the empty group '
        u'types will be deleted.\n\nProceed?'.format(len(lonely), preview),
        title='Purge Lonely Groups'
    )
    if not confirm:
        script.exit()

    # --- Execute ---
    ungrouped     = []
    deleted_types = []
    failed        = []

    with revit.Transaction('Purge Lonely Groups'):
        for group, type_id, type_name, kind in lonely:
            try:
                # Ungroup the single instance - members are released, not deleted
                try:
                    group.UngroupMembers()
                except Exception as e_ung:
                    # If the group is already gone or pinned in a strange way, record and continue
                    failed.append((type_name, kind, 'Ungroup failed: ' + str(e_ung)))
                    continue
                ungrouped.append((type_name, kind))

                # Delete the now-unused group type (may already be auto-purged by Revit)
                try:
                    if doc.GetElement(type_id) is not None:
                        doc.Delete(type_id)
                    deleted_types.append((type_name, kind))
                except Exception as e_del:
                    failed.append((type_name, kind, 'Type delete failed: ' + str(e_del)))
            except Exception as e:
                failed.append((type_name, kind, str(e)))

    # --- Final report ---
    lines = []
    lines.append(u'✅  UNGROUPED  ({0})'.format(len(ungrouped)))
    lines.append(u'-' * 60)
    if ungrouped:
        for name, kind in ungrouped:
            lines.append(u'  • [{0}] {1}'.format(kind, name))
    else:
        lines.append(u'  (none)')

    lines.append(u'')
    lines.append(u'🗑️  GROUP TYPES DELETED  ({0})'.format(len(deleted_types)))
    lines.append(u'-' * 60)
    if deleted_types:
        for name, kind in deleted_types:
            lines.append(u'  • [{0}] {1}'.format(kind, name))
    else:
        lines.append(u'  (none)')

    if failed:
        run.error()
        lines.append(u'')
        lines.append(u'❌  FAILED  ({0})'.format(len(failed)))
        lines.append(u'-' * 60)
        for name, kind, err in failed:
            lines.append(u'  • [{0}] {1}  —  {2}'.format(kind, name, err))

    ui.show_report(
        text     = u'\n'.join(lines),
        title    = u'Purge Lonely Groups',
        subtitle = u'{0} group(s) ungrouped  •  {1} type(s) removed'.format(
            len(ungrouped), len(deleted_types)
        ),
        summary  = (u'✅ {0}    ❌ {1}'.format(len(ungrouped), len(failed))
                    if failed else u'✅ {0}'.format(len(ungrouped))),
        context  = doc.Title,
    )

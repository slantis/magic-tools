# -*- coding: utf-8 -*-
__doc__ = "Purges all Parameter Filters that are not applied to any view or view template. Identifies unused filters and deletes them after confirmation."
"""Purges all view filters that are not applied to any view or view template."""
__title__ = 'Purge\nFilters'
__author__ = 'slantis'

from pyrevit import revit, DB, script

from slantisui import ui
import usage

with usage.tool_run(__file__) as run:

    doc = revit.doc

    def get_all_filters(document):
        """Return all ParameterFilterElement ids in the document."""
        return DB.FilteredElementCollector(document)\
                 .OfClass(DB.ParameterFilterElement)\
                 .ToElements()

    def get_used_filter_ids(document):
        """Return a set of filter ElementIds that are applied to at least one view."""
        used_ids = set()
        views = DB.FilteredElementCollector(document)\
                  .OfClass(DB.View)\
                  .ToElements()
        for view in views:
            try:
                for fid in view.GetFilters():
                    used_ids.add(fid)
            except Exception:
                pass
        return used_ids

    # --- Collect data ---
    all_filters = get_all_filters(doc)
    used_ids    = get_used_filter_ids(doc)

    unused = [f for f in all_filters if f.Id not in used_ids]

    if not unused:
        ui.alert('No unused filters found. Your project is already clean!',
                 title='Purge Unused Filters')
        script.exit()

    # --- Snapshot names & ids BEFORE any transaction ---
    # Accessing .Name or .Id inside a transaction after deletion invalidates the object.
    unused_info  = [(f.Id, f.Name) for f in unused]
    unused_names = sorted([name for _, name in unused_info])

    preview = u'\n  • '.join(unused_names[:15])
    if len(unused_names) > 15:
        preview += u'\n  • ... and {} more'.format(len(unused_names) - 15)

    confirm = ui.confirm(
        u'Found {} unused filter(s):\n\n  • {}\n\nProceed with deletion?'.format(
            len(unused_info), preview
        ),
        title='Purge Unused Filters'
    )

    if not confirm:
        script.exit()

    # --- Delete by ElementId only (never touch the element object again) ---
    deleted = []
    failed  = []

    with revit.Transaction('Purge Unused Filters'):
        for fid, fname in unused_info:
            try:
                doc.Delete(fid)
                deleted.append(fname)
            except Exception as e:
                failed.append((fname, str(e)))

    # --- Final report ---
    lines = []
    lines.append(u'✅  DELETED  ({})'.format(len(deleted)))
    lines.append(u'-' * 60)
    if deleted:
        for name in sorted(deleted):
            lines.append(u'  • ' + name)
    else:
        lines.append(u'  (none)')

    if failed:
        run.error()
        lines.append(u'')
        lines.append(u'❌  COULD NOT DELETE  ({})'.format(len(failed)))
        lines.append(u'-' * 60)
        for name, err in failed:
            lines.append(u'  • {}  —  {}'.format(name, err))

    ui.show_report(
        text     = u'\n'.join(lines),
        title    = u'Purge Unused Filters',
        subtitle = u'{} of {} unused filter(s) deleted'.format(
            len(deleted), len(unused_info)
        ),
        summary  = (u'✅ {}    ❌ {}'.format(len(deleted), len(failed))
                    if failed else u'✅ {}'.format(len(deleted))),
    )

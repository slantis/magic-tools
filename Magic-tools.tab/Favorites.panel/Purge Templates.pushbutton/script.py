# -*- coding: utf-8 -*-
__doc__ = "Purges all view templates that are not assigned to any view. Identifies templates not referenced by any view and deletes them after confirmation."
"""Purges all view templates that are not assigned to any view."""
__title__ = 'Purge\nTemplates'
__author__ = 'slantis'

from pyrevit import revit, DB, script

from slantisui import ui
import usage

with usage.tool_run(__file__) as run:

    doc = revit.doc

    def get_all_templates(document):
        """Return all views that are marked as view templates."""
        return DB.FilteredElementCollector(document)\
                 .OfClass(DB.View)\
                 .ToElements()

    def get_used_template_ids(document):
        """Return a set of ElementIds of view templates assigned to at least one view."""
        used_ids = set()
        all_views = DB.FilteredElementCollector(document)\
                      .OfClass(DB.View)\
                      .ToElements()
        for view in all_views:
            if view.IsTemplate:
                continue
            try:
                tid = view.ViewTemplateId
                if tid and tid != DB.ElementId.InvalidElementId:
                    used_ids.add(tid)
            except Exception:
                pass
        return used_ids

    # --- Collect data ---
    all_views = get_all_templates(doc)
    templates = [v for v in all_views if v.IsTemplate]
    used_ids  = get_used_template_ids(doc)

    unused = [t for t in templates if t.Id not in used_ids]

    if not unused:
        ui.alert('No unused view templates found. Your project is already clean!',
                 title='Purge Unused View Templates')
        script.exit()

    # --- Snapshot names & ids BEFORE any transaction ---
    unused_info  = [(t.Id, t.Name) for t in unused]
    unused_names = sorted([name for _, name in unused_info])

    preview = u'\n  • '.join(unused_names[:15])
    if len(unused_names) > 15:
        preview += u'\n  • ... and {} more'.format(len(unused_names) - 15)

    confirm = ui.confirm(
        u'Found {} unused view template(s):\n\n  • {}\n\nProceed with deletion?'.format(
            len(unused_info), preview
        ),
        title='Purge Unused View Templates'
    )

    if not confirm:
        script.exit()

    # --- Delete by ElementId only ---
    deleted = []
    failed  = []

    with revit.Transaction('Purge Unused View Templates'):
        for tid, tname in unused_info:
            try:
                doc.Delete(tid)
                deleted.append(tname)
            except Exception as e:
                failed.append((tname, str(e)))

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
        title    = u'Purge Unused View Templates',
        subtitle = u'{} of {} unused template(s) deleted'.format(
            len(deleted), len(unused_info)
        ),
        summary  = (u'✅ {}    ❌ {}'.format(len(deleted), len(failed))
                    if failed else u'✅ {}'.format(len(deleted))),
        context  = doc.Title,
    )

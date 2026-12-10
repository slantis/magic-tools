# -*- coding: utf-8 -*-
"""What a Manage tool could not change because it sits inside a group, as lines
of plain text for ui.show_report.

Shared by Manage Filled Regions, Manage Text Types and Manage Line Styles. Each
passes the TypeInfo-like objects it already keeps: `name`, `n_grouped`,
`group_ids` (outermost group ElementIds) and `by_group` (group id int -> the
ElementIds of its elements). The report dialog does not wrap, so every line is
kept short by hand, and its text is selectable: the ids can be copied into
Revit's Select by ID.
"""

from slantisui import ui

GROUP_CAP = 60   # groups listed per type
ID_CAP    = 10   # element ids listed per group


def _eid(element_id):
    # Revit 2026 removed ElementId.IntegerValue in favour of .Value
    try:
        return element_id.Value
    except AttributeError:
        return element_id.IntegerValue


def _view_name(doc, el_id):
    try:
        view = doc.GetElement(doc.GetElement(el_id).OwnerViewId)
        return view.Name if view is not None else u""
    except Exception:
        return u""


def kept_lines(doc, kept, noun):
    """kept: [(info, target name)]. noun: what the elements are, plural form,
    e.g. u"text note(s)"."""
    lines = []
    for src, tgt_name in sorted(kept, key=lambda x: x[0].name.lower()):
        lines.append(u"{} {} of \"{}\" could not be changed to \"{}\":".format(
            src.n_grouped, noun, src.name, tgt_name))
        for gid in src.group_ids[:GROUP_CAP]:
            el_ids = src.by_group.get(_eid(gid), [])
            try:
                gname = doc.GetElement(gid).Name
            except Exception:
                gname = u""
            line = u"    - group \"{}\" (ID {})".format(gname, _eid(gid))
            vname = _view_name(doc, el_ids[0]) if el_ids else u""
            if vname:
                line += u", view: {}".format(vname)
            lines.append(line)
            ids = u", ".join(unicode(_eid(e)) for e in el_ids[:ID_CAP])
            if len(el_ids) > ID_CAP:
                ids += u" and {} more".format(len(el_ids) - ID_CAP)
            lines.append(u"        {} {}, ID {}".format(len(el_ids), noun, ids))
        hidden = len(src.group_ids) - min(len(src.group_ids), GROUP_CAP)
        if hidden > 0:
            lines.append(u"    - and {} more group(s)".format(hidden))
        lines.append(u"  \"{}\" was kept because those still use it.".format(src.name))
        lines.append(u"")

    if kept:
        lines.append(u"Revit only lets you change elements inside a group in Edit Group mode.")
        lines.append(u"In the tool, expand the group list of each type, press Edit in group,")
        lines.append(u"change it there, then Rescan model and merge again.")
        lines.append(u"")
    return lines


def show(title, summary, lines, context=u""):
    """The merge result: the plain alert when nothing needs the user, the
    scrollable report with `lines` under the summary when something does."""
    details = u"\n".join(lines).strip()
    if not details:
        ui.alert(u"Merge applied.\n\n{}".format(summary), title=title)
        return
    ui.show_report(u"{}\n\n{}".format(summary, details), title=title,
                   subtitle=u"Merge applied, with items that need you",
                   summary=summary.replace(u"\n", u"   |   "),
                   width=760, height=460, context=context)


def failed_lines(failed, noun):
    """failed: [(name, reason)]. noun: e.g. u"type(s)"."""
    if not failed:
        return []
    lines = [u"Could not delete {} {}:".format(len(failed), noun)]
    for name, err in failed:
        lines.append(u"    - {}: {}".format(name, err))
    lines.append(u"")
    return lines

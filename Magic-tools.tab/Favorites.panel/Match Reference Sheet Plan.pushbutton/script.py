# -*- coding: utf-8 -*-
__title__ = "Match Reference\nSheet Plan"
__doc__ = ("Makes plan sheets look like a reference plan sheet that is already right. "
           "Works on sheets that hold one plan view (floor, ceiling, structural or "
           "area plan; legends and schedules do not count). Pick the reference, tick "
           "the sheets to match, and each one gets the reference's crop (or scope box), "
           "the same spot on the sheet, the same title position and the north arrow "
           "where the reference has it. Compare previews every change without changing "
           "anything; Apply does it in one undoable step. Plans at another scale or "
           "turned differently, and split crops, are skipped and reported.")
__author__ = "slantis"

import traceback

from slantisui import ui
import usage

import clr
clr.AddReference("PresentationFramework")
clr.AddReference("PresentationCore")
clr.AddReference("WindowsBase")

from System import String
from System.Collections.Generic import List
from System.Collections.ObjectModel import ObservableCollection
from System.Windows import RoutedEventHandler, Thickness, Visibility
from System.Windows.Controls import CheckBox as WpfCheckBox

from pyrevit import revit, script, DB

import refsheet
import refsheet_ui
# Under rocket mode the engine is shared and keeps lib modules between clicks:
# reload so an edit to lib/ is picked up without restarting Revit.
reload(refsheet)
reload(refsheet_ui)

with usage.tool_run(__file__) as run:
    try:
        # Captured here, before any transaction: after the first commit __revit__ (and
        # with it revit.doc) can come back as None.
        doc = revit.doc
        uidoc = revit.uidoc

        TITLE = refsheet_ui.TITLE

        # Only sheets that hold one plan view take part: one
        # floor, ceiling, structural or area plan, and nothing else but legends and
        # schedules, which do not count and are never touched. So there is nothing to
        # pair: the reference's plan goes onto each ticked sheet's plan.
        kinds = {}
        sheets = []
        n_other = 0
        for _s in refsheet.list_sheets(doc):
            _slots_s = refsheet.sheet_slots(doc, _s)
            _k = refsheet.plan_kind(doc, _s)
            if _k is None or len(_slots_s) != 1:
                n_other += 1
                continue
            kinds[refsheet._id_val(_s.Id)] = _k
            sheets.append(_s)
        if len(sheets) < 2:
            ui.alert(u"This tool works on sheets that hold one plan view (floor, ceiling, structural "
                     u"or area plan), and this model needs at least two of them: a reference and one "
                     u"to match.", title=TITLE)
            script.exit()


        def _sheet_label(s):
            return u"{} - {}".format(s.SheetNumber, s.Name)


        by_label = {}
        labels = List[String]()
        for s in sheets:
            lab = _sheet_label(s)
            by_label[lab] = s
            labels.Add(lab)


        start_note = [None]   # why the active sheet could not be the reference


        def _start_sheet():
            """The active sheet, or the sheet of the one selected viewport. A sheet
            without a plan view is not offered, and the status says why."""
            cand = None
            v = doc.ActiveView
            if isinstance(v, DB.ViewSheet):
                cand = v
            else:
                try:
                    ids = list(uidoc.Selection.GetElementIds())
                    if len(ids) == 1:
                        el = doc.GetElement(ids[0])
                        if isinstance(el, DB.Viewport):
                            cand = doc.GetElement(el.SheetId)
                except Exception:
                    cand = None
            if cand is None:
                return None
            if _sheet_label(cand) in by_label:
                return _sheet_label(cand)
            start_note[0] = (u"{} cannot be the reference: this tool works on sheets that hold one "
                             u"plan view. Pick a sheet with a single floor, ceiling, structural or "
                             u"area plan.".format(cand.SheetNumber))
            return None


        win, c = refsheet_ui.build_window()
        cmbRef = c["cmbRef"]
        lblScale = c["lblScale"]
        gridSheets = c["gridSheets"]
        lblStatus = c["lblStatus"]
        btnAll = c["btnAll"]
        txtFind = c["txtFind"]
        lblFindHint = c["lblFindHint"]
        pnlKinds = c["pnlKinds"]
        lblHidden = c["lblHidden"]

        sheet_items = ObservableCollection[object]()
        gridSheets.ItemsSource = sheet_items
        cmbRef.ItemsSource = labels

        state = {
            "ref": None,         # refsheet.Reference
            "rows": {},          # sheet id value -> SheetRow, for this reference
            "applied": None,     # results of Apply, shown after the window closes
        }
        slot_cache = {}


        def _sid(sheet):
            return refsheet._id_val(sheet.Id)


        def _slots(sheet):
            k = _sid(sheet)
            if k not in slot_cache:
                slot_cache[k] = refsheet.sheet_slots(doc, sheet)
            return slot_cache[k]


        def _status(text):
            lblStatus.Text = text


        def _status_now(text):
            """Set the status and paint it before a slow read: after a rollback the
            first read of a sheet regenerates it, and without this the window looks
            frozen with the old text."""
            _status(text)
            try:
                from System import Action
                from System.Windows.Threading import DispatcherPriority
                # Render, not Background: Background waits for every idle job queued
                # in Revit's dispatcher, which took over a minute on a big model.
                win.Dispatcher.Invoke(DispatcherPriority.Render, Action(lambda: None))
            except Exception:
                pass


        # ---------------------------------------------------------------------------
        #  Lists
        # ---------------------------------------------------------------------------

        def _listed():
            """The sheets that can take the reference, in sheet order: one plan view
            at the reference's scale (at another scale the same spot on the sheet is
            another spot in the model, so those are not even listed). The
            search does not count here: it only hides rows from view."""
            ref = state["ref"]
            if ref is None:
                return []
            ref_scale = ref.slots[0].view.Scale if ref.slots else None
            out = []
            state["other_scale"] = 0
            for sh in sheets:
                if _sid(sh) == _sid(ref.sheet):
                    continue
                num = sh.SheetNumber
                if _slots(sh)[0].view.Scale != ref_scale:
                    state["other_scale"] += 1
                    continue
                row = state["rows"].get(_sid(sh))
                if row is None:
                    kind = kinds[_sid(sh)][0]
                    views = u"  ·  ".join(sl.view_name for sl in _slots(sh))
                    # Listed unticked: the kind chips, the
                    # search and Select all tick them.
                    row = refsheet_ui.SheetRow(sh, num, sh.Name, False, kind, views)
                    state["rows"][_sid(sh)] = row
                out.append(row)
            return out


        def _found(row):
            q = (txtFind.Text or u"").strip().lower()
            return not q or q in row.Sheet.lower() or q in (row.View or u"").lower()


        def _fill():
            """Put the listed rows that match the search into the grid, and redraw
            the kind chips. Re-adding is also what redraws the ticks."""
            listed = _listed()
            sheet_items.Clear()
            for row in listed:
                if _found(row):
                    sheet_items.Add(row)
            _draw_kinds(listed)
            hidden = len(listed) - sheet_items.Count
            notes = []
            if hidden:
                notes.append(u"{} listed sheet(s) hidden by the search.".format(hidden))
            if state.get("other_scale"):
                notes.append(u"{} sheet(s) at another scale are not listed.".format(state["other_scale"]))
            if n_other:
                notes.append(u"{} sheet(s) are not listed: they hold no plan view, or more than one "
                             u"view.".format(n_other))
            lblHidden.Text = u" ".join(notes)


        def _draw_kinds(listed):
            pnlKinds.Children.Clear()
            for k in refsheet.PLAN_KINDS:
                label = k[1]
                rows = [r for r in listed if r._kind == label]
                if not rows:
                    continue
                n_on = len([r for r in rows if r.Checked])
                cb = WpfCheckBox()
                try:
                    cb.Style = win.FindResource("BrandCheck")
                except Exception:
                    pass
                cb.Content = u"{}  {}".format(label, len(rows))
                cb.Tag = label
                cb.Margin = Thickness(0, 0, 16, 4)
                cb.IsChecked = True if n_on == len(rows) else (False if n_on == 0 else None)
                cb.ToolTip = (u"{} of {} ticked. Click to {} them all."
                              .format(n_on, len(rows), u"untick" if n_on == len(rows) else u"tick"))
                cb.Click += on_kind
                pnlKinds.Children.Add(cb)


        def on_kind(s, e):
            label = s.Tag
            rows = [r for r in _listed() if r._kind == label]
            turn_on = not all(r.Checked for r in rows)
            for r in rows:
                r.Checked = turn_on
            _fill()
            rebuild_pairs()


        def refresh_sheets(s=None, e=None):
            _fill()
            rebuild_pairs()


        def on_find(s, e):
            lblFindHint.Visibility = (Visibility.Collapsed if txtFind.Text
                                      else Visibility.Visible)
            _fill()
            rebuild_pairs()


        def _ticked():
            return [r for r in sheet_items if r.Checked]


        def rebuild_pairs():
            """After the ticks change: the button text and the status. Each ticked
            sheet's views are paired with the reference's on their own, in _jobs
            (with one view per sheet there is nothing to pair, so there is one
            list and no pair table)."""
            ticked = _ticked()
            btnAll.Content = (u"Clear all" if sheet_items.Count and len(ticked) == sheet_items.Count
                              else u"Select all")
            if state["ref"] is None:
                return
            _status(u"{} sheet(s) ticked. Compare to preview the changes; nothing has been changed yet."
                    .format(len(ticked)))


        def on_ref(s=None, e=None):
            lab = cmbRef.SelectedItem
            if lab is None:
                return
            sheet = by_label.get(u"{}".format(lab))
            # No _status_now here: picking reads only viewports now, and the forced
            # repaint it does waited over a minute behind Revit's own queue on a
            # large model.
            try:
                ref = refsheet.Reference(doc, sheet)
            except Exception as ex:
                ui.alert(u"Could not read the reference sheet: {}".format(refsheet._msg(ex)), title=TITLE)
                return
            state["ref"] = ref
            state["rows"] = {}
            win.FindName("__slui_subtitle__").Text = u"Reference: {}".format(_sheet_label(sheet))
            lblScale.Text = refsheet.scale_label(ref.slots[0].view) if ref.slots else u""
            # The Crop tick says what it will copy: scope box, drawn outline or
            # rectangle (and why nothing, when the reference's crop is off or split).
            chkCrop = win.FindName("chkCrop")
            kind, text = refsheet.crop_kind(doc, ref.slots[0]) if ref.slots else (u"", u"Crop")
            chkCrop.Content = text
            chkCrop.IsEnabled = kind not in (u"off", u"split")
            refresh_sheets()
            if not ref.slots:
                _status(u"The reference sheet has no views to copy (legends are left out).")
            # What the reference's views can hand over (crop off, unreadable views) is
            # measured and said on Compare, not here: picking stays instant.


        def on_check(s, e):
            # CheckBox.ClickEvent, not Checked/Unchecked: those also fire while WPF
            # renders virtualized rows.
            _draw_kinds(_listed())
            rebuild_pairs()


        def on_all(s, e):
            turn_on = not (sheet_items.Count and all(r.Checked for r in sheet_items))
            for r in list(sheet_items):
                r.Checked = turn_on
            _fill()   # re-add so the ticks redraw, and the chips with them
            rebuild_pairs()


        # ---------------------------------------------------------------------------
        #  Compare and Apply
        # ---------------------------------------------------------------------------

        def _opts():
            return {
                "position": bool(win.FindName("chkPosition").IsChecked),
                "crop": bool(win.FindName("chkCrop").IsChecked) and win.FindName("chkCrop").IsEnabled,
                "title": bool(win.FindName("chkTitle").IsChecked),
                "north": bool(win.FindName("chkNorth").IsChecked),
            }


        def _jobs():
            """One engine job per ticked sheet: its views paired with the
            reference's (detail number, then the only one of its view type, then the
            only view left). A view with no pair is left alone and reported."""
            ref = state["ref"]
            out = []
            for row in _ticked():
                sh = row._sheet
                pairs, ref_left, other_left = refsheet.pair_viewports(ref.slots, _slots(sh))
                out.append(refsheet.Job(sh, [(ref.by_id[a.id], b, rung) for a, b, rung in pairs],
                                        other_left))
            return out


        def _check_ready():
            if state["ref"] is None:
                ui.alert(u"Pick the reference sheet first.", title=TITLE)
                return None
            opts = _opts()
            if not any(opts.values()):
                ui.alert(u"Tick at least one thing to copy.", title=TITLE)
                return None
            _status_now(u"Measuring the reference sheet...")   # first ask measures it
            jobs = _jobs()
            if not jobs:
                ui.alert(u"Tick at least one sheet with views to match.", title=TITLE)
                return None
            return opts, jobs


        def _fmt_move(moved):
            if moved is None:
                return u""
            return u'{:.2f}"'.format(moved)


        def _tone(status):
            if status == u"fail":
                return refsheet_ui.TONE_FAIL
            if status in (u"skip", u"warn"):
                return refsheet_ui.TONE_SKIP
            return refsheet_ui.TONE_OK


        def _tally(results):
            # matched = something actually changed; "already matches" is not counted
            n_ok = sum(1 for r in results if r.status == u"ok" and r.changed and r.vp_id is not None)
            n_skip = sum(1 for r in results if r.status == u"skip")
            n_fail = sum(1 for r in results if r.status == u"fail")
            return n_ok, n_skip, n_fail


        # A titleblock warning (other type) tints the row like a skip.
        _RANK = {u"fail": 3, u"skip": 2, u"warn": 2, u"ok": 1}


        _ASPECTS = (u"position", u"crop", u"title", u"north")
        _WORDS = {u"moved": u"moved", u"title": u"moved", u"title line": u"line length",
                  u"viewport type": u"viewport type", u"crop": u"copied"}


        def _inch(x):
            return u'{:.2f}"'.format(x)


        def _per_sheet(results, opts):
            """sheet number -> {position, crop, title, north, note, status}: one row
            per sheet, one column per check. A check that was
            off reads "-"; one that changed nothing reads "matches"; NOTE keeps what
            is about the whole sheet (skipped, titleblock, pins)."""
            by_sheet = {}
            for res in results:
                by_sheet.setdefault(res.sheet, []).append(res)
            out = {}
            for num, mine in by_sheet.items():
                cell = dict((a, u"") for a in _ASPECTS)
                notes = []
                views = [r for r in mine if r.vp_id is not None]
                arrows = [r for r in mine if r.what == u"(north arrow)"]
                others = [r for r in mine if r.vp_id is None and r.what != u"(north arrow)"]
                whole = False
                for r in views:
                    if r.status in (u"skip", u"fail") and not any(r.parts.get(a) for a in _ASPECTS[:3]):
                        whole = True
                    for a in _ASPECTS[:3]:
                        words = []
                        for w in r.parts.get(a, []):
                            w = _WORDS.get(w, w)
                            if w == u"moved" and a == u"position" and r.moved is not None:
                                w = u"moved " + _inch(r.moved)
                            if w not in words:
                                words.append(w)
                        if words:
                            cell[a] = u", ".join(words)
                    notes += r.parts.get(None, [])
                for r in arrows:
                    if r.changed and r.moved is not None:
                        cell[u"north"] = u"moved " + _inch(r.moved)
                    elif r.status == u"ok":
                        cell[u"north"] = cell[u"north"] or u"matches"
                    else:
                        cell[u"north"] = r.text
                for r in others:
                    notes.append(r.text)
                for a in _ASPECTS:
                    if not opts.get(a):
                        cell[a] = u"-"
                    elif whole:
                        cell[a] = cell[a] or u"-"
                    elif not cell[a]:
                        cell[a] = u"none on the sheet" if a == u"north" else u"matches"
                worst = max([_RANK.get(r.status, 1) for r in mine])
                cell[u"status"] = [k for k, v in _RANK.items() if v == worst][0]
                cell[u"note"] = u"; ".join(n for n in notes if n != u"was pinned, pinned again")
                out[num] = cell
            return out


        def on_compare(s, e):
            ready = _check_ready()
            if ready is None:
                return
            opts, jobs = ready
            _status_now(u"Measuring the reference and working out the changes...")
            try:
                results = refsheet.run(doc, state["ref"], jobs, opts, commit=False)
            except Exception as ex:
                ui.alert(u"The preview could not run, and nothing was changed: {}".format(refsheet._msg(ex)),
                         title=TITLE)
                return
            summary = _per_sheet(results, opts)
            for row in state["rows"].values():
                row.show(summary.get(row.Number))
                cell = summary.get(row.Number)
                row.Tone = _tone(cell[u"status"]) if cell else refsheet_ui.TONE_IDLE
            _fill()   # re-add the rows so RESULT redraws
            n_ok, n_skip, n_fail = _tally(results)
            text = (u"Preview: {} view(s) would change, {} skipped, {} failing. Nothing was changed."
                    .format(n_ok, n_skip, n_fail))
            if doc.IsWorkshared:
                # not verified: a rolled-back edit may still leave the elements
                # borrowed by this user, so say it rather than let it surprise
                text += u" Compare borrows the elements it checks until you sync."
            warns = state["ref"].warnings()
            if warns:
                text = u"Reference: " + u"; ".join(warns) + u". " + text
            _status(text)


        def on_apply(s, e):
            ready = _check_ready()
            if ready is None:
                return
            opts, jobs = ready
            _status_now(u"Applying...")
            try:
                results = refsheet.run(doc, state["ref"], jobs, opts, commit=True)
            except Exception as ex:
                ui.alert(u"Nothing was changed: {}".format(refsheet._msg(ex)), title=TITLE)
                return
            state["applied"] = (results, len(jobs), opts)
            win.Close()


        cmbRef.SelectionChanged += on_ref
        txtFind.TextChanged += on_find
        btnAll.Click += on_all
        gridSheets.AddHandler(WpfCheckBox.ClickEvent, RoutedEventHandler(on_check), True)
        c["btnCompare"].Click += on_compare
        c["btnApply"].Click += on_apply
        c["btnClose"].Click += lambda s, e: win.Close()

        start = _start_sheet()
        if start is not None:
            cmbRef.SelectedItem = start   # fires on_ref
        else:
            _status(start_note[0] or u"Pick the reference sheet to start.")

        win.ShowDialog()

        # The window is closed: safe to open the report now.
        if state["applied"] is not None:
            results, n_sheets, opts = state["applied"]
            n_ok, n_skip, n_fail = _tally(results)
            problems = [r for r in results if r.status == u"fail"
                        or (r.status == u"skip" and (u"worksharing" in r.text
                                                     or u"sync first" in r.text))]
            if problems:
                lines = [u"{}  {}: {}".format(r.sheet, r.what, r.text) for r in problems[:15]]
                if len(problems) > 15:
                    lines.append(u"... and {} more, in the report.".format(len(problems) - 15))
                ui.alert(u"\n".join(lines), title=TITLE,
                         context=u"These could not be changed. Everything else was applied.")
            # One row per sheet; the reference view is the same for all, so it goes
            # in the subtitle.
            summary = _per_sheet(results, opts)
            sheet_by_num = dict((sh.SheetNumber, sh) for sh in sheets)
            rows = []
            for num in sorted(summary):
                cell = summary[num]
                sh = sheet_by_num.get(num)
                views = u", ".join(sl.view_name for sl in _slots(sh)) if sh is not None else u""
                rows.append((num, views, cell[u"position"], cell[u"crop"], cell[u"title"],
                             cell[u"north"], cell[u"note"]))
            ref = state["ref"]
            ref_view = ref.slots[0].view_name if ref.slots else u""
            picked = ui.show_table(
                rows,
                [("SHEET", 80), ("VIEW", "1.3*"), ("POSITION", 110), ("CROP", "*"), ("TITLE", 130),
                 ("NORTH ARROW", 120), ("NOTE", "1.3*")],
                title=TITLE,
                subtitle=u"Matched to {} ({}) - one Ctrl+Z undoes all of it".format(ref.number, ref_view),
                summary=u"{} sheet(s) matched   |   {} skipped   |   {} failed".format(
                    n_ok, n_skip, n_fail),
                action_text=u"Open sheet",
                width=1280, height=560)
            if picked:
                sh = sheet_by_num.get(picked[0][0])
                if sh is not None:
                    try:
                        uidoc.RequestViewChange(sh)
                    except Exception:
                        try:
                            uidoc.ActiveView = sh
                        except Exception as ex:
                            ui.alert(u"Could not open {}: {}".format(sh.SheetNumber, refsheet._msg(ex)),
                                     title=TITLE)
    except Exception:
        run.error()
        traceback.print_exc()

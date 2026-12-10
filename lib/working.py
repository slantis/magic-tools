# -*- coding: utf-8 -*-
"""Working: the load panel of Magic Tools, in place of pyRevit's bar over Revit.

A central card with the cat at work on the left and, on the right, the tool's name, what
it is doing, a bar, the count and (if the tool allows it) Cancel.

DROP-IN FOR ui.ProgressBar. Same calls (title with {value}/{max_value}, cancelled,
indeterminate, update_progress, reset, `with`), so moving a tool over is one line:

    import working
    with working.Working(title=u"Scan Model", tool=u"Scan Model", pose="inspect",
                         cancellable=True) as pb:
        for i, el in enumerate(els):
            if pb.cancelled:
                break
            pb.say(u"Reading {0}".format(el.Name))     # what it is doing, in words
            pb.update_progress(i + 1, len(els))

THREADS. By default the panel lives on Revit's own UI thread and repaints on each
update_progress, with the same per-tick pump pyRevit uses: between two ticks it is a still
picture. `threaded=True` gives it a thread of its own (STA, its own Dispatcher.Run) so the
cat keeps breathing during a long call, but a WPF window on its own thread inside Revit has
crashed Revit (wpfgfx_cor3.dll), so it is off unless a tool asks for it. If the panel
cannot be shown there is no panel and the tool goes on: a missing bar costs nothing, a dead
tool costs the whole result.

NO REVIT CALLS. pyRevit's bar re-anchors over Revit on every tick through HOST_APP.uiapp,
which is None after the first Transaction of a run. This panel centres itself with
WindowStartupLocation.CenterScreen and makes no Revit API call at all.
"""
import os
import re
import threading
import time

import clr
clr.AddReference('PresentationFramework')
clr.AddReference('PresentationCore')
clr.AddReference('WindowsBase')

from System import Action, TimeSpan, Uri, UriKind
from System.Threading import ApartmentState, ManualResetEvent, Thread, ThreadStart
from System.Windows import (CornerRadius, Duration, FontWeights, GridLength, HorizontalAlignment,
                            Point, ResizeMode, SizeToContent, TextTrimming, TextWrapping, Thickness,
                            VerticalAlignment, Window, WindowStartupLocation, WindowStyle)
from System.Windows.Controls import (Border, Button, ColumnDefinition, Grid, Image, StackPanel,
                                     TextBlock)
from System.Windows.Media import (Brushes, Color, ColorConverter, RenderOptions,
                                  BitmapScalingMode, ScaleTransform, SolidColorBrush, Stretch,
                                  TranslateTransform)
from System.Windows.Media.Animation import (DoubleAnimation, EasingMode, QuadraticEase,
                                            RepeatBehavior)
from System.Windows.Media.Effects import DropShadowEffect
from System.Windows.Media.Imaging import BitmapCacheOption, BitmapImage
from System.Windows.Threading import Dispatcher, DispatcherPriority

HERE = os.path.dirname(os.path.abspath(__file__))
MASCOT_DIR = os.path.join(HERE, 'mascot')   # the same folder toolinfo points at

# The job -> the pose. A tool names the job, never a file, so swapping a pose is one line here.
POSES = {
    'inspect': 'inspect.png',    # looking closely: reading or comparing
    'tidy': 'tidy.png',          # deleting, resizing, purging
    'pack': 'pack.png',          # exporting, linking, placing, converting
    'failed': 'failed.png',
}
POSES['scan'], POSES['clean'], POSES['build'] = POSES['inspect'], POSES['tidy'], POSES['pack']  # aliases
# The line under the tool's name when the tool only gave a title with no words of its own.
SAY = {
    'inspect': u"Looking through the model",
    'tidy': u"Tidying up",
    'pack': u"Putting it together",
}
SAY['scan'], SAY['clean'], SAY['build'] = SAY['inspect'], SAY['tidy'], SAY['pack']
_SEP = u' -:'           # what joins a title's parts: space, hyphen, colon
_MID_COUNTER = re.compile(u'\\s*\\b\\d+\\s*/\\s*\\d+\\b')
_COUNTER = re.compile(u'^\\s*(\\d+|\\{\\w+\\})\\s*(/|of)\\s*(\\d+|\\{\\w+\\})\\s*([-:]\\s*)?')

# /slantis light (slantisui.ui): the panel is drawn in code, so the tokens are named here.
WHITE, CARD_BD, TRACK = u'#FFFFFF', u'#ECE9E4', u'#ECE9E4'
TEXT, TEXT_DIM, TEXT_HIDDEN, ACCENT = u'#202022', u'#77736C', u'#8A857D', u'#E8833C'


def _quiet(fn):
    try:
        fn()
    except Exception:
        pass


def _brush(hexstr):
    b = SolidColorBrush(ColorConverter.ConvertFromString(hexstr))
    b.Freeze()
    return b


def _bitmap(path, px):
    """Decoded once and the file closed (OnLoad), frozen like everything the panel builds."""
    if not path or not os.path.isfile(path):
        return None
    image = BitmapImage()
    image.BeginInit()
    image.UriSource = Uri(path, UriKind.Absolute)
    image.CacheOption = BitmapCacheOption.OnLoad
    image.DecodePixelWidth = int(px)
    image.EndInit()
    image.Freeze()
    return image


def pose_path(pose):
    if pose and os.path.isabs(pose):
        return pose
    path = os.path.join(MASCOT_DIR, POSES.get(pose, pose or POSES['scan']))
    # A pose that never reached this install still shows the cat, never an empty card.
    return path if os.path.isfile(path) else os.path.join(MASCOT_DIR, POSES['scan'])


def _text(size, color, bold=False, wrap=True):
    t = TextBlock()
    t.FontSize = size
    t.Foreground = _brush(color)
    if bold:
        t.FontWeight = FontWeights.SemiBold
    if wrap:
        t.TextWrapping = TextWrapping.Wrap
    return t


class _Bar(object):
    """8px track and fill, with an indeterminate sweep. Width in DIPs, fixed."""

    def __init__(self, width, height=8):
        self.width = width
        self.root = Grid()
        self.root.Width, self.root.Height = width, height
        self.root.ClipToBounds = True
        track = Border()
        track.Background = _brush(TRACK)
        track.CornerRadius = CornerRadius(height / 2.0)
        self.fill = Border()
        self.fill.Background = _brush(ACCENT)
        self.fill.CornerRadius = CornerRadius(height / 2.0)
        self.fill.HorizontalAlignment = HorizontalAlignment.Left
        self.fill.Width = 0
        self.root.Children.Add(track)
        self.root.Children.Add(self.fill)
        self._sweeping = False

    def set(self, frac):
        self.stop_sweep()
        self.fill.Width = max(0.0, min(1.0, frac)) * self.width

    def sweep(self):
        if self._sweeping:
            return
        self._sweeping = True
        self.fill.Width = self.width * 0.28
        tt = TranslateTransform()
        self.fill.RenderTransform = tt
        anim = DoubleAnimation(-self.width * 0.3, self.width, Duration(TimeSpan.FromMilliseconds(1300)))
        anim.RepeatBehavior = RepeatBehavior.Forever
        tt.BeginAnimation(TranslateTransform.XProperty, anim)

    def stop_sweep(self):
        if not self._sweeping:
            return
        self._sweeping = False
        self.fill.RenderTransform = None


def _breathe(image):
    """A slow breath: 1.6% taller and back, from the feet. Only visible on the own thread."""
    st = ScaleTransform(1.0, 1.0)
    image.RenderTransformOrigin = Point(0.5, 1.0)
    image.RenderTransform = st
    anim = DoubleAnimation(1.0, 1.016, Duration(TimeSpan.FromMilliseconds(1600)))
    anim.AutoReverse = True
    anim.RepeatBehavior = RepeatBehavior.Forever
    ease = QuadraticEase()
    ease.EasingMode = EasingMode.EaseInOut
    anim.EasingFunction = ease
    st.BeginAnimation(ScaleTransform.ScaleYProperty, anim)


class View(object):
    """The card, a plain WPF tree: the cat on the left, on the right the tool, what it is doing,
    the bar, the count and Cancel. Built on the thread that will show it."""

    def __init__(self, pose, tool, cancellable, on_cancel=None):
        self.cancellable = cancellable
        self.on_cancel = on_cancel
        self.cat = Image()
        self.cat.Stretch = Stretch.Uniform
        RenderOptions.SetBitmapScalingMode(self.cat, BitmapScalingMode.HighQuality)
        self.lbl_tool = _text(11, TEXT_HIDDEN, bold=True, wrap=False)
        self.lbl_tool.Text = (tool or u'').upper()
        self.lbl_say = _text(17, TEXT, bold=True, wrap=False)
        self.lbl_say.TextTrimming = TextTrimming.CharacterEllipsis   # one line: Cancel never moves
        self.lbl_count = _text(12.5, TEXT_DIM, wrap=False)
        self.btn = None
        self._build()
        self.set_pose(pose)

    # -- the card ------------------------------------------------------------------
    def _cancel_button(self):
        if not self.cancellable:
            return None
        b = Button()
        b.Content = u'Cancel'
        b.Padding = Thickness(14, 4, 14, 4)
        b.Background = _brush(WHITE)
        b.BorderBrush = _brush(u'#D8D4CD')
        b.Foreground = _brush(TEXT)
        b.FontSize = 12.5
        b.Click += self._clicked
        self.btn = b
        return b

    def _clicked(self, sender, args):
        try:
            self.btn.Content = u'Stopping...'
            self.btn.IsEnabled = False
        except Exception:
            pass
        if self.on_cancel:
            self.on_cancel()

    def _card_frame(self, child, pad):
        card = Border()
        card.Background = _brush(WHITE)
        card.BorderBrush = _brush(CARD_BD)
        card.BorderThickness = Thickness(1)
        card.CornerRadius = CornerRadius(16)
        card.Padding = pad
        card.Margin = Thickness(26)            # room for the shadow inside the window
        fx = DropShadowEffect()
        fx.BlurRadius, fx.ShadowDepth, fx.Opacity = 26, 4, 0.18
        fx.Color = Color.FromRgb(32, 32, 34)
        card.Effect = fx
        card.Child = child
        return card

    def _foot(self):
        foot = Grid()
        foot.Margin = Thickness(0, 10, 0, 0)
        foot.Children.Add(self.lbl_count)
        self.lbl_count.VerticalAlignment = VerticalAlignment.Center
        b = self._cancel_button()
        if b is not None:
            b.HorizontalAlignment = HorizontalAlignment.Right
            foot.Children.Add(b)
        return foot

    def _build(self):
        self.cat.Height = 172
        self.cat.Width = 160
        self.cat.Margin = Thickness(0, 0, 22, 0)
        self.cat.VerticalAlignment = VerticalAlignment.Bottom
        right = StackPanel()
        right.Width = 330
        right.VerticalAlignment = VerticalAlignment.Center
        right.Children.Add(self.lbl_tool)
        self.lbl_say.Margin = Thickness(0, 6, 0, 14)
        right.Children.Add(self.lbl_say)
        self.bar = _Bar(330)
        right.Children.Add(self.bar.root)
        right.Children.Add(self._foot())
        g = Grid()
        for _c in range(2):                    # Auto, not Star: two equal Star columns gave each half the room
            cd = ColumnDefinition()            # of the wider one and clipped the right side (the name, Cancel)
            cd.Width = GridLength.Auto
            g.ColumnDefinitions.Add(cd)
        Grid.SetColumn(right, 1)
        g.Children.Add(self.cat)
        g.Children.Add(right)
        self.root = self._card_frame(g, Thickness(26, 22, 28, 22))

    # -- what changes ------------------------------------------------------------------
    def set_pose(self, pose):
        img = _bitmap(pose_path(pose), 2 * (self.cat.Height or 160))
        if img is not None:
            self.cat.Source = img

    def paint(self, say, value, max_value, indeterminate, count_text):
        if say is not None:
            self.lbl_say.Text = say
        self.lbl_count.Text = count_text or u''
        if indeterminate or not max_value:
            self.bar.sweep()
            return
        self.bar.set(float(value) / float(max_value))

    def animate(self):
        _breathe(self.cat)


def _window(view):
    w = Window()
    w.WindowStyle = getattr(WindowStyle, 'None')     # `.None` is a syntax error in IronPython
    w.AllowsTransparency = True
    w.Background = Brushes.Transparent
    w.ResizeMode = ResizeMode.NoResize
    w.ShowInTaskbar = False
    w.ShowActivated = False         # Revit keeps the focus
    w.Topmost = True
    w.SizeToContent = SizeToContent.WidthAndHeight
    w.Content = view.root
    w.WindowStartupLocation = WindowStartupLocation.CenterScreen
    try:
        from slantisui import ui
        ui._apply_dm_sans(w)
    except Exception:
        pass
    return w


class Working(object):
    """The panel. Never raises into the tool: any failure leaves the tool without a panel."""

    def __init__(self, title=u'{value}/{max_value}', cancellable=False, indeterminate=False,
                 step=0, pose='scan', tool=u'', threaded=False):
        self._title = title
        self._say = None
        self._count_text = None
        self.cancelled = False
        self._cancellable = bool(cancellable)
        self._indeterminate = bool(indeterminate)
        self.step = step
        self._pose = pose
        self._tool = tool
        self._threaded = threaded
        self.value, self.max_value = 0, 1
        self.view = self.win = None
        self.mode = None            # 'thread' | 'host' | None (no panel)
        self._pending = False
        self._t_last_pump = 0.0

    # -- pyRevit's ProgressBar API ---------------------------------------------------
    @property
    def title(self):
        return self._title

    @title.setter
    def title(self, value):
        self._title = value
        self._post()

    @property
    def indeterminate(self):
        return self._indeterminate

    @indeterminate.setter
    def indeterminate(self, value):
        self._indeterminate = bool(value)
        self._post()

    def update_progress(self, new_value, max_value=1):
        self.value, self.max_value = new_value, max_value
        if self.step and new_value and new_value % self.step:
            return
        self._post()

    def reset(self):
        self.update_progress(0, 1)

    # -- what pyRevit's bar does not have ----------------------------------------------
    def say(self, text):
        """What it is doing, in words. Replaces the title line."""
        self._say = text
        self._post()

    def count(self, text):
        """The line under the bar, in words ("Step 4 of 8"), instead of "value of max"."""
        self._count_text = text
        self._post()

    def pose(self, pose):
        self._pose = pose
        self._run(lambda: self.view.set_pose(pose))

    # -- painting --------------------------------------------------------------------
    def _line(self):
        """What it is doing. A tool moved over from pyRevit's bar only has its title, which
        repeats the tool's name and the count the card already shows: both are taken off,
        and an empty rest becomes the line of its pose."""
        if self._say is not None:
            return self._say
        line = self._title or u''
        tool = self._tool or u''
        if tool and line.startswith(tool):
            line = line[len(tool):].lstrip(_SEP)
        line = _COUNTER.sub(u'', line, 1)
        cut = line.rfind(u' - ')
        if cut > 0:                     # only before the last separator: "1/8\"" in a name stays
            line = _MID_COUNTER.sub(u'', line[:cut], 1) + line[cut:]
        try:
            line = line.format(value=self.value, max_value=self.max_value)
        except Exception:
            pass
        line = line.strip(_SEP)
        return line or SAY.get(self._pose, SAY['scan'])

    def _count(self):
        if self._count_text is not None:
            return self._count_text
        if self._indeterminate:
            return u''
        try:
            return u'{0:,} of {1:,}'.format(int(self.value), int(self.max_value))
        except Exception:
            return u''

    def _paint_now(self):
        self._pending = False
        view = self.view            # _drop can clear it from Revit's thread at any moment
        if view is None:
            return
        try:
            view.paint(self._line(), self.value, self.max_value, self._indeterminate,
                       self._count())
        except Exception:
            pass

    def _post(self):
        if self.view is None:
            return
        if self.mode == 'thread':
            if self._pending:       # a thousand ticks a second become one paint
                return
            self._pending = True
            try:
                self.win.Dispatcher.BeginInvoke(DispatcherPriority.Normal, Action(self._paint_now))
            except Exception:
                self._drop()
        else:
            try:
                self._paint_now()
                now = time.time()
                if now - self._t_last_pump > 0.05:
                    self._t_last_pump = now
                    # Render, not Background: a Background Invoke waits for every
                    # queued Background operation of Revit's own thread, and inside an
                    # ExternalEvent or Idling callback that wait never ended (Replace
                    # In-Place hung Revit on Continue, 2026-12-10). Render still lets
                    # the panel paint.
                    self.win.Dispatcher.Invoke(DispatcherPriority.Render, Action(lambda: None))
            except Exception:
                self._drop()

    def _run(self, fn):
        if self.view is None:
            return
        try:
            if self.mode == 'thread':
                self.win.Dispatcher.BeginInvoke(Action(lambda: _quiet(fn)))
            else:
                fn()
        except Exception:
            pass

    def _on_cancel(self):
        self.cancelled = True

    # -- life ------------------------------------------------------------------------
    def _make(self):
        """(view, window), built on the calling thread and not yet anyone's."""
        view = View(self._pose, self._tool, self._cancellable, self._on_cancel)
        win = _window(view)
        view.paint(self._line(), self.value, self.max_value, self._indeterminate, self._count())
        return view, win

    def _start_thread(self):
        ready = ManualResetEvent(False)
        box = {}
        lock = threading.Lock()

        def swallow(sender, args):
            # Anything thrown by a callback of the panel's dispatcher ends here, not in Revit.
            args.Handled = True
            try:
                sender.BeginInvokeShutdown(DispatcherPriority.Normal)
            except Exception:
                pass

        def run():
            # The lock is only ever held for a flag, never around WPF: a Show() that hangs must
            # not leave Revit's thread waiting on it (the 3 s below are Revit's only wait).
            try:
                view, win = self._make()
                Dispatcher.CurrentDispatcher.UnhandledException += swallow
                view.animate()
                with lock:
                    if box.get('abandoned'):    # Revit gave up waiting: never show a stray window,
                        return                  # nor touch the fallback panel it may have opened
                win.Show()
                with lock:
                    late = box.get('abandoned')
                    if not late:
                        box['view'], box['win'], box['ok'] = view, win, True
                if late:                        # it gave up while Show() ran: close and go
                    win.Close()
                    return
                ready.Set()
                Dispatcher.Run()
            except Exception as ex:
                # An exception that leaves this thread would take Revit down with it.
                box['error'] = ex
                ready.Set()

        t = Thread(ThreadStart(run))
        t.SetApartmentState(ApartmentState.STA)
        t.IsBackground = True
        t.Start()
        ready.WaitOne(3000)
        with lock:
            if box.get('ok'):
                self.view, self.win, self._thread = box['view'], box['win'], t
                return True
            box['abandoned'] = True
        return False

    def __enter__(self):
        try:
            if self._threaded and self._start_thread():
                self.mode = 'thread'
                return self
        except Exception:
            self.view = self.win = None
        try:
            self.view, self.win = self._make()
            self.win.Show()
            self.mode = 'host'
            self.win.Dispatcher.Invoke(DispatcherPriority.Render, Action(lambda: None))
        except Exception:
            self._drop()
        return self

    def hide(self):
        """Get the panel off the screen while something else needs the person
        (the panel is Topmost and would cover a Revit dialog). Never raises."""
        try:
            if self.mode == 'host' and self.win is not None:
                self.win.Hide()
        except Exception:
            pass

    def show(self):
        try:
            if self.mode == 'host' and self.win is not None:
                self.win.Show()
        except Exception:
            pass

    def _drop(self):
        win, self.win, self.view = self.win, None, None
        mode, self.mode = self.mode, None
        if win is None:
            return
        try:
            if mode == 'thread':
                win.Dispatcher.BeginInvoke(Action(win.Close))
                # Normal, not Background: the breathing keeps the queue busy and a Background
                # shutdown often waited out the 1.5 s cap.
                win.Dispatcher.BeginInvokeShutdown(DispatcherPriority.Normal)
                # Wait for it (capped): no line of the panel's Python may still run once the
                # tool's script returns and pyRevit clears a shared engine, and the card is
                # gone before the tool opens its results window.
                t, self._thread = getattr(self, '_thread', None), None
                if t is not None:
                    t.Join(1500)
            else:
                win.Close()
        except Exception:
            pass

    def __exit__(self, exc_type, exc, tb):
        self._drop()
        return False

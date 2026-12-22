"""The Easy Installer's window without a car: python installer/test_nbt_easy_window.py   (needs a display, else xvfb-run)
Only some of them: python installer/test_nbt_easy_window.py unlock order

Opens the real window against the pretend cars of the other two tests and presses its buttons, in order and out of order.
Nothing leaves this computer: GitHub, the car's gateway and the file dialogs are stand-ins.
"""
import functools
import gc
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import nbt_aa_installer as engine  # noqa: E402
import nbt_easy as easy  # noqa: E402
import nbt_ssh_unlock as unlock  # noqa: E402
import test_nbt_easy as base  # noqa: E402
from test_nbt_easy import BOOT_NEW, BOOT_OLD, FAILED, PASSWORD, check, made_up_release, offline  # noqa: E402
from test_nbt_ssh_unlock import UnlockCar  # noqa: E402

OLD, NEW = 'v2026.12.9.17-aaaa1111', 'v2026.12.14.48-bbbb2222'
REAL = {name: getattr(easy, name) for name in ('get_latest', 'get_tagged', 'list_releases', 'get_release', 'wait_until_good')}


class Window:
    """The app on a pretend car, with a download folder of its own."""

    def __init__(self, here=(NEW,), connected=True, fetch=offline, damage=None, **car):
        self.cache = Path(tempfile.mkdtemp(prefix='easy-window-'))
        easy.cache_dir = lambda: self.cache
        for tag in here:
            easy.unpack(made_up_release(self.cache, tag, BOOT_NEW if tag == NEW else BOOT_OLD), self.cache / tag)
        if damage:
            self.damage(damage)
        for name in ('get_latest', 'get_tagged', 'list_releases'):
            setattr(easy, name, functools.partial(REAL[name], fetch=fetch))
        easy.get_release = lambda release, log, progress=None, cache=None, fetch=fetch: REAL['get_release'](
            release, log, progress, cache, fetch)
        easy.wait_until_good = lambda connect, say: REAL['wait_until_good'](connect, say, sleep=lambda s: time.sleep(0.1))
        easy.neighbours = lambda: []
        engine._enet_source, engine._discover_gateway = lambda host: 'x', lambda source: '169.254.2.2'
        self.resets = []
        engine.reset_from_laptop = lambda host, log: (time.sleep(0.3), self.resets.append(host))
        self.car = UnlockCar(prove_after=0.5, **car)
        self.app = app = easy.App(hosts=['127.0.0.1'], ports=(self.car.port if connected else 1,))
        self.root = app.root
        self.errors = []
        self.root.report_callback_exception = lambda *what: self.errors.append(''.join(traceback.format_exception(*what)))
        self.asked = []
        self.real_ask = app.ask
        app.ask = lambda title, text, yes, careful=False: self.asked.append((title, text, yes, careful)) or True
        self.wait(0.2)

    def damage(self, tag):
        (self.cache / tag / 'payload/slot/boot.sh').unlink()

    def wait(self, seconds):
        end = time.time() + seconds
        while time.time() < end:
            self.root.update()
            time.sleep(0.01)

    def idle(self):
        """Until the job is done."""
        end = time.time() + 40
        self.wait(0.05)
        while self.app.busy and time.time() < end:
            self.wait(0.05)
        self.wait(0.1)
        if self.app.busy:
            raise RuntimeError('still busy: %s' % self.app.state['text'])

    def do(self, action):
        action()
        self.idle()

    def step(self, number):
        self.do(self.app.buttons[number - 1].invoke)

    def connect(self):
        self.app.password.set(PASSWORD)
        self.step(2)

    @property
    def title(self):
        return self.app.state['text']

    @property
    def text(self):
        return self.app.message.text

    def lit(self):
        """The numbers of the steps whose button is the filled one."""
        return [i + 1 for i, b in enumerate(self.app.buttons) if str(b['style']) == 'Now.Accent.TButton']

    def windows(self):
        return [w for w in self.root.winfo_children() if w.winfo_class() == 'Toplevel']

    def close(self, what):
        check(not self.errors, '%s: no hidden error %s' % (what, self.errors))
        self.app.close()
        self.car.close()


def test_order():
    """Start to finish, then back to the version before."""
    fetch = base.github(NEW, made_up_release(None, NEW, BOOT_NEW))
    w = Window(here=(), fetch=fetch)
    app = w.app
    check(w.lit() == [1] and w.title == 'Get the newest version', 'start: step 1 is lit')
    w.step(1)
    check(w.title == 'Downloaded' and 'Next: ' in w.text and w.lit() == [2], 'downloaded: then step 2')
    w.step(2)
    check(w.title == 'Type the password' and 'ts&SK412' in w.text, 'connect: asks for the password, names the usual one')
    app.password.set('wrong')
    w.step(2)
    check(w.title == 'Not connected' and 'ts&SK412' in w.text and app.car is None, 'connect: a wrong password is explained')
    w.connect()
    check(w.title == 'Connected' and w.lit() == [3], 'connected: then step 3')
    w.step(3)
    check(w.title == 'Installed' and w.lit() == [4] and w.asked[-1][2] == 'Install', 'installed: then step 4')
    w.step(4)
    check(w.title == 'Ready to use' and w.lit() == [], 'restarted: nothing left to do')

    easy.unpack(made_up_release(None, OLD, BOOT_OLD), w.cache / OLD)
    app.refresh()
    pick(w, OLD)
    check(app.release[1] == OLD[1:] and w.lit() == [3], 'an older version chosen: step 3')
    w.step(3)
    w.step(4)
    pick(w, NEW)
    w.step(3)
    w.step(4)
    check(app.car['versions'][app.car['running']] == NEW[1:], 'the newer one runs again')

    w.do(app.do_back)
    check(w.lit() == [4] and w.title == 'Ready to go back', 'back: the restart is lit, not the install')
    app.ask = lambda title, text, yes, careful=False: w.asked.append((title, text, yes, careful))     # Cancel
    app.do_install()
    check('replaces %s, which is waiting for a restart' % OLD[1:] in w.asked[-1][1], 'back: an install before the restart says what it replaces')
    app.ask = lambda *a, **k: True
    w.step(4)
    check(app.car['versions'][app.car['running']] == OLD[1:] and w.lit() == [], 'back: the old one runs, and nothing pushes the newer one')
    w.connect()
    check(w.lit() == [] and NEW[1:] in app.car['versions'].values(), 'back: also after connecting again, and the newer one is still there')
    w.step(3)
    check(w.lit() == [4], 'back: installing the newer one again works as ever')
    w.close('order')


def pick(w, tag):
    w.app.choice.current([c[2] for c in w.app.choices].index(tag))
    w.do(w.app.pick_version)


def test_any_order():
    """Nothing is locked: what comes too early says what it needs."""
    w = Window(here=(), connected=False)
    app = w.app
    check(all(str(b['state']) == 'normal' for b in app.buttons + app.extras), 'any order: every button is on')
    for name, action, title in (('install', app.do_install, 'Get the newest version'), ('options', app.do_options, 'Connect to your car'),
                                ('back', app.do_back, 'Connect to your car'), ('logs', app.do_logs, 'Connect to your car'),
                                ('uninstall', app.do_uninstall, 'Connect to your car')):
        action()
        check(w.title == title and not app.busy and not w.car.sent, 'any order: %s first points to "%s"' % (name, title))
    w.step(4)
    check(w.resets == ['127.0.0.1'] and w.title == 'Restart sent', 'any order: a restart works without connecting')
    w.step(1)
    check(w.title == 'Download failed' and 'No internet' in w.text, 'any order: no internet is explained')
    w.close('any order')


def test_damaged():
    fetch = base.github(NEW, made_up_release(None, NEW, BOOT_NEW))
    both = lambda url, progress=None: fetch(easy.LATEST if url == easy.TAGGED + NEW else url, progress)
    w = Window(fetch=both)
    w.connect()
    w.damage(NEW)
    w.step(3)
    check(str(w.cache) not in w.text and 'missing: boot.sh' in w.text, 'damaged: names the file, not where it is')
    check(w.title == 'Download damaged' and w.lit() == [1] and not w.asked and not w.app.car['versions'],
          'damaged: Install says so and points to step 1')
    w.step(1)
    check(w.title == 'Downloaded' and w.app.release[1] == NEW[1:] and w.lit() == [3], 'damaged: the same one is downloaded again')
    w.step(3)
    check(w.title == 'Installed', 'damaged: and installs')
    w.close('damaged')
    w = Window(damage=NEW)
    check(w.title == 'Download damaged' and w.lit() == [1], 'damaged: the app starts all the same and says so')
    w.close('damaged at the start')


def test_newer_installer():
    w = Window(here=())
    easy.unpack(made_up_release(None, NEW, BOOT_NEW, 'print("an installer from the future")'), w.cache / NEW)
    w.app.refresh()
    pick(w, NEW)
    check('newer than this app' in w.text, 'newer installer: said when the version is chosen')
    w.connect()
    w.step(3)
    title, text, yes, careful = w.asked[-1]
    check(yes == 'Install anyway' and careful and 'newer than this app' in text, 'newer installer: and asked before the install')
    check(w.title == 'Installed', 'newer installer: but not locked')
    w.close('newer installer')


def test_unlock():
    w = Window(connected=False)
    app = w.app
    w.step(2)
    check(app.help.winfo_ismapped(), 'unlock: offered when the head unit does not let the app in')
    w.do(app.help.invoke)
    u = app.unlocking
    app.do_unlock()
    check(app.unlocking is u and len(w.windows()) == 1, 'unlock: only one such window')
    folder = Path(tempfile.mkdtemp(prefix='easy-stick-'))
    stick, photo, good = folder / 'stick', folder / 'photo.bin', folder / 'UPD1.bin'
    stick.mkdir()
    photo.write_bytes(b'\x89PNG' + b'\0' * 5000)
    good.write_bytes(bytes(range(256)) * 40)
    app.files = type('Files', (), {'askopenfilename': staticmethod(lambda **k: str(photo)),
                                   'askdirectory': staticmethod(lambda **k: str(stick))})
    press = lambda: w.do(u.primary.invoke)
    press()                                         # choose the file
    press()                                         # next
    press()                                         # choose the stick
    press()                                         # write
    check(u.title['text'] == 'Stick not ready' and not list(stick.iterdir()), 'unlock: a photo is refused')
    u.source = str(good)
    u.digits.set('54321')
    press()
    check(u.page == 2 and (stick / 'UPD54321.bin').read_bytes() == good.read_bytes() and 'Eject it first' in u.message.text,
          'unlock: the stick is written, and to be ejected')
    press()                                         # saw the error
    press()                                         # restart
    check(w.resets == ['127.0.0.1'] and u.primary['text'] == 'Find SSH', 'unlock: restarted, then find SSH')
    press()
    check(u.title['text'] == 'Not open yet' and u.page == 3, 'unlock: too early is explained')
    app.ports = (w.car.port,)
    press()
    check(u.page == 4, 'unlock: found')
    press()
    check('password first' in u.message.text, 'unlock: needs the password')
    app.password.set(PASSWORD)
    w.car.store_works = False
    press()
    check(u.title['text'] == 'Not stored' and not u.over, 'unlock: a setting that is not kept is no success')
    w.car.store_works = True
    press()
    check(u.over and w.car.sysdebug == 1 and u.primary['text'] == 'Connect to my car', 'unlock: stored')
    press()
    check(app.car is not None and not w.windows(), 'unlock: and connected right from there')
    w.close('unlock')


def test_unlock_closed_early():
    """Closing that window at any moment must not stop the app."""
    w = Window()
    app, real = w.app, unlock.ssh_port
    try:
        unlock.ssh_port = lambda *a, **k: (time.sleep(0.3), 22)[1]
        app.do_unlock()
        app.unlocking.window.destroy()
        w.wait(0.5)
        unlock.ssh_port = lambda *a, **k: None
        app.do_unlock()
        app.unlocking.show(3)
        app.unlocking.restart()
        app.unlocking.window.destroy()
        w.idle()
        unlock.ssh_port = lambda *a, **k: 31
        app.do_unlock()
        w.wait(0.3)
        check(app.unlocking.page == 4 and not app.unlocking.over, 'unlock: open on port 31 only: one page left')
        app.unlocking.window.destroy()
        unlock.ssh_port = lambda *a, **k: 22
        app.do_unlock()
        w.wait(0.3)
        check(app.unlocking.over, 'unlock: open already is said')
        app.unlocking.window.destroy()
    finally:
        unlock.ssh_port = real
    w.connect()
    check(w.title == 'Connected', 'unlock: closed at any moment, the app goes on')
    w.close('unlock closed early')


def test_questions():
    """The app's own question window, and the ones to read."""
    w = Window()
    app = w.app

    def answer(button):
        def press():
            window = w.windows()[-1]
            page = window.winfo_children()[0]
            next(b for b in page.winfo_children() if b.winfo_class() == 'TButton' and b['text'] == button).invoke()
        w.root.after(300, press)
        return w.real_ask('Really?', 'Text.', 'Yes')
    check(answer('Yes') is True and answer('Cancel') is False and not w.windows(), 'questions: yes and cancel')
    app.busy = True
    app.ask = lambda *a, **k: False
    app.close()
    check(bool(w.root.winfo_exists()), 'questions: closing during a job asks first')
    app.busy = False
    app.ask = w.real_ask
    app.write('Error: not there: %s' % (Path.home() / 'Downloads' / 'x.bin'))
    app.copy_details()
    copied = w.root.clipboard_get()
    check(str(Path.home()) not in copied and 'x.bin' in copied, 'details: copied without the name of the account')
    app.show_needs()
    app.show_license()
    w.wait(0.2)
    check(len(w.windows()) == 2 and easy.LICENSE.count('Required Notice:') == 2, 'questions: help and license open')
    notices = [line for line in (Path(__file__).resolve().parent.parent / 'NOTICE.md').read_text(encoding='utf-8').splitlines()
               if line.startswith('Required Notice:')]
    squeeze = lambda text: ' '.join(text.split())
    check(notices and all(squeeze(line) in squeeze(easy.LICENSE) for line in notices), "license: every notice of NOTICE.md is in the app")
    w.close('questions')


if __name__ == '__main__':
    # The closed windows stay in memory. Else Python may clear one away in a thread of the next, which then waits a second
    # for each of its pictures. The app has one window and Tk's own loop, so no such wait.
    gc.disable()
    tests = {f.__name__[5:]: f for f in (test_order, test_any_order, test_damaged, test_newer_installer, test_unlock,
                                         test_unlock_closed_early, test_questions)}
    for name in sys.argv[1:] or tests:
        tests[name]()
    print('FAILED: %d' % len(FAILED) if FAILED else 'all passed')
    sys.stdout.flush()
    os._exit(1 if FAILED else 0)

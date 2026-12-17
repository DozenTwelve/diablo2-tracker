# Backend of the Decky plugin, without Decky so it can be tested anywhere (../test_tracker.py).
# Finds D2R's saves and game files under Steam's Proton prefixes, turns the game's item icons into PNGs,
# and serves the web app (web/), the saves and the icons on 127.0.0.1.
import base64
import glob
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import time
import zlib
from urllib.parse import unquote
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

PORT = 18565  # ponytail: fixed port, pick a free one if something else ever takes it
SAVE_EXTENSIONS = (".d2s", ".d2i")


def libraries(home):
    """Steam's steamapps folders: the main one and every library in libraryfolders.vdf (the SD card...).
    A game's Proton prefix is in the library the game is installed in."""
    main = os.path.join(home, ".local/share/Steam/steamapps")
    try:
        with open(os.path.join(main, "libraryfolders.vdf"), encoding="utf-8", errors="replace") as f:
            paths = re.findall(r'"path"\s+"([^"]+)"', f.read())
    except OSError:
        paths = []
    found = [main] + [os.path.join(p, "steamapps") for p in paths]
    return [d for i, d in enumerate(found) if os.path.realpath(d) not in map(os.path.realpath, found[:i])]


def _in_libraries(home, pattern):
    return [d for lib in libraries(home) for d in glob.glob(os.path.join(glob.escape(lib), pattern))]


def _mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:  # deleted since it was listed
        return 0


def save_dir(home, backup_root=None):
    """The save folder; if several prefixes have D2R, the one with the most recently written save or backup (a
    restore gives saves their old times: the folder just restored must stay the one shown, with its backups)."""
    found = _in_libraries(home, "compatdata/*/pfx/drive_c/users/steamuser/Saved Games/Diablo II Resurrected")
    backups = {}  # folder -> newest backup time
    if backup_root and len(found) > 1 and os.path.isdir(backup_root):
        for n in os.listdir(backup_root):
            where = _info(backup_root, n).get("folder") if BACKUP_NAME.fullmatch(n) else None
            if where:
                backups[where] = max(backups.get(where, 0), _mtime(os.path.join(backup_root, n, ABOUT)))
    newest = lambda d: max([_mtime(os.path.join(d, f)) for f in list_saves(d)] + [backups.get(os.path.realpath(d), 0)])
    return max(found, key=newest) if found else None


def game_data_dir(home):
    """The game's CASC storage: Battle.net install in a Proton prefix, or the Steam one."""
    found = _in_libraries(home, "compatdata/*/pfx/drive_c/Program Files (x86)/Diablo II Resurrected/Data")
    found += _in_libraries(home, "common/Diablo II Resurrected/Data")
    return found[0] if found else None


def list_saves(folder):
    try:
        return sorted(f for f in os.listdir(folder) if f.endswith(SAVE_EXTENSIONS) and os.path.isfile(os.path.join(folder, f)))
    except (OSError, TypeError):  # no folder (None), or gone
        return []


def _run(command, **kwargs):
    # Decky points LD_LIBRARY_PATH at its own bundled libraries, which the system's programs must not load
    env = {k: v for k, v in os.environ.items() if k != "LD_LIBRARY_PATH"}
    return subprocess.run(command, env=env, capture_output=True, **kwargs)


def png(width, height, rgba):
    """RGBA pixels as a PNG file, stdlib only."""
    stride = width * 4
    raw = b"".join(b"\x00" + rgba[y * stride : (y + 1) * stride] for y in range(height))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")


def sprite_to_png(data):
    """D2R SpA1 sprite: u16 version, u16 frame width, u32 total width, u32 height, ... RGBA from byte 40."""
    if data[:4] != b"SpA1":
        raise ValueError("not a SpA1 sprite")
    width, height = struct.unpack_from("<II", data, 8)
    if len(data) < 40 + width * height * 4:
        raise ValueError("sprite is cut short")
    return png(width, height, data[40 : 40 + width * height * 4])


def convert_sprites(sprite_root, out_dir):
    """<group>/<asset dir>/<name>.sprite -> out_dir/<asset dir>/<name>.png, as scripts/gen-images.mjs names them."""
    count = 0
    for path in glob.glob(os.path.join(sprite_root, "*/*/*.sprite")):
        if path.endswith(".lowend.sprite"):
            continue
        sub, name = os.path.basename(os.path.dirname(path)), os.path.basename(path)[: -len(".sprite")]
        os.makedirs(os.path.join(out_dir, sub), exist_ok=True)
        with open(path, "rb") as f:
            data = f.read()
        with open(os.path.join(out_dir, sub, name + ".png"), "wb") as f:
            f.write(sprite_to_png(data))
        count += 1
    return count


def extract_icons(casc, data_dir, out_dir):
    """Pull the inventory icons out of the game files with casc-cli and convert them; returns how many."""
    with tempfile.TemporaryDirectory() as tmp:
        done = _run([casc, "extract", "-o", tmp, data_dir, "data/hd/global/ui/items/**/*.sprite"], timeout=600)
        if done.returncode:
            raise RuntimeError(f"casc failed: {(done.stderr or done.stdout).decode(errors='replace').strip()[-300:]}")
        new_dir = out_dir + ".new"
        shutil.rmtree(new_dir, ignore_errors=True)
        count = convert_sprites(os.path.join(tmp, "data/hd/global/ui/items"), new_dir)
        if not count:
            raise RuntimeError("no item icons found in the game files")
        shutil.rmtree(out_dir, ignore_errors=True)
        os.rename(new_dir, out_dir)
        return count


class GameRunning(Exception):
    """Not written: D2R is running (it saves on exit and would undo the write). Its own type: a PermissionError
    from a file the plugin can't read is a different failure."""


def game_running():
    """D2R under Proton shows up as a D2R.exe process. pgrep failing is not "not running": writing then
    would race the game, so it raises."""
    code = _run(["pgrep", "-f", "D2R.exe"]).returncode
    if code not in (0, 1):  # negative: killed by a signal
        raise RuntimeError(f"can't tell whether D2R is running (pgrep exited {code}); nothing was written")
    return code == 0


SAVE_NAME = re.compile(r"[^./\\\x00][^/\\\x00]*\.d2[si]")
COMPANIONS = (".ctl", ".key", ".ma0", ".map")  # a character's other files, copied from the template for new mules


class BadRequest(ValueError):
    """Not written: the page asked for something it never sends (a 400, not the server's own failure)."""


# A TRASH mule of any mode, as trashMules in src/lib/organize.js: all a clean may delete
TRASH_NAME = re.compile(r"H?[LC]?TRASH-[A-Z]+", re.I)


class SavesChanged(Exception):
    """Not written: the saves are not the ones the page organized (the game saved since, or another write ran)."""


class Interrupted(Exception):
    """Not written: an earlier write or restore was cut off. Its backup is the way back; another write would take
    PENDING from it (and so its protection from _prune). Restore it, or dismiss (dismiss_interrupted)."""

    def __init__(self, backup):
        super().__init__(f"an earlier write or restore was cut off; restore backup {backup} or dismiss it first")
        self.backup = backup


def _hashes(folder):
    """{name: sha256 hex} of the folder's .d2s and .d2i files, as the page hashes the saves it read."""
    out = {}
    for name in list_saves(folder):
        with open(os.path.join(folder, name), "rb") as f:
            out[name] = hashlib.sha256(f.read()).hexdigest()
    return out


def write_saves(folder, files, backup_root, delete=(), mules=(), expect=None, reason="organize"):
    """Write organized saves into the save folder: files is [{name, bytes, template?}] from the web app's
    organizeFiles; delete: names of emptied characters the player chose to delete, with their other files;
    mules: every mule after organizing, put below the other characters in D2R's list (_order); expect: the saves
    the page organized ({name: sha256}), checked under the lock so a second write or a game save in between
    can't be overwritten by a plan made from older saves, required; reason: what the backup is labelled, "clean" when only
    TRASH mules are deleted, "loadout" when a loadout is put on (applyLoadoutFiles: main characters are written too).
    The game must not be running. The folder's files are backed up first, each file is written next to its
    target and renamed over it, then read back. Returns the backup folder."""
    with _lock:
        if game_running():
            raise GameRunning("D2R is running; quit the game first")
        if not isinstance(expect, dict):
            raise BadRequest("expect (the hashes of the saves organized) is required")
        pending = _pending(backup_root)
        if pending:
            raise Interrupted(pending)
        for f in files:
            if not SAVE_NAME.fullmatch(f["name"]):
                raise ValueError(f"not a save file name: {f['name']}")
        for name in delete:
            if not SAVE_NAME.fullmatch(name + ".d2s") or any(f["name"] == name + ".d2s" for f in files):
                raise ValueError(f"not a character to delete: {name}")
        if reason not in ("organize", "clean", "loadout"):
            raise BadRequest(f"not a reason: {reason}")
        # A clean only deletes TRASH mules: the label a backup gets must not hide that other saves changed
        if reason == "clean" and (files or not all(TRASH_NAME.fullmatch(name) for name in delete)):
            raise BadRequest("a clean only deletes TRASH mules")
        for name in mules:
            if not SAVE_NAME.fullmatch(name + ".d2s"):
                raise ValueError(f"not a mule name: {name}")
        if _hashes(folder) != expect:
            raise SavesChanged("the saves changed since the page read them; nothing was written")
        # A write cut off between two renames (power loss, Decky killed) must leave items on two saves, never on
        # none: new mules first (they only receive), then the rewritten saves in the page's order (writeOrder in
        # src/lib/organize.js: each after the ones receiving what it gives), the shared stash (only ever emptied) last.
        # Sorted here too, so a page sending another order can't undo that much.
        # A name may come twice (a save giving and receiving is first written holding both): the sort is stable, so its
        # versions stay in the page's order and the last one is what the folder ends up with.
        files = sorted(files, key=lambda f: (os.path.exists(os.path.join(folder, f["name"])), f["name"].lower().endswith(".d2i")))
        backup = _backup(folder, backup_root, {"reason": reason})
        if game_running():  # started while the backup was copied
            raise GameRunning("D2R is running; quit the game first")
        # Copying and syncing took a while, and another program (cloud sync...) may have written a save meanwhile
        if _hashes(backup) != expect or _hashes(folder) != expect:
            raise SavesChanged("the saves changed while they were backed up; nothing was written")
        _mark(backup_root, backup)
        try:
            _write(folder, files)
            for name in delete:
                # The save and what the game keeps beside it, as filesOfCharacter in src/lib/organize.js
                for other in os.listdir(folder):
                    if re.fullmatch(re.escape(name) + r"\.(d2s|ctl|key|map|ma\d+)", other):
                        os.remove(os.path.join(folder, other))
            _order(folder, mules)
            os.sync()
        except Exception as e:
            _undo(folder, backup_root, backup, e)
        _unmark(backup_root)
        _prune(backup_root, folder, keep={os.path.basename(backup)})
        return backup


LAYOUT_NAME = re.compile(r"H?[LC]?(UW|UA|UJ|SET|DUP|RW|CHARM|LOWCHARM|JEWEL|LOWJEWEL|RING|MAG|BASE|MISC|TRASH)-[A-Z]+", re.I)


def _order(folder, mules):
    """D2R lists characters by when their save last changed, newest first: every mule (even one unchanged) gets a
    time just before the oldest other character's, in name order, so the characters played stay on top. As
    muleTimes in src/lib/organize.js."""
    is_mule = {m.lower() + ".d2s" for m in mules}
    # Not another mode's mules either (isLayoutName), or each mode's run would date its mules below the other's
    others = [
        os.path.getmtime(os.path.join(folder, f))
        for f in os.listdir(folder)
        if f.lower().endswith(".d2s") and f.lower() not in is_mule and not LAYOUT_NAME.fullmatch(f[:-4])
    ]
    if not others:
        return
    start = min(others) - 60
    for i, name in enumerate(mules):  # in the page's order (byMuleName), 2 s apart as in the web zip
        path = os.path.join(folder, name + ".d2s")
        if os.path.isfile(path):
            os.utime(path, (start - 2 * i, start - 2 * i))


# A backup's name is when it was made, in UTC (Z; older plugin versions used local time without it), -2... for a
# second one in the same second. Its order is the "seq" it records, which only goes up: clock changes don't reorder.
BACKUP_NAME = re.compile(r"\d{8}-\d{6}Z?(-\d+)?")
# What organizing writes (.tmp: one cut short); not settings or loot filters
SAVE_FILE = re.compile(r".+\.(d2s|d2i|ctl|key|map|ma\d+)(\.tmp)?")
ABOUT = ".d2r-backup.json"  # in each backup: {"reason": "organize" | "clean" | "loadout" | "restore", "from"?: name, "folder", "seq"}
PENDING = ".in-progress"  # in the backups folder while a write or restore runs: {"backup": name}
KEEP = 10  # backups kept per save folder, besides the oldest (the saves before the plugin first wrote)
_lock = threading.Lock()  # one write, restore or delete at a time


def _saves_in(folder):
    return {n for n in os.listdir(folder) if SAVE_FILE.fullmatch(n) and os.path.isfile(os.path.join(folder, n))}


def _same_saves(a, b):
    """Whether two folders hold the same saves, byte for byte (what a restore puts back). Read, not filecmp: it
    trusts size and time, and organizing keeps a rewritten save's time on purpose."""

    def read(path):
        with open(path, "rb") as f:
            return f.read()

    names = _saves_in(a)
    return names == _saves_in(b) and all(read(os.path.join(a, n)) == read(os.path.join(b, n)) for n in names)


def _sync_dir(path):
    """Make the names in a folder (a file or folder just renamed there) survive a power cut."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _json_to(path, data):
    with open(path + ".tmp", "w") as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(path + ".tmp", path)
    _sync_dir(os.path.dirname(path))


def _info(backup_root, name):
    try:
        with open(os.path.join(backup_root, name, ABOUT)) as f:
            about = json.load(f)
    except (OSError, ValueError):
        return {}  # made by an older plugin version
    # Edited by hand into something else: as if there were none
    if not isinstance(about, dict) or not isinstance(about.get("folder", ""), str) or not isinstance(about.get("seq", 0), int):
        return {}
    return about


def _new_name(backup_root):
    stamp = time.strftime("%Y%m%d-%H%M%SZ", time.gmtime())
    name, n = stamp, 1
    while any(os.path.exists(os.path.join(backup_root, name + end)) for end in ("", ".partial", ".deleting")):
        n += 1
        name = f"{stamp}-{n}"
    return name


def _next_seq(backup_root):
    names = [n for n in os.listdir(backup_root) if BACKUP_NAME.fullmatch(n)] if os.path.isdir(backup_root) else []
    return max((_info(backup_root, n).get("seq", 0) for n in names), default=0) + 1


def _backup(folder, backup_root, about):
    """Back up the save folder's files (not its subfolders: a restore never touches them) and return the backup.
    If one of this folder's backups already holds these same saves, that one becomes the newest, renamed and
    relabelled, instead of a second copy: going back and forth doesn't pile up backups, and the undo point is
    always the newest. A new one is copied under a .partial name and renamed once complete and on disk, so a copy
    cut short (disk full) is never listed, nor restored over the saves. Its name is on disk too when this returns."""
    os.makedirs(backup_root, exist_ok=True)
    for n in os.listdir(backup_root):  # copies cut short by a power cut; under the lock, so none is in progress
        if n.endswith(".partial"):
            shutil.rmtree(os.path.join(backup_root, n), ignore_errors=True)
    about = {**about, "folder": os.path.realpath(folder), "seq": _next_seq(backup_root)}
    # Only this plugin's backups of this folder (older versions' don't say whose they are), never its oldest:
    # renamed newest, it would lose its place as the saves before the plugin first wrote. Nor the interrupted one:
    # PENDING names it
    for b in _ours(backup_root, folder)[:-1]:
        if not b.get("interrupted") and _same_saves(folder, os.path.join(backup_root, b["name"])):
            backup = os.path.join(backup_root, _new_name(backup_root))
            kept = {"interrupted": True} if _info(backup_root, b["name"]).get("interrupted") else {}
            os.rename(os.path.join(backup_root, b["name"]), backup)
            _json_to(os.path.join(backup, ABOUT), {**about, **kept})
            _sync_dir(backup_root)
            return backup
    backup = os.path.join(backup_root, _new_name(backup_root))
    try:
        os.mkdir(backup + ".partial")
        for name in os.listdir(folder):
            if os.path.isfile(os.path.join(folder, name)):
                shutil.copy2(os.path.join(folder, name), os.path.join(backup + ".partial", name))
        _json_to(os.path.join(backup + ".partial", ABOUT), about)
        os.sync()
    except Exception:
        shutil.rmtree(backup + ".partial", ignore_errors=True)
        raise
    os.rename(backup + ".partial", backup)
    _sync_dir(backup_root)
    return backup


def _contents(path):
    """A file's bytes, None when it is gone."""
    try:
        with open(path, "rb") as f:
            return f.read()
    except FileNotFoundError:
        return None


def _put_back(folder, backup):
    """Make the save folder's saves (and the files beside them) those of the backup; settings, loot filters and
    folders the player keeps in it are left alone. Each file goes next to its target and is renamed over it, so a
    full disk can't leave a save half written. What the backup doesn't have is deleted last: cut off before that, the
    folder still holds characters. Told before copying: a save another program adds or changes meanwhile is in no
    backup, and stays."""
    gone = {n: _contents(os.path.join(folder, n)) for n in _saves_in(folder) if not os.path.exists(os.path.join(backup, n))}
    for name in os.listdir(backup):
        if SAVE_FILE.fullmatch(name) and not name.endswith(".tmp") and os.path.isfile(os.path.join(backup, name)):
            target = os.path.join(folder, name)
            try:
                shutil.copy2(os.path.join(backup, name), target + ".tmp")
                with open(target + ".tmp", "rb") as f:
                    os.fsync(f.fileno())
                os.replace(target + ".tmp", target)
            except OSError:
                if os.path.exists(target + ".tmp"):
                    os.remove(target + ".tmp")
                raise
    for name, was in gone.items():
        # None: gone by itself (a .tmp a write cut off left went with the copying above)
        if was is not None and _contents(os.path.join(folder, name)) == was:
            try:
                os.remove(os.path.join(folder, name))
            except FileNotFoundError:  # taken away just now
                pass
    os.sync()


# An operation cut off (power, a killed process) leaves PENDING behind: the backup it names is the way back,
# listed as interrupted, never pruned nor deleted. Writes are refused until a restore completes or it is dismissed;
# a restore started meanwhile leaves PENDING as it is (what it backs up is the half-written folder, no way back). A
# completed restore of another backup or a dismiss records "interrupted" in the backup's own ABOUT first, so it is
# still never pruned.
UNREADABLE = "unreadable"  # _pending's answer for a PENDING that doesn't name a backup: something was cut off all the same


def _mark(backup_root, backup):
    _json_to(os.path.join(backup_root, PENDING), {"backup": os.path.basename(backup)})


def _unmark(backup_root):
    try:
        os.remove(os.path.join(backup_root, PENDING))
    except FileNotFoundError:
        pass


def _pending(backup_root):
    """The backup an operation cut off left to restore (it may be gone), UNREADABLE, or None without one."""
    try:
        with open(os.path.join(backup_root, PENDING)) as f:
            name = json.load(f).get("backup")
    except FileNotFoundError:
        return None
    except (OSError, ValueError, AttributeError):
        return UNREADABLE
    return name if isinstance(name, str) and BACKUP_NAME.fullmatch(name) else UNREADABLE  # a backup's name, never a path


def _keep_pending(backup_root):
    name = _pending(backup_root)
    if name and os.path.isdir(os.path.join(backup_root, name)):
        _json_to(os.path.join(backup_root, name, ABOUT), {**_info(backup_root, name), "interrupted": True})


def dismiss_interrupted(backup_root, name):
    """The player saw the interrupted backup and goes on without restoring it: writes are allowed again, and that
    backup is kept for good (until the player deletes it). name: the one the page was shown, so a stale page
    can't dismiss a newer one."""
    with _lock:
        if _pending(backup_root) != name:
            raise ValueError(f"backup {name} is not the interrupted one")
        _keep_pending(backup_root)
        _unmark(backup_root)


def _undo(folder, backup_root, backup, error, pending=None):
    """pending: what was cut off before this operation, and still is once this one is undone."""
    try:
        _put_back(folder, backup)
        if not pending:
            _unmark(backup_root)
        restored = "the save folder is back as it was"
    except Exception:
        restored = "restoring failed"
    raise IOError(f"{error}; {restored}, a backup is in {backup}") from error


def _rmtree(path):
    """Delete a backup: renamed out of the listing first, so one deleted halfway is never listed nor restored."""
    gone = path + ".deleting"
    os.rename(path, gone)
    shutil.rmtree(gone, ignore_errors=True)  # what is left (unreadable files...) is retried by list_backups


def list_backups(backup_root, folder=None):
    """The plugin's backups of a save folder, newest first: [{name, characters, reason?, from?, interrupted?}].
    reason: why it was made ("organize", "clean", "loadout", "restore"); backups from older plugin versions have none, and are listed
    for any folder. interrupted: the backup of an operation that was cut off."""
    if not os.path.isdir(backup_root):
        return []
    for n in os.listdir(backup_root):
        if n.endswith(".deleting"):
            shutil.rmtree(os.path.join(backup_root, n), ignore_errors=True)
    where = folder and os.path.realpath(folder)
    pending = _pending(backup_root)
    found = []
    for n in os.listdir(backup_root):
        if not (BACKUP_NAME.fullmatch(n) and os.path.isdir(os.path.join(backup_root, n))):
            continue
        about = _info(backup_root, n)
        if where and about.get("folder", where) != where:
            continue
        entry = {k: about[k] for k in ("reason", "from") if k in about}
        entry.update(name=n, characters=sum(f.endswith(".d2s") for f in _saves_in(os.path.join(backup_root, n))))
        if n == pending:
            entry["interrupted"] = True
        found.append(((about.get("seq", 0), n), entry))
    return [entry for _, entry in sorted(found, key=lambda x: x[0], reverse=True)]


def _ours(backup_root, folder):
    """This folder's backups made by this plugin version or later (they record their folder), newest first."""
    return [b for b in list_backups(backup_root, folder) if _info(backup_root, b["name"]).get("folder")]


def _prune(backup_root, folder, keep):
    """Delete this folder's backups past the newest KEEP; never the oldest (the saves before the plugin first
    wrote), one in keep (made, used or restored just now) or an interrupted one. Backups from older plugin
    versions don't say which folder they are of: they are left for the player to delete."""
    for b in _ours(backup_root, folder)[KEEP:-1]:
        if b["name"] not in keep and not b.get("interrupted") and not _info(backup_root, b["name"]).get("interrupted"):
            try:
                _rmtree(os.path.join(backup_root, b["name"]))
            except OSError:
                pass


def restore_backup(folder, backup_root, name):
    """Put one of the folder's backups back in place of its saves, after backing them up as they are (so a
    restore can be undone the same way). Returns that backup, None when the saves are that backup already."""
    with _lock:
        if game_running():
            raise GameRunning("D2R is running; quit the game first")
        if not any(b["name"] == name for b in list_backups(backup_root, folder)):  # only names from the listing, never a path
            raise ValueError(f"no such backup: {name}")
        source = os.path.join(backup_root, name)
        if not any(n.endswith(".d2s") for n in _saves_in(source)):
            raise ValueError(f"backup {name} holds no characters; not restoring it")
        if _same_saves(folder, source):
            if _pending(backup_root) == name:
                _unmark(backup_root)  # cut off before anything was written: nothing to go back to
            return None  # the saves are that backup already: nothing to do
        pending = _pending(backup_root)
        if pending and pending != name:
            _keep_pending(backup_root)  # another one is restored: the interrupted one is kept for good all the same
        backup = _backup(folder, backup_root, {"reason": "restore", "from": name})
        if game_running():
            raise GameRunning("D2R is running; quit the game first")
        if not pending:
            # Into a folder without characters (a restore refuses a backup of one): the way back is the one put back
            _mark(backup_root, backup if any(n.endswith(".d2s") for n in _saves_in(backup)) else source)
        try:
            _put_back(folder, source)
        except Exception as e:
            _undo(folder, backup_root, backup, e, pending)
        _unmark(backup_root)
        _prune(backup_root, folder, keep={os.path.basename(backup), name})
        return backup


def delete_backup(backup_root, name, folder=None):
    """Delete one of the folder's backups. Only names from the listing, never a path, nor the interrupted one."""
    with _lock:
        if _pending(backup_root) == name:
            raise ValueError(f"backup {name} is the way back from a write that was cut off; restore it or dismiss that first")
        if not any(b["name"] == name for b in list_backups(backup_root, folder)):
            raise ValueError(f"no such backup: {name}")
        _rmtree(os.path.join(backup_root, name))


def _write(folder, files):
    for f in files:
        target = os.path.join(folder, f["name"])
        template = f.get("template") if SAVE_NAME.fullmatch(f.get("template", "") + ".d2s") else None
        for ext in COMPANIONS if template else ():
            source = os.path.join(folder, template + ext)
            other = target[:-4] + ext
            if os.path.isfile(source) and not os.path.exists(other):
                shutil.copy2(source, other)
        # D2R lists characters by when their save last changed: a rewritten save keeps its time, a new mule takes
        # its template's, so organizing doesn't put every mule above the characters played last
        keep = target if os.path.exists(target) else template and os.path.join(folder, template + ".d2s")
        when = os.stat(keep).st_mtime if keep and os.path.exists(keep) else None
        with open(target + ".tmp", "wb") as out:
            out.write(f["bytes"])
            out.flush()
            os.fsync(out.fileno())
        os.replace(target + ".tmp", target)
        if when is not None:
            os.utime(target, (when, when))
        # Read back now: a save may come twice (applyLoadoutFiles: a mule first holding both what it gives and what it
        # receives, then as it ends up), each write checked against its own bytes
        with open(target, "rb") as written:
            if written.read() != f["bytes"]:
                raise IOError(f"{f['name']} did not read back the same")


LOADOUTS_MAX = 1 << 20  # bytes: hundreds of loadouts; a page sending more is broken
_loadouts_lock = threading.Lock()


def read_loadouts(path):
    """The player's saved loadouts ({"loadouts": [...]}, kept by the page as it likes), none before the first save.
    A file that doesn't read raises: answering none would let the page's next save overwrite it."""
    try:
        with open(path) as f:
            return json.load(f)
    except FileNotFoundError:
        return {"loadouts": []}


def write_loadouts(path, doc):
    """Replace the loadouts file with doc, whole: written next to it and renamed over it. Never touches the saves."""
    if not isinstance(doc, dict) or not isinstance(doc.get("loadouts"), list) or not all(isinstance(l, dict) for l in doc["loadouts"]):
        raise BadRequest("not a loadouts document")
    if len(json.dumps(doc)) > LOADOUTS_MAX:
        raise BadRequest("too many loadouts")
    with _loadouts_lock:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        _json_to(path, doc)


class Handler(SimpleHTTPRequestHandler):
    """GET /api/saves: save file names; /api/saves/<name>: one save; /items/<x>.webp: an icon (PNG);
    anything else: the web app, index.html for unknown paths (the app routes on the client).
    /api/backups: the plugin's backups (list_backups); /api/interrupted: the one to restore or dismiss first, even when
    it is not in that list (_pending); /api/loadouts: the saved loadouts (read_loadouts).
    POST /api/write: organized saves to write and characters to delete (write_saves); /api/restore: a backup to put
    back (restore_backup); /api/delete-backup: a backup to delete (delete_backup); /api/dismiss: go on without
    restoring the interrupted backup (dismiss_interrupted); /api/loadouts: the loadouts document to keep
    (write_loadouts); /api/close: the app's close button (on_close).
    POSTs only from the app itself."""

    web_dir = save_folder = icon_dir = backup_dir = loadouts_file = on_close = None  # set by serve()

    def log_message(self, *args):
        pass

    def send_bytes(self, data, kind):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def local(self):
        # A page elsewhere can point its own name at 127.0.0.1 (DNS rebinding); its requests carry that name
        return self.headers.get("Host") == f"127.0.0.1:{self.server.server_address[1]}"

    def end_headers(self):
        # After a plugin update index.html names new assets: never reuse an old copy of it
        if self.path == "/index.html":
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def do_HEAD(self):
        if not self.local():
            return self.send_error(403)
        return super().do_HEAD()

    def do_GET(self):
        if not self.local():
            return self.send_error(403)
        path = self.path.split("?")[0]
        if path == "/api/saves":
            return self.send_bytes(json.dumps(list_saves(self.save_folder())).encode(), "application/json")
        if path == "/api/backups":
            return self.send_bytes(json.dumps(list_backups(self.backup_dir, self.save_folder())).encode(), "application/json")
        if path == "/api/interrupted":
            return self.send_bytes(json.dumps({"backup": _pending(self.backup_dir)}).encode(), "application/json")
        if path == "/api/loadouts":
            try:
                return self.send_bytes(json.dumps(read_loadouts(self.loadouts_file)).encode(), "application/json")
            except (OSError, ValueError):
                return self.send_error(500)
        if path.startswith("/api/saves/"):
            folder = self.save_folder()
            name = unquote(path[len("/api/saves/") :])
            if name not in list_saves(folder):  # only names from the listing, never a path
                return self.send_error(404)
            with open(os.path.join(folder, name), "rb") as f:
                return self.send_bytes(f.read(), "application/octet-stream")
        if path.startswith("/items/") and path.endswith(".webp"):
            icon = os.path.realpath(os.path.join(self.icon_dir, path[len("/items/") : -len(".webp")] + ".png"))
            if not icon.startswith(os.path.realpath(self.icon_dir) + os.sep) or not os.path.isfile(icon):
                return self.send_error(404)
            with open(icon, "rb") as f:
                return self.send_bytes(f.read(), "image/png")
        if not os.path.isfile(os.path.join(self.web_dir, path.lstrip("/"))):
            if path.startswith("/assets/"):  # an old page's script: index.html in its place would load as nothing
                return self.send_error(404)
            self.path = "/index.html"
        return super().do_GET()

    def do_POST(self):
        # Only the app's own page: browsers send Origin on every POST, and another site can't send JSON here
        # without a CORS preflight, which this server never answers
        origin = f"http://127.0.0.1:{self.server.server_address[1]}"
        if not self.local() or self.path not in ("/api/write", "/api/restore", "/api/delete-backup", "/api/dismiss", "/api/loadouts", "/api/close") or self.headers.get("Origin") != origin or self.headers.get("Content-Type") != "application/json":
            return self.send_error(403)
        if self.path == "/api/close":
            self.send_response(204)
            self.end_headers()
            return self.on_close()
        try:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path == "/api/loadouts":
                write_loadouts(self.loadouts_file, body)
                result = {}
            elif self.path == "/api/restore":
                result = {"backup": restore_backup(self.save_folder(), self.backup_dir, body["name"])}
            elif self.path == "/api/delete-backup":
                delete_backup(self.backup_dir, body["name"], self.save_folder())
                result = {}
            elif self.path == "/api/dismiss":
                dismiss_interrupted(self.backup_dir, body["name"])
                result = {}
            else:
                files = [{**f, "bytes": base64.b64decode(f["data"])} for f in body["files"]]
                folder = self.save_folder()
                result = {"backup": write_saves(folder, files, self.backup_dir, body.get("delete", []), body.get("mules", []), body.get("expect"), body.get("reason", "organize"))}
            status = 200
        except GameRunning as e:
            result, status = {"error": str(e), "running": True}, 409
        except SavesChanged as e:
            result, status = {"error": str(e), "changed": True}, 409
        except Interrupted as e:
            result, status = {"error": str(e), "interrupted": e.backup}, 409
        except BadRequest as e:
            result, status = {"error": str(e)}, 400
        except Exception as e:
            result, status = {"error": str(e)}, 500
        data = json.dumps(result).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def translate_path(self, path):
        # Static files from web_dir only
        rel = os.path.normpath(path.split("?")[0]).lstrip("/")
        return os.path.join(self.web_dir, rel)


class Server(ThreadingHTTPServer):
    # The app asks for every save and icon at once; the default backlog of 5 resets the connections past it
    request_queue_size = 128


def serve(web_dir, save_folder, icon_dir, backup_dir, loadouts_file, on_close=lambda: None, port=PORT):
    """Start the server in a thread; save_folder is a function, so a new save folder is picked up. loadouts_file: where
    the saved loadouts are kept. on_close runs in a request thread when the app's close button is pressed."""
    bound = {"web_dir": web_dir, "save_folder": staticmethod(save_folder), "icon_dir": icon_dir, "backup_dir": backup_dir, "loadouts_file": loadouts_file, "on_close": staticmethod(on_close)}
    handler = type("BoundHandler", (Handler,), bound)
    server = Server(("127.0.0.1", port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server

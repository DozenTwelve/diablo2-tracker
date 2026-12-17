# python3 test_tracker.py [sprite dir]: checks tracker.py; with a sprite dir (data/hd/global/ui/items) also converts the real icons.
import base64
import json
import os
import struct
import sys
import tempfile
import time
import urllib.request
import zlib
from urllib.error import HTTPError
from urllib.parse import quote

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "py_modules"))
import tracker  # noqa: E402

# A 2x1 sprite: red, transparent
sprite = b"SpA1" + struct.pack("<HHII", 31, 2, 2, 1) + bytes(24) + bytes([255, 0, 0, 255, 0, 0, 0, 0])
data = tracker.sprite_to_png(sprite)
assert data[:8] == b"\x89PNG\r\n\x1a\n"
width, height = struct.unpack(">II", data[16:24])
assert (width, height) == (2, 1)
idat = data[data.index(b"IDAT") + 4 : data.index(b"IEND") - 8]
assert zlib.decompress(idat) == b"\x00" + bytes([255, 0, 0, 255, 0, 0, 0, 0])

with tempfile.TemporaryDirectory() as tmp:
    home = os.path.join(tmp, "home")
    prefix = "compatdata/123/pfx/drive_c/users/steamuser/Saved Games/Diablo II Resurrected"
    steamapps = os.path.join(home, ".local/share/Steam/steamapps")
    old = os.path.join(steamapps, prefix)
    os.makedirs(old)
    open(os.path.join(old, "Old.d2s"), "wb").write(b"old")
    os.utime(os.path.join(old, "Old.d2s"), (0, 0))
    # The game on the SD card: its prefix is in that library, listed in libraryfolders.vdf
    sd = os.path.join(tmp, "sd card")
    saves = os.path.join(sd, "steamapps", prefix)
    os.makedirs(saves)
    open(os.path.join(steamapps, "libraryfolders.vdf"), "w").write(f'"libraryfolders"\n{{\n "0"\n {{\n  "path"\t\t"{home}/.local/share/Steam"\n }}\n "1"\n {{\n  "path"\t\t"{sd}"\n }}\n}}\n')
    for name in ["Zanna.d2s", "Mule 二.d2s", "SharedStash.d2i", "Zanna.key", "Zanna.ma1", "Zanna-old.d2s", "OLD.D2S"]:
        open(os.path.join(saves, name), "wb").write(name.encode())
    assert tracker.save_dir(home) == saves  # the newest saves, on the SD card
    os.makedirs(os.path.join(sd, "steamapps/common/Diablo II Resurrected/Data"))
    assert tracker.game_data_dir(home) == os.path.join(sd, "steamapps/common/Diablo II Resurrected/Data")

    # pgrep failing is not "the game is not running"
    fake = os.path.join(tmp, "bin")
    os.makedirs(fake)
    path = os.environ["PATH"]
    for code, running in ((0, True), (1, False), (2, None), ("killed", None)):
        open(os.path.join(fake, "pgrep"), "w").write("#!/bin/sh\nkill -9 $$\n" if code == "killed" else f"#!/bin/sh\nexit {code}\n")
        os.chmod(os.path.join(fake, "pgrep"), 0o755)
        os.environ["PATH"] = fake + os.pathsep + path
        try:
            assert tracker.game_running() is running
        except RuntimeError:
            assert running is None
    os.environ["PATH"] = path
    assert tracker.list_saves(saves) == ["Mule 二.d2s", "SharedStash.d2i", "Zanna-old.d2s", "Zanna.d2s"]

    web, icons = os.path.join(tmp, "web"), os.path.join(tmp, "icons")
    os.makedirs(web)
    open(os.path.join(web, "index.html"), "w").write("app")
    os.makedirs(os.path.join(icons, "axe"))
    open(os.path.join(icons, "axe/hand_axe.png"), "wb").write(data)
    backups = os.path.join(tmp, "backups")
    closed = []
    loadouts = os.path.join(tmp, "runtime", "loadouts.json")
    server = tracker.serve(web, lambda: saves, icons, backups, loadouts, on_close=lambda: closed.append(1), port=0)
    base = f"http://127.0.0.1:{server.server_address[1]}"
    get = lambda path: urllib.request.urlopen(base + path).read()

    def missing(path):
        try:
            get(path)
        except HTTPError as e:
            return e.code == 404
        return False

    assert json.loads(get("/api/saves")) == tracker.list_saves(saves)
    assert json.loads(get("/api/interrupted")) == {"backup": None}
    # The app asks for every save and icon at once
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(64) as pool:
        assert all(pool.map(lambda _: get("/api/saves/Zanna.d2s") == b"Zanna.d2s", range(200)))
    assert get("/api/saves/" + quote("Mule 二.d2s")) == "Mule 二.d2s".encode()
    assert missing("/api/saves/Zanna.key") and missing("/api/saves/..%2f..%2fetc%2fpasswd")
    assert get("/items/axe/hand_axe.webp") == data
    assert missing("/items/../web/index.webp") and missing("/items/axe/none.webp")
    assert get("/characters/Zanna") == b"app" and get("/") == b"app"
    assert get("/../../../etc/passwd") == b"app"
    assert missing("/assets/index-old.js")  # an old page's script, after an update: not index.html in its place
    assert urllib.request.urlopen(base + "/").headers["Cache-Control"] == "no-cache"
    try:
        urllib.request.urlopen(urllib.request.Request(base + "/index.html", method="HEAD", headers={"Host": "evil.example"}))
        raise AssertionError("HEAD served another host")
    except HTTPError as e:
        assert e.code == 403

    def post(body, origin=base, kind="application/json", path="/api/write"):
        if path == "/api/write":  # the hashes of the saves there now, as the page sends them
            body = {"expect": tracker._hashes(saves), **body}
        request = urllib.request.Request(base + path, json.dumps(body).encode(), {"Origin": origin, "Content-Type": kind})
        try:
            response = urllib.request.urlopen(request)
            return response.status, json.loads(response.read() or "null")
        except HTTPError as e:
            return e.code, None

    assert post({}, origin="http://evil.example", path="/api/close")[0] == 403 and not closed
    assert post({}, path="/api/close")[0] == 204 and closed
    new = [{"name": "UW-A.d2s", "data": base64.b64encode(b"mule").decode(), "template": "Zanna"}]
    assert post({"files": new}, origin="http://evil.example")[0] == 403
    assert post({"files": new}, kind="text/plain")[0] == 403
    assert post({"files": [{"name": "../x.d2s", "data": ""}]})[0] == 500
    assert post({"files": new, "expect": None})[0] == 400  # without the hashes the page read: refused
    tracker.game_running = lambda: True
    assert post({"files": new})[0] == 409
    tracker.game_running = lambda: False
    status, result = post({"files": new})
    assert status == 200, result
    assert open(os.path.join(saves, "UW-A.d2s"), "rb").read() == b"mule"
    assert open(os.path.join(saves, "UW-A.key"), "rb").read() == b"Zanna.key"  # copied from the template
    # D2R lists characters by when their save changed: a new mule takes its template's time, a rewritten save keeps its own
    assert os.path.getmtime(os.path.join(saves, "UW-A.d2s")) == os.path.getmtime(os.path.join(saves, "Zanna.d2s"))
    os.utime(os.path.join(saves, "UW-A.d2s"), (1000000000, 1000000000))
    time.sleep(1)
    assert post({"files": [{**new[0], "data": base64.b64encode(b"mule 2").decode()}]})[0] == 200
    assert os.path.getmtime(os.path.join(saves, "UW-A.d2s")) == 1000000000
    assert os.listdir(result["backup"]) and "UW-A.d2s" not in os.listdir(result["backup"])
    assert not [f for f in os.listdir(saves) if f.endswith(".tmp")]

    # A write that fails half way puts the folder back as it was
    os.mkdir(os.path.join(saves, "Bad.d2s"))
    before = sorted(os.listdir(saves))
    broken = [{"name": "UW-B.d2s", "data": base64.b64encode(b"x").decode(), "template": "Zanna"}, {"name": "Bad.d2s", "data": ""}]
    time.sleep(1)  # backups are named by the second
    assert post({"files": broken})[0] == 500
    assert sorted(os.listdir(saves)) == before, (sorted(os.listdir(saves)), before)
    os.rmdir(os.path.join(saves, "Bad.d2s"))

    # Emptied characters the player chose go, with their other files; never one being written
    assert post({"files": new, "delete": ["UW-A"]})[0] == 500
    assert post({"files": new, "delete": ["../Zanna"]})[0] == 500
    # A clean deletes TRASH mules and writes nothing; anything else is refused before the backup
    before = sorted(os.listdir(saves)), len(os.listdir(backups))
    assert post({"files": new, "delete": ["Zanna"], "reason": "../x"})[0] == 400
    assert post({"files": [], "delete": ["Zanna"], "reason": "clean"})[0] == 400
    assert post({"files": new, "delete": [], "reason": "clean"})[0] == 400
    assert post({"files": [], "delete": ["TRASH-A", "TRASH-1"], "reason": "clean"})[0] == 400
    assert (sorted(os.listdir(saves)), len(os.listdir(backups))) == before
    open(os.path.join(saves, "htrash-b.d2s"), "wb").write(b"junk")
    open(os.path.join(saves, "htrash-b.key"), "wb").write(b"junk")
    time.sleep(1)
    assert post({"files": [], "delete": ["htrash-b"], "reason": "clean"})[0] == 200
    assert not [f for f in os.listdir(saves) if f.startswith("htrash-b.")]
    assert tracker.list_backups(backups, saves)[0]["reason"] == "clean"  # labelled as a TRASH clean
    # Putting on a loadout writes like organizing, labelled as such; a clean still can't write files under that label
    time.sleep(1)
    assert post({"files": [{**new[0], "data": base64.b64encode(b"mule 3").decode()}], "reason": "loadout"})[0] == 200
    assert tracker.list_backups(backups, saves)[0]["reason"] == "loadout" and open(os.path.join(saves, "UW-A.d2s"), "rb").read() == b"mule 3"
    assert post({"files": new, "delete": ["TRASH-A"], "reason": "clean"})[0] == 400
    time.sleep(1)
    status, result = post({"files": new, "delete": ["Zanna"]})
    assert status == 200, result
    assert "Zanna-old.d2s" in os.listdir(saves)  # another character whose name starts the same
    assert not {"Zanna.d2s", "Zanna.key", "Zanna.ma1"} & set(os.listdir(saves)) and {"Zanna.d2s", "Zanna.key", "Zanna.ma1"} <= set(os.listdir(result["backup"]))

    # Deleting that fails half way puts the folder back too
    open(os.path.join(saves, "Gone.d2s"), "wb").write(b"gone")
    os.mkdir(os.path.join(saves, "Gone.ma1"))
    before = sorted(os.listdir(saves))
    time.sleep(1)
    assert post({"files": new, "delete": ["Gone"]})[0] == 500
    assert sorted(os.listdir(saves)) == before and open(os.path.join(saves, "Gone.d2s"), "rb").read() == b"gone"
    os.rmdir(os.path.join(saves, "Gone.ma1"))

    # A backup cut short (an unreadable file here; a full disk on the Deck) is neither kept nor listed
    listed = json.loads(get("/api/backups"))
    locked = os.path.join(saves, "Locked.key")  # not a save: the hashes read only those
    open(locked, "wb").write(b"x")
    os.chmod(locked, 0)
    assert post({"files": new})[0] == 500
    os.chmod(locked, 0o644)
    os.remove(locked)
    assert json.loads(get("/api/backups")) == listed and not [n for n in os.listdir(backups) if n.endswith(".partial")]
    # Two in one second get two names; the same saves again make no new one; a stray file named like one is no backup
    tracker._backup(saves, backups, {"reason": "organize"})
    count = len(tracker.list_backups(backups))
    again = tracker._backup(saves, backups, {"reason": "restore", "from": "x"})  # same saves: that backup, now the newest
    assert len(tracker.list_backups(backups)) == count
    assert tracker.list_backups(backups)[0] == {"reason": "restore", "from": "x", "name": os.path.basename(again), "characters": 4}
    open(os.path.join(saves, "Spare.d2s"), "wb").write(b"spare")
    second = tracker._backup(saves, backups, {"reason": "organize"})
    assert len(tracker.list_backups(backups)) == count + 1 and os.path.basename(second) != os.path.basename(again)
    os.remove(os.path.join(saves, "Spare.d2s"))
    tracker.shutil.rmtree(second)
    open(os.path.join(backups, "20000101-000000"), "w").write("not a backup")

    # Backups, newest first, and putting one back: the folder's saves become exactly those of that backup, after a
    # backup of itself; settings and loot filters stay as they are
    listed = json.loads(get("/api/backups"))
    assert [b["name"] for b in listed] == sorted((n for n in os.listdir(backups) if n != "20000101-000000"), reverse=True)
    zanna = os.path.basename(result["backup"])  # made before Zanna was deleted
    assert next(b for b in listed if b["name"] == zanna) == {"name": zanna, "reason": "organize", "characters": 4}  # Zanna, Zanna-old, Mule 二, UW-A
    assert post({"name": "../web"}, path="/api/restore")[0] == 500 and post({"name": "20990101-000000"}, path="/api/restore")[0] == 500
    tracker.game_running = lambda: True
    assert post({"name": zanna}, path="/api/restore")[0] == 409
    tracker.game_running = lambda: False
    os.mkdir(os.path.join(saves, "my old saves"))  # a folder the player keeps there
    open(os.path.join(saves, "Settings.json"), "w").write("changed since")
    now = os.path.join(tmp, "saves before restoring")
    tracker.shutil.copytree(saves, now)
    time.sleep(1)
    status, restored = post({"name": zanna}, path="/api/restore")
    assert status == 200, restored
    assert tracker._same_saves(saves, os.path.join(backups, zanna)) and "Zanna.ma1" in os.listdir(saves)
    assert os.path.isdir(os.path.join(saves, "my old saves")) and ".d2r-backup.json" not in os.listdir(saves)
    assert open(os.path.join(saves, "Settings.json")).read() == "changed since"
    assert tracker._same_saves(now, restored["backup"])  # the saves as they were before, to undo the restore
    assert post({"name": zanna}, origin="http://evil.example", path="/api/restore")[0] == 403

    # Deleting a backup: only a name from the listing, only from the app itself
    assert post({"name": zanna}, origin="http://evil.example", path="/api/delete-backup")[0] == 403
    assert post({"name": "../web"}, path="/api/delete-backup")[0] == 500 and os.path.isdir(web)
    assert post({"name": "20000101-000000"}, path="/api/delete-backup")[0] == 500  # the stray file, no backup
    assert post({"name": zanna}, path="/api/delete-backup")[0] == 200
    assert zanna not in [b["name"] for b in json.loads(get("/api/backups"))] and not os.path.exists(os.path.join(backups, zanna))

    # Loadouts: none before the first save; kept whole, only from the app itself, never touching the saves
    before = tracker._hashes(saves)
    assert json.loads(get("/api/loadouts")) == {"loadouts": []}
    doc = {"loadouts": [{"id": "1", "name": "MF 魔法", "character": "Zanna", "pieces": [{"id": "amu:1:Unique", "place": "equipped", "slot": "Neck"}]}]}
    assert post(doc, origin="http://evil.example", path="/api/loadouts")[0] == 403
    assert post(doc, kind="text/plain", path="/api/loadouts")[0] == 403
    assert not os.path.exists(loadouts)
    assert post(doc, path="/api/loadouts") == (200, {})
    assert json.loads(get("/api/loadouts")) == doc
    for bad in ({"loadouts": "x"}, [], {"loadouts": [1]}, {"loadouts": [{"name": "x" * tracker.LOADOUTS_MAX}]}):
        assert post(bad, path="/api/loadouts")[0] == 400
    assert json.loads(get("/api/loadouts")) == doc and not [f for f in os.listdir(os.path.dirname(loadouts)) if f.endswith(".tmp")]
    assert tracker._hashes(saves) == before
    open(loadouts, "w").write("{broken")  # never answered as none: the page's next save would overwrite it
    try:
        get("/api/loadouts")
        raise AssertionError("served a broken loadouts file")
    except HTTPError as e:
        assert e.code == 500
    os.remove(loadouts)

    # Only requests to 127.0.0.1 itself: another name pointed at it (DNS rebinding) gets nothing
    request = urllib.request.Request(base + "/api/saves", headers={"Host": "evil.example"})
    try:
        urllib.request.urlopen(request)
        raise AssertionError("served a request for another host")
    except HTTPError as e:
        assert e.code == 403
    server.shutdown()

    # Backups say why they were made, going back and forth doesn't pile them up, the newest KEEP stay besides the oldest
    folder, root = os.path.join(tmp, "f"), os.path.join(tmp, "b")
    os.makedirs(folder)
    put = lambda data: tracker.write_saves(folder, [{"name": "A.d2s", "bytes": data}], root, expect=tracker._hashes(folder))
    names = lambda: [b["name"] for b in tracker.list_backups(root, folder)]
    read = lambda path: open(path, "rb").read()
    put(b"1")  # backs up the empty folder: the oldest, kept for good
    empty = names()[0]
    put(b"2")  # backs up "1"
    one = tracker.list_backups(root, folder)[0]
    assert one["reason"] == "organize" and read(os.path.join(root, one["name"], "A.d2s")) == b"1"
    undo = os.path.basename(tracker.restore_backup(folder, root, one["name"]))  # backs up "2", puts "1" back
    assert read(os.path.join(folder, "A.d2s")) == b"1"
    assert tracker.list_backups(root, folder)[0] == {"reason": "restore", "from": one["name"], "name": undo, "characters": 1}
    count = len(names())
    for _ in range(6):  # back and forth: the state not current is always second, and has a backup already
        tracker.restore_backup(folder, root, names()[1])
    assert len(names()) == count and read(os.path.join(root, names()[0], "A.d2s")) != read(os.path.join(folder, "A.d2s"))
    assert tracker.restore_backup(folder, root, names()[0])  # the newest is always the undo point
    for i in range(12):
        put(f"new {i}".encode())
    assert len(names()) == tracker.KEEP + 1 and names()[-1] == empty
    try:
        tracker.restore_backup(folder, root, empty)
        raise AssertionError("restored a backup without characters")
    except ValueError:
        pass
    target = names()[tracker.KEEP - 1]  # the oldest of the newest KEEP
    tracker.restore_backup(folder, root, target)  # a backup restored stays, though past KEEP now
    assert target in names() and names()[-1] == empty

    # Mules go below the other characters in D2R's list (by save time), in the order given
    open(os.path.join(folder, "Main.d2s"), "wb").write(b"main")
    os.utime(os.path.join(folder, "Main.d2s"), (5000, 5000))
    tracker.write_saves(folder, [{"name": "B-A.d2s", "bytes": b"mule"}], root, mules=["A", "B-A"], expect=tracker._hashes(folder))  # in the page's order
    when = lambda n: os.path.getmtime(os.path.join(folder, n))
    assert when("A.d2s") < 5000 and when("B-A.d2s") < when("A.d2s") and when("Main.d2s") == 5000

    # The page's plan must be for the saves there now: a game save or another write in between refuses it
    expect = tracker._hashes(folder)
    open(os.path.join(folder, "A.d2s"), "ab").write(b"played")
    try:
        tracker.write_saves(folder, [{"name": "A.d2s", "bytes": b"plan"}], root, expect=expect)
        raise AssertionError("wrote over saves the page didn't read")
    except tracker.SavesChanged:
        pass
    tracker.write_saves(folder, [{"name": "A.d2s", "bytes": b"plan"}], root, expect=tracker._hashes(folder))
    assert read(os.path.join(folder, "A.d2s")) == b"plan"
    # Restoring the saves that are there already does nothing
    same = tracker._backup(folder, root, {"reason": "organize"})
    assert tracker.restore_backup(folder, root, os.path.basename(same)) is None

    # A backup from an older plugin version (no folder recorded) is never reused nor taken for this folder's oldest
    legacy = os.path.join(root, "20000101-000000")
    os.makedirs(legacy)
    open(os.path.join(legacy, "A.d2s"), "wb").write(b"legacy")
    oldest = tracker._ours(root, folder)[-1]["name"]  # the empty folder, before the first write
    kept = read(os.path.join(folder, "A.d2s"))
    os.remove(os.path.join(folder, "A.d2s"))  # the saves now equal the oldest backup: it is not the one reused
    made = os.path.basename(tracker._backup(folder, root, {"reason": "organize"}))
    open(os.path.join(folder, "A.d2s"), "wb").write(kept)
    assert made != oldest and tracker._ours(root, folder)[-1]["name"] == oldest and "20000101-000000" in names()

    # Another save folder (another prefix) has its own backups: never listed nor restored here
    other = os.path.join(tmp, "other")
    os.makedirs(other)
    open(os.path.join(other, "B.d2s"), "wb").write(b"b")
    tracker.write_saves(other, [{"name": "B.d2s", "bytes": b"b2"}], root, expect=tracker._hashes(other))
    theirs = tracker.list_backups(root, other)[0]["name"]
    assert theirs not in names()
    try:
        tracker.restore_backup(folder, root, theirs)
        raise AssertionError("restored another folder's backup")
    except ValueError:
        pass

    # Cut off with the rollback failing too: the backup that leads back is flagged until something succeeds
    write, put_back = tracker._write, tracker._put_back
    tracker._write = tracker._put_back = lambda *args: (_ for _ in ()).throw(OSError("power cut"))
    try:
        put(b"half")
    except IOError as e:
        assert "restoring failed" in str(e)
    tracker._write, tracker._put_back = write, put_back
    flagged = [b for b in tracker.list_backups(root, folder) if b.get("interrupted")]
    assert len(flagged) == 1
    # No write until it is restored or dismissed: one would take its flag, and _prune would delete it later
    try:
        put(b"again")
        raise AssertionError("wrote over an interrupted write")
    except tracker.Interrupted as e:
        assert e.backup == flagged[0]["name"]
    try:
        tracker.dismiss_interrupted(root, names()[1])  # a stale page: not the interrupted one
        raise AssertionError("dismissed another backup")
    except ValueError:
        pass
    tracker.dismiss_interrupted(root, flagged[0]["name"])
    # Kept for good, past KEEP (renamed newest when the saves are those again, flag and all)
    kept = lambda data: [n for n in names() if tracker._info(root, n).get("interrupted") and read(os.path.join(root, n, "A.d2s")) == data]
    before = read(os.path.join(root, flagged[0]["name"], "A.d2s"))
    for i in range(tracker.KEEP + 2):
        put(f"after {i}".encode())
    assert kept(before)
    assert not [b for b in tracker.list_backups(root, folder) if b.get("interrupted")]
    # Restoring the interrupted one clears it as before; restoring another keeps it for good
    for restored in (True, False):
        tracker._write = tracker._put_back = lambda *args: (_ for _ in ()).throw(OSError("power cut"))
        try:
            put(b"half " + bytes([restored]))
        except IOError:
            pass
        tracker._write, tracker._put_back = write, put_back
        cut = next(b["name"] for b in tracker.list_backups(root, folder) if b.get("interrupted"))
        before = read(os.path.join(root, cut, "A.d2s"))
        tracker.restore_backup(folder, root, cut if restored else names()[2])
        assert tracker._pending(root) is None
        put(b"whole " + bytes([restored]))
        if not restored:
            for i in range(tracker.KEEP + 2):
                put(f"later {i}".encode())
            assert kept(before)

    # A write cut off between two files leaves items twice, never nowhere: new files first, the shared stash last
    order = tempfile.mkdtemp(dir=tmp)
    for name in ("Old.d2s", "SharedStash.d2i"):
        open(os.path.join(order, name), "wb").write(b"before")
    renamed = []
    replace = tracker.os.replace
    tracker.os.replace = lambda a, b: (renamed.append(os.path.basename(b)), replace(a, b))
    files = [{"name": n, "bytes": b"after"} for n in ("SharedStash.d2i", "Old.d2s", "New.d2s")]
    tracker.write_saves(order, files, root, expect=tracker._hashes(order))
    tracker.os.replace = replace
    saved = [n for n in renamed if n.endswith((".d2s", ".d2i"))]
    assert saved == ["New.d2s", "Old.d2s", "SharedStash.d2i"], saved

    # One save twice (a loadout's mule: first holding both, then as it ends up): in order, each read back against its
    # own bytes, one backup, the last version kept
    twice = tempfile.mkdtemp(dir=tmp)
    open(os.path.join(twice, "Mule.d2s"), "wb").write(b"before")
    open(os.path.join(twice, "Main.d2s"), "wb").write(b"main")
    backups = len(tracker.list_backups(root, twice))
    renamed.clear()
    tracker.os.replace = lambda a, b: (renamed.append((os.path.basename(b), open(a, "rb").read())), replace(a, b))
    files = [{"name": "Mule.d2s", "bytes": b"both"}, {"name": "Main.d2s", "bytes": b"main2"}, {"name": "Mule.d2s", "bytes": b"final"}]
    tracker.write_saves(twice, files, root, expect=tracker._hashes(twice), reason="loadout")
    tracker.os.replace = replace
    saved = [n for n in renamed if n[0].endswith(".d2s")]
    assert saved == [("Mule.d2s", b"both"), ("Main.d2s", b"main2"), ("Mule.d2s", b"final")], saved
    assert read(os.path.join(twice, "Mule.d2s")) == b"final" and read(os.path.join(twice, "Main.d2s")) == b"main2"
    assert len(tracker.list_backups(root, twice)) == backups + 1

    def refused(error, fn, *args, **kwargs):
        try:
            fn(*args, **kwargs)
        except error as e:
            return e
        raise AssertionError(f"not refused: {fn.__name__} {args}")

    def fresh(**saves):
        folder, root = tempfile.mkdtemp(dir=tmp), tempfile.mkdtemp(dir=tmp)
        fill(folder, **saves)
        return folder, root

    def fill(folder, **saves):
        for name, data in saves.items():
            open(os.path.join(folder, name + ".d2s"), "wb").write(data)

    def failing(after):
        """os.replace into a folder of saves, failing from the nth save on."""
        left = [after]

        def replace_(a, b):
            if b.endswith(".d2s"):
                left[0] -= 1
                if left[0] < 0:
                    raise OSError("disk full")
            replace(a, b)

        return replace_

    # A save another program changes while the folder is backed up is never written over, whether the backup has the
    # old or the new one, or the save is back as it was by then and only the backup is wrong
    copy2 = tracker.shutil.copy2
    for before_copy, back in ((True, False), (False, False), (True, True)):
        folder, root = fresh(A=b"old", B=b"b")

        def racing(a, b, *args, **kwargs):
            if before_copy and a == os.path.join(folder, "A.d2s"):
                fill(folder, A=b"new loot")
            copy2(a, b, *args, **kwargs)
            if a == os.path.join(folder, "A.d2s") and (back or not before_copy):
                fill(folder, A=b"old" if back else b"new loot")

        tracker.shutil.copy2 = racing
        refused(tracker.SavesChanged, tracker.write_saves, folder, [{"name": "A.d2s", "bytes": b"plan"}], root, delete=["B"], expect=tracker._hashes(folder))
        tracker.shutil.copy2 = copy2
        assert read(os.path.join(folder, "A.d2s")) == (b"old" if back else b"new loot") and read(os.path.join(folder, "B.d2s")) == b"b"
        assert tracker._pending(root) is None

    def cut_off(folder, root, files):
        """A write cut off after its first save (power, a killed process): no rollback. Returns its backup's name."""

        class Killed(BaseException):
            pass

        def write_one(folder, files):
            write(folder, files[:1])
            raise Killed

        tracker._write = write_one
        refused(Killed, tracker.write_saves, folder, files, root, expect=tracker._hashes(folder))
        tracker._write = write
        return tracker._pending(root)

    plan = [{"name": "A.d2s", "bytes": b"a2"}, {"name": "B.d2s", "bytes": b"b2"}]
    for undone in (True, False):  # the failed restore's own rollback works or not
        folder, root = fresh(A=b"a0", B=b"b0")
        tracker.write_saves(folder, [{"name": "A.d2s", "bytes": b"a1"}], root, expect=tracker._hashes(folder))
        earlier = tracker.list_backups(root, folder)[0]["name"]
        cut = cut_off(folder, root, plan)
        half = tracker._hashes(folder)
        assert cut and cut != earlier
        # A failed restore, of the interrupted backup or of another one, leaves that backup the way back and writes refused
        for name in (cut, earlier, cut):
            seen = []
            failed = failing(1)
            tracker.os.replace = lambda a, b: (seen.append(tracker._pending(root)), failed(a, b))
            if undone:
                # The rollback replaces files again: let it through
                def put(target, source, times=[0]):
                    times[0] += 1
                    if times[0] % 2 == 0:
                        tracker.os.replace = replace
                    return put_back(target, source)

                tracker._put_back = put
            assert ("back as it was" if undone else "restoring failed") in str(refused(IOError, tracker.restore_backup, folder, root, name))
            tracker.os.replace, tracker._put_back = replace, put_back
            assert set(seen) == {cut}, "PENDING names another backup while restoring"
            assert not undone or tracker._hashes(folder) == half
            assert refused(tracker.Interrupted, tracker.write_saves, folder, plan, root, expect=tracker._hashes(folder)).backup == cut
            # ... and that backup can't be deleted
            refused(ValueError, tracker.delete_backup, root, cut, folder)
            assert next(b for b in tracker.list_backups(root, folder) if b["name"] == cut)["interrupted"]
        tracker.restore_backup(folder, root, cut)
        assert read(os.path.join(folder, "A.d2s")) == b"a1" and read(os.path.join(folder, "B.d2s")) == b"b0"
        tracker.write_saves(folder, plan, root, expect=tracker._hashes(folder))

    # Cut off before anything was written: restoring another backup must not rename the interrupted one
    folder, root = fresh(A=b"a0")
    tracker.write_saves(folder, [{"name": "A.d2s", "bytes": b"a1"}], root, expect=tracker._hashes(folder))
    tracker.write_saves(folder, [{"name": "A.d2s", "bytes": b"a2"}], root, expect=tracker._hashes(folder))
    cut = os.path.basename(tracker._backup(folder, root, {"reason": "organize"}))
    tracker._mark(root, cut)
    tracker.os.replace = failing(0)
    refused(IOError, tracker.restore_backup, folder, root, tracker.list_backups(root, folder)[1]["name"])
    tracker.os.replace = replace
    assert tracker._pending(root) == cut and os.path.isdir(os.path.join(root, cut))
    # Dismissed, it can be deleted
    tracker.dismiss_interrupted(root, cut)
    tracker.delete_backup(root, cut, folder)

    # A PENDING that can't be read, or names a backup that is gone, refuses writes until dismissed or something is restored
    for mark in ('{"bac', "[]", '{"backup": "../x"}', '{"backup": "20000101-000000Z"}'):
        for way_out in ("dismiss", "restore"):
            folder, root = fresh(A=b"a0")
            tracker.write_saves(folder, [{"name": "A.d2s", "bytes": b"a1"}], root, expect=tracker._hashes(folder))
            open(os.path.join(root, tracker.PENDING), "w").write(mark)
            shown = refused(tracker.Interrupted, tracker.write_saves, folder, plan, root, expect=tracker._hashes(folder)).backup
            assert shown and shown == tracker._pending(root)
            if way_out == "dismiss":
                tracker.dismiss_interrupted(root, shown)
            else:
                tracker.restore_backup(folder, root, tracker.list_backups(root, folder)[0]["name"])
            tracker.write_saves(folder, plan, root, expect=tracker._hashes(folder))

    # A restore cut off at any step leaves characters in the folder: what the backup doesn't have goes last
    folder, root = fresh(A=b"a")
    only_a = os.path.basename(tracker._backup(folder, root, {"reason": "organize"}))
    os.remove(os.path.join(folder, "A.d2s"))
    fill(folder, B=b"b")
    tracker.os.replace = failing(0)
    refused(OSError, tracker._put_back, folder, os.path.join(root, only_a))
    tracker.os.replace = replace
    assert tracker.list_saves(folder) == ["B.d2s"]
    tracker._put_back(folder, os.path.join(root, only_a))
    assert tracker.list_saves(folder) == ["A.d2s"]

    # A save another program adds while the files are copied back is in no backup: it stays
    fill(folder, B=b"b")
    for left in ("A.d2s.tmp", "B.d2s.tmp"):  # and what a write cut off left beside them doesn't stop it
        with open(os.path.join(folder, left), "wb") as f:
            f.write(b"half")
    tracker.os.replace = lambda a, b: (fill(folder, New=b"synced"), replace(a, b))
    tracker._put_back(folder, os.path.join(root, only_a))
    tracker.os.replace = replace
    assert tracker.list_saves(folder) == ["A.d2s", "New.d2s"] and not [f for f in os.listdir(folder) if f.endswith(".tmp")]

    # The same for one it changes meanwhile
    fill(folder, B=b"b")
    tracker.os.replace = lambda a, b: (fill(folder, B=b"synced"), replace(a, b))
    saves_in = tracker._saves_in
    tracker._saves_in = lambda f: saves_in(f) | {"Vanished.d2s"}  # and one it takes away before it is read
    tracker._put_back(folder, os.path.join(root, only_a))
    tracker.os.replace, tracker._saves_in = replace, saves_in
    assert read(os.path.join(folder, "B.d2s")) == b"synced"
    os.rename(os.path.join(folder, "B.d2s"), os.path.join(folder, "New.d2s"))

    # One taken away just before it is deleted is no failure
    remove = os.remove
    os.remove = lambda path: (remove(path), remove(path))
    tracker._put_back(folder, os.path.join(root, only_a))
    os.remove = remove
    assert tracker.list_saves(folder) == ["A.d2s"]
    fill(folder, New=b"n")

    # One that can't be deleted fails the restore, also when the folder can't be looked at
    remove, exists = os.remove, os.path.exists
    os.remove = lambda path, **more: (_ for _ in ()).throw(PermissionError(path))
    os.path.exists = lambda path: not path.startswith(folder) and exists(path)
    try:
        refused(PermissionError, tracker._put_back, folder, os.path.join(root, only_a))
    finally:
        os.remove, os.path.exists = remove, exists

    # Restoring into a folder without saves, cut off: the interrupted backup is one that can be restored
    os.remove(os.path.join(folder, "A.d2s"))
    os.remove(os.path.join(folder, "New.d2s"))
    tracker._put_back = lambda *args: (_ for _ in ()).throw(KeyboardInterrupt)
    refused(KeyboardInterrupt, tracker.restore_backup, folder, root, only_a)
    tracker._put_back = put_back
    assert tracker._pending(root) == only_a
    tracker.restore_backup(folder, root, only_a)
    assert tracker.list_saves(folder) == ["A.d2s"] and tracker._pending(root) is None

    # The backup's final name and PENDING are on disk before the first save is replaced
    for restoring, cut in ((False, False), (True, False), (True, True)):
        folder, root = fresh(A=b"a0")
        tracker.write_saves(folder, [{"name": "A.d2s", "bytes": b"a1"}], root, expect=tracker._hashes(folder))
        first = tracker.list_backups(root, folder)[0]["name"]
        if cut:  # PENDING is there already, and stays
            tracker._mark(root, first)
        steps = []
        fsync, rename = tracker.os.fsync, tracker.os.rename
        tracker.os.fsync = lambda fd: (steps.append("root on disk") if os.path.samestat(os.fstat(fd), os.stat(root)) else None, fsync(fd))
        tracker.os.rename = lambda a, b: (steps.append("backup named"), rename(a, b))
        tracker.os.replace = lambda a, b: (steps.append("PENDING" if b.endswith(tracker.PENDING) else "save" if b.endswith(".d2s") else "other"), replace(a, b))
        if restoring:
            tracker.restore_backup(folder, root, first)
        else:
            tracker.write_saves(folder, [{"name": "A.d2s", "bytes": b"a2"}], root, expect=tracker._hashes(folder))
        tracker.os.fsync, tracker.os.rename, tracker.os.replace = fsync, rename, replace
        steps = steps[: steps.index("save")]
        assert "root on disk" in steps[steps.index("backup named") :] and (cut or "root on disk" in steps[steps.index("PENDING") :]), steps

    # main.py, with a stand-in for Decky's module
    import asyncio
    import types

    runtime = os.path.join(tmp, "plugin runtime")
    sys.modules["decky"] = types.SimpleNamespace(DECKY_USER_HOME=home, DECKY_PLUGIN_DIR=tmp, DECKY_PLUGIN_RUNTIME_DIR=runtime)
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import main  # noqa: E402

    plugin = main.Plugin()
    folder = tracker.save_dir(home, main.BACKUPS)
    # Pickup alerts see a save whose content changed but whose time was kept, as a loadout put on leaves it
    seen = asyncio.run(plugin.save_changes({}))["changed"]
    known = {f["name"]: f["ctime"] for f in seen}
    name = seen[0]["name"]
    assert not asyncio.run(plugin.save_changes(known))["changed"]
    time.sleep(0.05)
    mtime = os.path.getmtime(os.path.join(folder, name))
    tracker.write_saves(folder, [{"name": name, "bytes": b"put on"}], main.BACKUPS, expect=tracker._hashes(folder), reason="loadout")
    assert os.path.getmtime(os.path.join(folder, name)) == mtime
    assert [f["name"] for f in asyncio.run(plugin.save_changes(known))["changed"]] == [name]
    # No saves left but a backup of them: the panel is told, so it can open the page that restores it
    for f in tracker.list_saves(folder):
        os.remove(os.path.join(folder, f))
    status = asyncio.run(plugin.status())
    assert status["saves"] == 0 and status["backups"] == 1
    tracker.restore_backup(folder, main.BACKUPS, tracker.list_backups(main.BACKUPS, folder)[0]["name"])
    assert asyncio.run(plugin.status())["saves"] == len(seen)
    # Backups that can't be listed don't take the panel down
    list_backups = tracker.list_backups
    tracker.list_backups = lambda *args: (_ for _ in ()).throw(PermissionError("unreadable"))
    asyncio.run(plugin.status())
    for f in tracker.list_saves(folder):
        os.remove(os.path.join(folder, f))
    assert asyncio.run(plugin.status())["backups"] == 0
    # One without characters can't be restored
    tracker.list_backups = lambda *args: [{"characters": 0}, {"characters": 2}]
    assert asyncio.run(plugin.status())["backups"] == 1
    tracker.list_backups = list_backups

if len(sys.argv) > 1:
    with tempfile.TemporaryDirectory() as out:
        print(tracker.convert_sprites(sys.argv[1], out), "icons converted")
print("tracker ok")

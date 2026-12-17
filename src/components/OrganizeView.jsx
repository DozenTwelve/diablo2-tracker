import { useEffect, useMemo, useState } from "react";
import { codeOfNumber, idOf, keyOf, labelOf } from "../lib/gameData";
import { deckBackups, deckInterrupted, deckSaveFiles, deleteDeckBackup, dismissDeckInterrupted, hashes, onDeck, restoreDeck, toBase64, writeDeck } from "../lib/deck";
import { roleOf } from "../lib/inventory";
import { LOCALES, t } from "../lib/i18n";
import { SKILL } from "../lib/links";
import { byMuleName, filesOfCharacter, isJunk, muleTimes, organizeFiles, roundTrips, trashMules } from "../lib/organize";
import { modeLabel, modeOfCharacter, modeOfStash } from "../lib/modes";
import { loadParser, recordOf, saveFolder, statsOf } from "../lib/parseSaves";
import { describeStats } from "../lib/stats";
import { Link } from "../lib/router";
import { loadoutsKnown, useLoadoutIds } from "../lib/useLoadoutIds";
import { useStoredState } from "../lib/useStoredState";
import { zip } from "../lib/zip";
import OrganizeDemo from "./OrganizeDemo";
import PageTitle from "./PageTitle";
import Segmented from "./Segmented";
import { Tooltip, tipHandlers, useTip } from "./StashGrid";

const isSave = (name) => /\.d2[si]$/i.test(name);
// The second button of a two-step confirm, with its warning and a cancel button. Not the second click of a double
// click on the button that was in this place (500 ms), nor a held key repeating
export function ConfirmButton({ warn, at, busy, onConfirm, onCancel, lang, children }) {
  return (
    <>
      {warn && <span className="text-sm text-red-400">{warn}</span>}
      <button className="gothic-btn gothic-btn-small" disabled={busy} onKeyDown={(e) => e.repeat && e.preventDefault()} onClick={() => Date.now() - at > 500 && onConfirm()}>
        {children}
      </button>
      <button className="text-sm gothic-text-muted" disabled={busy} onClick={onCancel}>
        {t("cancel", lang)}
      </button>
    </>
  );
}
const COMPANIONS = ["ctl", "key", "ma0", "map"]; // a character's other files, copied from the template for new mules

const sameBytes = (a, b) => a?.length === b.length && a.every((x, i) => x === b[i]);

// /organize: sort the mules and the chosen inbox pages of the shared stash (src/lib/organize.js), show what
// would happen, then hand the result back. On the web: a zip download of the whole organized folder (rawFiles: the
// files as last picked, kept in memory only; picker asks for them again). On the Steam Deck: the plugin backs
// up the save folder and writes. Emptied characters no new mule reuses can be ticked for deletion: the plugin
// deletes them after the backup, the web leaves them out of the zip. keep, setKeep: idOf ids of copies the player
// unticked in the TRASH list (not junk): organizing keeps them in DUP, and cleaning waits until it has. Every piece of a
// saved loadout counts as kept too (read from the plugin; cleaning refuses while they can't be read).
export default function OrganizeView({ rawFiles, picker, onWritten, keep, setKeep, lang }) {
  const [roles] = useStoredState("roles", {});
  const [inboxes, setInboxes] = useStoredState("inbox", {}); // mode -> page numbers
  const [files, setFiles] = useState(null); // [{ name, bytes }]: saves, and on the web their other files
  const [folder, setFolder] = useState(null); // on the web: the folder organized, as picked
  const [wasm, setWasm] = useState(null);
  const [mode, setMode] = useState(null);
  // confirm: { name, action: "restore" | "delete", at } a backup button pressed once, or { action: "trash", at }
  const [state, setState] = useState({}); // { plan, remove, error, busy, backup, downloaded, readError, confirm, restored, restoreError, cleaned, cleanError }
  const [backups, setBackups] = useState([]); // the plugin's backups, on the Deck
  const [cutOff, setCutOff] = useState(null); // the interrupted backup's name, even one not among backups
  const [backupsOpen, setBackupsOpen] = useState(false); // the player opened the backup list
  const [reads, setReads] = useState(0); // bumped to read the files again
  const [tip, setTip] = useTip();
  const loadouts = useLoadoutIds(); // { ids, failed }
  // "How organizing works" is open on the first visit only
  const [introSeen, setIntroSeen] = useStoredState("organizeIntroSeen", false);
  const [introOpen] = useState(!introSeen);
  useEffect(() => setIntroSeen(true), [setIntroSeen]);

  const readBackups = () => {
    deckBackups().then(setBackups, () => {});
    deckInterrupted().then(setCutOff, () => {});
  };
  useEffect(() => {
    // Cleared, or files picked one by one: nothing to organize (the page says to pick the folder)
    const picked = !onDeck && rawFiles && saveFolder(rawFiles);
    setFolder(picked ? picked.dir : null);
    if (!onDeck && !picked) return setFiles(null);
    let current = true; // a quicker second pick must not be overwritten by this read
    const read = onDeck ? deckSaveFiles() : Promise.resolve(picked.files);
    Promise.all([read, loadParser()]).then(async ([list, parser]) => {
      const loaded = await Promise.all(list.map(async (f) => ({ name: f.name, bytes: new Uint8Array(await f.arrayBuffer()), time: f.lastModified })));
      if (!current) return;
      setFiles(loaded);
      setWasm(parser);
      // Read again after writing or because the saves changed: keep saying where the backup is, and why
      setState((s) => ({ backup: s.backup, restored: s.restored, cleaned: s.cleaned, error: s.changed ? s.error : undefined, cleanError: s.changed ? s.cleanError : undefined }));
    }, (e) => current && setState({ readError: e.message ?? String(e) }));
    if (onDeck) readBackups();
    return () => (current = false);
  }, [reads, rawFiles]);
  // The files on disk are still the ones organized: the game may have saved since (played in between), and
  // handing back the organized ones would undo that. A picked file changed on disk can't be read at all.
  const unchanged = async (now) => {
    try {
      const bytes = await Promise.all(now.map(async (f) => new Uint8Array(await f.arrayBuffer())));
      return now.length === files.length && now.every((f, i) => sameBytes(files.find((o) => o.name === f.name)?.bytes, bytes[i]));
    } catch {
      return false;
    }
  };

  // Characters (with their mode) and shared stash pages per mode, from the files as they are now;
  // a file that doesn't parse is listed with its error (organizing then refuses to run)
  const saves = useMemo(() => {
    if (!files || !wasm) return null;
    return files
      .filter((f) => isSave(f.name))
      .map(({ name, bytes }) => {
        try {
          if (/\.d2s$/i.test(name)) {
            const json = JSON.parse(wasm.parseD2s(bytes));
            return { name: name.slice(0, -4), ext: "d2s", json, mode: modeOfCharacter(json), level: json.character.level, damaged: !roundTrips({ ext: "d2s", json }, bytes, wasm) };
          }
          const pages = JSON.parse(wasm.parseD2i(bytes)).flatMap((tab, i) =>
            tab.tab_type === "Normal" ? [{ page: i + 1, items: tab.items.length }] : [],
          );
          return { name: name.slice(0, -4), mode: modeOfStash(name), pages };
        } catch (e) {
          return { name, error: e.message ?? String(e) };
        }
      });
  }, [files, wasm]);

  const about = (
    <details className="max-w-3xl mb-8" open={introOpen}>
      <summary className="cursor-pointer gothic-text-gold">{t("howOrganize", lang)}</summary>
      <div className="space-y-3 text-sm mt-3">
        <OrganizeDemo lang={lang} />
        <p>{t("organizeAbout", lang)}</p>
        <ul className="space-y-1 pl-4">
          <li>
            <span className="gothic-text-gold">UW UA UJ SET</span> {t("muleMuseum", lang)}
          </li>
          <li>
            <span className="gothic-text-gold">DUP RW CHARM LOWCHARM JEWEL LOWJEWEL RING MAG BASE MISC</span> {t("muleOther", lang)}
          </li>
          <li>
            <span className="gothic-text-gold">TRASH</span> {t("muleTrash", lang)}
          </li>
        </ul>
        <p>{t("organizeKit", lang)}</p>
        {!onDeck && <p>{t("organizeWeb", lang)}</p>}
        <p className="gothic-text-muted">
          {t("organizeOwn", lang)}{" "}
          <a href={SKILL} target="_blank" rel="noreferrer" className="gothic-text-gold">
            organize-stash
          </a>
        </p>
      </div>
    </details>
  );

  if (!saves)
    return (
      <>
        <PageTitle label={t("organize", lang)} />
        {about}
        {state.readError && <p className="text-red-400">{t("readFailed", lang, state.readError)}</p>}
        {!onDeck && !folder && (
          <>
            <p className="text-sm mb-4">{t(rawFiles ? "needWholeFolder" : "needFolder", lang)}</p>
            {picker}
          </>
        )}
      </>
    );

  const modes = [...new Set(saves.filter((s) => s.level != null).map((s) => s.mode))].sort();
  const current = modes.includes(mode) ? mode : modes.includes("SoftCore:Modern") ? "SoftCore:Modern" : modes[0];
  const pages = saves.find((s) => s.pages && s.mode === current)?.pages ?? [];
  const inbox = (inboxes[current] ?? []).filter((n) => pages.some((p) => p.page === n));
  const mules = saves.filter((s) => s.level != null && s.mode === current && roleOf(s, roles) === "mule").map((s) => s.name);
  const keepAll = [...keep, ...(loadouts.ids ?? [])];
  const options = { mode: current, mules, inbox, keep: keepAll };
  const setInbox = (list) => (setInboxes({ ...inboxes, [current]: list }), setState({}));

  const preview = () => {
    try {
      setState({ plan: organizeFiles(files, wasm, options) });
    } catch (e) {
      setState({ error: t("notWritten", lang, e.message ?? e) });
    }
  };
  // Organized again from the files as read, so what is handed back is exactly what was checked
  const download = async () => {
    try {
      if (!(await unchanged(saveFolder(rawFiles).files))) return setState({ error: t("savesChangedPick", lang) });
      const { files: out, report: done } = organizeFiles(files, wasm, options);
      const names = new Set(files.map((f) => f.name));
      const changed = new Map(out.map((f) => [f.name, f]));
      const companions = out.flatMap((f) =>
        f.template
          ? COMPANIONS.flatMap((ext) => {
              const from = files.find((o) => o.name === `${f.template}.${ext}`);
              const name = `${f.name.slice(0, -4)}.${ext}`;
              return from && !names.has(name) ? [{ name, bytes: from.bytes, time: from.time }] : [];
            })
          : [],
      );
      // The whole save folder as organized, not only what changed: a zip that looks like the organized saves
      // must be them, or putting it in place of the folder loses every character left as it was
      // Every file keeps its time but the mules, which go just before the oldest other character (D2R lists
      // characters by it, newest first): a rewritten save its own, a new mule its template's, then muleTimes
      const gone = new Set(removeFiles);
      const timeOf = (name) => files.find((o) => o.name === name)?.time;
      const order = muleTimes(
        Object.fromEntries(files.filter((f) => /\.d2s$/i.test(f.name) && !f.name.startsWith("._") && !gone.has(f.name)).map((f) => [f.name, f.time])),
        done.muleNames.filter((n) => !remove.includes(n)),
      );
      const folder = [
        ...files.map((f) => (changed.has(f.name) ? { ...changed.get(f.name), time: f.time } : f)),
        ...out.filter((f) => !names.has(f.name)).map((f) => ({ ...f, time: timeOf(`${f.template}.d2s`) })),
        ...companions,
      ].map((f) => (order[f.name] ? { ...f, time: order[f.name] } : f));
      const url = URL.createObjectURL(new Blob([zip(folder.filter((f) => !gone.has(f.name)))], { type: "application/zip" }));
      const a = document.createElement("a");
      a.href = url;
      a.download = `D2R-organized-${new Date().toLocaleDateString("sv")}.zip`; // the local date, YYYY-MM-DD
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 60_000);
      setState({ ...state, downloaded: true });
    } catch (e) {
      setState({ error: t("notWritten", lang, e.message ?? e) });
    }
  };
  // The plugin's answer to a write or restore: { running }, { interrupted }, { changed }, { error } or done
  const answer = async (response, { running, changed, failed, done }) => {
    const result = await response.json();
    if (result.running) setState(running);
    else if (result.interrupted) (setState({}), setCutOff(result.interrupted));
    else if (result.changed) changed();
    else if (!response.ok) setState(failed(result.error));
    else {
      setState(done(result));
      setReads(reads + 1);
      onWritten();
    }
  };
  const write = async () => {
    setState({ ...state, busy: true });
    const changed = () => (setReads(reads + 1), setState((s) => ({ backup: s.backup, error: t("savesChanged", lang), changed: true })));
    try {
      // The game may have saved since the page read the files (played in between): writing would undo that
      if (!(await unchanged(await deckSaveFiles()))) return changed();
      // Characters to delete are not written first; the plugin deletes them after the backup
      const done = organizeFiles(files, wasm, options);
      const out = done.files.filter((f) => !remove.some((name) => f.name === `${name}.d2s`));
      const response = await writeDeck({
        files: out.map((f) => ({ name: f.name, template: f.template, data: toBase64(f.bytes) })),
        delete: remove,
        mules: done.report.muleNames.filter((n) => !remove.includes(n)).sort(byMuleName), // put below the others in D2R's list
        expect: await hashes(files),
      });
      await answer(response, {
        running: { ...state, error: t("gameRunning", lang) },
        changed,
        failed: (error) => ({ error: t("writeFailed", lang, error) }),
        done: (result) => ({ backup: result.backup }),
      });
    } catch (e) {
      setState({ error: t("writeFailed", lang, e.message ?? e) });
    } finally {
      readBackups(); // a failed write can still have made the backup that leads back
    }
  };

  const restore = async (name) => {
    setState({ ...state, busy: true });
    try {
      await answer(await restoreDeck(name), {
        running: { restoreError: t("gameRunning", lang) },
        failed: (error) => ({ restoreError: t("restoreFailed", lang, error) }),
        done: (result) => ({ restored: { name, backup: result.backup } }), // backup null: the saves were that backup already
      });
    } catch (e) {
      setState({ restoreError: t("restoreFailed", lang, e.message ?? e) });
    } finally {
      readBackups();
    }
  };
  // Delete this mode's TRASH mules, items and all, through the organize write with nothing to write: the plugin
  // backs up the folder first (a restore brings them back), and writes only if the saves are still these
  const cleanTrash = async () => {
    setState({ ...state, busy: true });
    const again = () => (setReads(reads + 1), setState({ cleanError: t("trashChanged", lang), changed: true }));
    try {
      if (!(await unchanged(await deckSaveFiles()))) return again();
      const response = await writeDeck({ files: [], delete: trash.map((m) => m.name), expect: await hashes(files), reason: "clean" });
      await answer(response, {
        running: { cleanError: t("gameRunning", lang) },
        changed: again,
        failed: (error) => ({ cleanError: t("writeFailed", lang, error) }),
        done: (result) => ({ cleaned: { items: trashItems.length, backup: result.backup } }),
      });
    } catch (e) {
      setState({ cleanError: t("writeFailed", lang, e.message ?? e) });
    } finally {
      readBackups();
    }
  };
  const deleteBackup = async (name) => {
    setState({ ...state, busy: true });
    try {
      const response = await deleteDeckBackup(name);
      if (!response.ok) setState({ restoreError: t("deleteBackupFailed", lang, (await response.json()).error) });
      else setState({});
      setBackups(await deckBackups());
    } catch (e) {
      setState({ restoreError: t("deleteBackupFailed", lang, e.message ?? e) });
    }
  };
  // An earlier write or restore was cut off: the plugin writes nothing until its backup is restored or this is dismissed
  const interrupted = cutOff ?? backups.find((b) => b.interrupted)?.name;
  const dismiss = async () => {
    setState({ ...state, busy: true });
    try {
      const response = await dismissDeckInterrupted(interrupted);
      if (response.ok) setCutOff(null);
      setState(response.ok ? {} : { restoreError: t("dismissFailed", lang, (await response.json()).error) });
    } catch (e) {
      setState({ restoreError: t("dismissFailed", lang, e.message ?? e) });
    } finally {
      readBackups();
    }
  };
  // A backup's name is when it was made: in UTC with a Z (shown in local time), or local time (older plugins)
  const when = (name) => {
    const [, y, mo, d, h, mi, s, utc] = name.match(/(\d{4})(\d\d)(\d\d)-(\d\d)(\d\d)(\d\d)(Z?)/) ?? [];
    if (!y) return name;
    const date = utc ? new Date(Date.UTC(y, mo - 1, d, h, mi, s)) : new Date(y, mo - 1, d, h, mi, s);
    return date.toLocaleString(LOCALES[lang]);
  };

  const report = state.plan?.report;
  const remove = state.remove ?? []; // characters ticked for deletion
  const removeFiles = remove.flatMap((name) => filesOfCharacter(name, files.map((f) => f.name)));
  const names = (keys) => keys.map((k) => labelOf(k, lang)).join(t("listSeparator", lang));
  const tipOf = (item, owner) => tipHandlers((e) => setTip({ item: recordOf(item, owner, "stash"), rect: e.currentTarget.getBoundingClientRect() }), setTip);
  const toTrash = report?.moves.filter((m) => m.group === "TRASH" && m.stash) ?? [];
  // On the Deck only: the web hands back a zip and can't delete files
  const trash = onDeck ? trashMules(saves.filter((s) => s.json), current, keepAll, mules) : [];
  const trashItems = trash.flatMap((m) =>
    m.items.map((item) => {
      const code = codeOfNumber(item.code);
      return { item, mule: m.name, code, id: idOf(item, code) };
    }),
  );
  const kept = trashItems.filter((i) => keepAll.includes(i.id)).length;
  const stats = (item, code) => describeStats(statsOf(item, code), lang).join(t("listSeparator", lang));
  return (
    <>
      <PageTitle label={t("organize", lang)} />
      {about}
      <div className="max-w-3xl space-y-8">
        {state.readError && <p className="text-red-400">{t("readFailed", lang, state.readError)}</p>}
        {onDeck && interrupted && (
          <div className="space-y-2">
            <p className="text-red-400">{backups.some((b) => b.name === interrupted) ? t("writeInterrupted", lang, when(interrupted)) : t("interruptedUnlisted", lang)}</p>
            <button className="gothic-btn gothic-btn-secondary gothic-btn-small" disabled={state.busy} onClick={dismiss}>
              {t("dismissInterrupted", lang)}
            </button>
            {!backups.length && state.restoreError && <p className="text-red-400">{state.restoreError}</p>}
          </div>
        )}
        {folder && <p className="text-sm gothic-text-muted">{t("organizingFolder", lang, folder)}</p>}
        {saves
          .filter((s) => s.error)
          .map((s) => (
            <p key={s.name} className="text-sm text-red-400">
              {s.name}: {s.error}
            </p>
          ))}
        {modes.length > 1 && (
          <Segmented
            label={t("gameMode", lang)}
            options={modes.map((m) => [m, modeLabel(m, lang)])}
            value={current}
            onChange={(m) => (setMode(m), setState({}))}
          />
        )}
        <section>
          <div className="section-head">
            <h2>{t("inboxPagesShort", lang)}</h2>
            <button className="text-sm gothic-text-muted" onClick={() => setInbox(pages.map((p) => p.page))}>
              {t("selectAll", lang)}
            </button>
          </div>
          <p className="text-sm gothic-text-muted mb-3">{t("inboxPagesAbout", lang)}</p>
          <div className="flex flex-wrap gap-x-6 gap-y-2">
            {pages.map(({ page, items }) => (
              <label key={page} className="gothic-checkbox">
                <input
                  type="checkbox"
                  checked={inbox.includes(page)}
                  onChange={(e) => setInbox(e.target.checked ? [...inbox, page].sort((a, b) => a - b) : inbox.filter((n) => n !== page))}
                />
                <span>
                  {t("sharedPage", lang, page)} <span className="gothic-text-muted">{t("itemCount", lang, items)}</span>
                </span>
              </label>
            ))}
          </div>
        </section>
        <section>
          <div className="section-head">
            <h2>{t("mules", lang)}</h2>
            <Link to="/characters" className="text-sm gothic-text-muted">
              {t("changeMules", lang)}
            </Link>
          </div>
          <details className="text-sm">
            <summary className="cursor-pointer">{t("mulesToSort", lang, mules.length)}</summary>
            <p className="mt-1 break-words gothic-text-muted">{mules.toSorted((a, b) => a.localeCompare(b)).join(t("listSeparator", lang))}</p>
          </details>
        </section>
        {/* Without the loadouts their pieces could go to TRASH as if none were kept: as cleaning, it waits */}
        <button className="gothic-btn" disabled={!inbox.length || !mules.length || !loadoutsKnown(loadouts)} onClick={preview}>
          {t("preview", lang)}
        </button>
        {loadouts.failed && <p className="text-sm text-red-400">{t("organizeLoadoutsUnknown", lang, loadouts.failed)}</p>}
        {!inbox.length && <p className="text-sm gothic-text-muted">{t("pickInbox", lang)}</p>}
        {state.error && <p className="text-red-400">{state.error}</p>}
        {state.backup && <p className="gothic-text-gold break-all">{t("written", lang, state.backup)}</p>}
        {report && (
          <section className="space-y-3">
            <div className="section-head">
              <h2>{t("preview", lang)}</h2>
            </div>
            <p>{t("reportMules", lang, report.newMules.length)}</p>
            <p>
              {t("reportMuseum", lang, report.inbox.museum.length)}
              {report.inbox.museum.length > 0 && <span className="gothic-text-gold">{t("colon", lang) + names(report.inbox.museum)}</span>}
            </p>
            <p>
              {t("reportDup", lang, report.inbox.dup.length)}
              {report.inbox.dup.length > 0 && <span className="gothic-text-muted">{t("colon", lang) + names(report.inbox.dup)}</span>}
            </p>
            <p>{t("reportTrash", lang, report.inbox.trash.length)}</p>
            {toTrash.length > 0 && (
              <ul className="text-sm pl-4 space-y-1">
                {toTrash.map((m, i) => (
                  <li key={i} tabIndex={0} {...tipOf(m.item, m.from)}>
                    {labelOf(m.key, lang)}
                    <span style={{ color: "var(--color-accent-blue)" }}>
                      {t("colon", lang)}
                      {stats(m.item, codeOfNumber(m.item.code))}
                    </span>
                  </li>
                ))}
              </ul>
            )}
            <p>{t("reportOther", lang, report.inbox.other)}</p>
            {report.dropped.length > 0 && <p className="gothic-text-muted">{t("reportDropped", lang, report.dropped.length)}</p>}
            {report.leftEmpty.length > 0 && (
              <div className="py-2 space-y-2">
                <div className="flex items-baseline gap-4">
                  <h3 className="gothic-text-gold">{t("leftEmpty", lang)}</h3>
                  <button className="text-sm gothic-text-muted" onClick={() => setState({ ...state, remove: report.leftEmpty })}>
                    {t("selectAll", lang)}
                  </button>
                </div>
                <p className="text-sm">{t("leftEmptyAsk", lang)}</p>
                <div className="flex flex-wrap gap-x-6 gap-y-2">
                  {report.leftEmpty.map((name) => (
                    <label key={name} className="gothic-checkbox">
                      <input
                        type="checkbox"
                        checked={remove.includes(name)}
                        onChange={(e) => setState({ ...state, remove: e.target.checked ? [...remove, name] : remove.filter((n) => n !== name) })}
                      />
                      <span>{name}</span>
                    </label>
                  ))}
                </div>
                {remove.length > 0 && (
                  <p className="text-sm text-red-400">
                    {t(onDeck ? "deleteOnWrite" : "deleteFromZip", lang, remove.length, remove.join(t("listSeparator", lang)))}
                  </p>
                )}
              </div>
            )}
            {onDeck ? (
              <>
                <p className="text-sm gothic-text-muted pt-2">{t("writeWarning", lang)}</p>
                <button className="gothic-btn" disabled={state.busy || !loadoutsKnown(loadouts)} onClick={write}>
                  {t(state.busy ? "writing" : "confirmWrite", lang)}
                </button>
              </>
            ) : (
              <>
                <button className="gothic-btn" onClick={download}>
                  {t("download", lang)}
                </button>
                {state.downloaded && (
                  <div className="panel text-sm">
                    <h3 className="gothic-text-gold mb-2">{t("putBack", lang)}</h3>
                    <ol className="list-decimal pl-5 space-y-1">
                      {t("putBackSteps", lang).map((step, i) => (
                        <li key={i}>{step}</li>
                      ))}
                    </ol>
                  </div>
                )}
              </>
            )}
          </section>
        )}
        {state.cleaned && <p className="gothic-text-gold break-all">{t("trashCleaned", lang, state.cleaned.items, state.cleaned.backup)}</p>}
        {trash.length > 0 && (
          <section className="space-y-3">
            <div className="section-head">
              <h2>{t("trashClean", lang)}</h2>
              <span className="gothic-text-muted">{t("trashCount", lang, trashItems.length, trash.length)}</span>
            </div>
            <p className="text-sm">{t("trashCleanAbout", lang)}</p>
            <details className="text-sm gothic-text-muted">
              <summary className="cursor-pointer">{t("trashCleanHow", lang)}</summary>
              <p className="mt-1 max-w-prose">{t("trashCleanSteps", lang)}</p>
            </details>
            {trash.map((m) => (
              <div key={m.name}>
                <h3 className="text-sm gothic-text-muted">{m.name}</h3>
                <ul className="text-sm pl-4 space-y-1">
                  {trashItems
                    .filter((i) => i.mule === m.name)
                    .map(({ item, mule, code, id }, i) => {
                      const why = isJunk(item, code) && stats(item, code);
                      const inLoadout = loadouts.ids?.includes(id); // kept while a loadout holds it, not the player's tick
                      return (
                        <li key={i}>
                          {/* Ticked: junk. Unticked: this copy is not junk, kept by its id */}
                          <label className="gothic-checkbox" {...tipOf(item, mule)}>
                            <input
                              type="checkbox"
                              checked={!keepAll.includes(id)}
                              disabled={inLoadout}
                              // The preview was organized with the old keep list: shown again only once previewed again
                              onChange={(e) => (setKeep(e.target.checked ? keep.filter((k) => k !== id) : [...keep, id]), setState({ ...state, confirm: null, plan: undefined, remove: undefined }))}
                            />
                            <span>
                              {labelOf(keyOf(item, code), lang)}
                              {why && <span style={{ color: "var(--color-accent-blue)" }}>{t("colon", lang) + why}</span>}
                              {inLoadout && <span className="gothic-text-gold">{t("colon", lang) + t("inLoadout", lang)}</span>}
                            </span>
                          </label>
                        </li>
                      );
                    })}
                </ul>
              </div>
            ))}
            {kept > 0 && <p className="text-sm text-red-400">{t("trashKept", lang, kept)}</p>}
            {trash
              .filter((m) => m.refused && m.refused !== "kept")
              .map((m) => (
                <p key={m.name} className="text-sm text-red-400">
                  {t(`trashRefused_${m.refused}`, lang, m.name)}
                </p>
              ))}
            {state.cleanError && <p className="text-red-400">{state.cleanError}</p>}
            {loadouts.failed && <p className="text-sm text-red-400">{t("trashLoadoutsUnknown", lang, loadouts.failed)}</p>}
            {trash.some((m) => m.refused) || !loadouts.ids ? null : state.confirm?.action === "trash" ? (
              <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
                <ConfirmButton
                  warn={t("trashWarn", lang, trash.length)}
                  at={state.confirm.at}
                  busy={state.busy}
                  onConfirm={cleanTrash}
                  onCancel={() => setState({ ...state, confirm: null })}
                  lang={lang}
                >
                  {t(state.busy ? "deletingBackup" : "confirmDeleteBackup", lang)}
                </ConfirmButton>
              </div>
            ) : (
              <button className="gothic-btn gothic-btn-secondary" onClick={() => setState({ ...state, confirm: { action: "trash", at: Date.now() } })}>
                {t("trashCleanButton", lang, trashItems.length)}
              </button>
            )}
          </section>
        )}
        {onDeck && backups.length > 0 && (
          // Folded unless something about a backup needs attention, or there are no saves (restoring one is all there is to do)
          <details
            className="space-y-3"
            open={backupsOpen || Boolean(state.restoreError || state.restored || state.confirm?.name || interrupted || !saves.length)}
            onToggle={(e) => setBackupsOpen(e.currentTarget.open)}
          >
            <summary className="section-head cursor-pointer">
              <h2>{t("backups", lang)}</h2>
              <span className="gothic-text-muted">{backups.length}</span>
            </summary>
            <p className="text-sm">{t("backupsAbout", lang)}</p>
            {state.restoreError && <p className="text-red-400">{state.restoreError}</p>}
            {state.restored && (
              <p className="gothic-text-gold break-all">
                {state.restored.backup ? t("restored", lang, when(state.restored.name), state.restored.backup) : t("restoredSame", lang, when(state.restored.name))}
              </p>
            )}
            <ul className="space-y-2">
              {backups.map((b) => (
                <li key={b.name} className="flex flex-wrap items-center gap-x-4 gap-y-2">
                  <span>{when(b.name)}</span>
                  {b.reason && <span className="text-sm">{t({ restore: "backupBeforeRestore", clean: "backupBeforeClean", loadout: "backupBeforeLoadout" }[b.reason] ?? "backupBeforeOrganize", lang)}</span>}
                  {b.interrupted && <span className="text-sm text-red-400">{t("backupInterrupted", lang)}</span>}
                  <span className="text-sm gothic-text-muted">{t("backupCharacters", lang, b.characters)}</span>
                  {state.confirm?.name === b.name ? (
                    <ConfirmButton
                      warn={state.confirm.action === "delete" && t("deleteBackupWarn", lang)}
                      at={state.confirm.at}
                      busy={state.busy}
                      onConfirm={() => (state.confirm.action === "delete" ? deleteBackup(b.name) : restore(b.name))}
                      onCancel={() => setState({ ...state, confirm: null })}
                      lang={lang}
                    >
                      {state.confirm.action === "delete"
                        ? t(state.busy ? "deletingBackup" : "confirmDeleteBackup", lang)
                        : t(state.busy ? "restoring" : "confirmRestore", lang)}
                    </ConfirmButton>
                  ) : (
                    <>
                      <button
                        className="gothic-btn gothic-btn-secondary gothic-btn-small"
                        onClick={() => setState({ ...state, confirm: { name: b.name, action: "restore", at: Date.now() } })}
                      >
                        {t("restore", lang)}
                      </button>
                      {!b.interrupted && (
                        <button className="text-sm gothic-text-muted" onClick={() => setState({ ...state, confirm: { name: b.name, action: "delete", at: Date.now() } })}>
                          {t("deleteBackup", lang)}
                        </button>
                      )}
                    </>
                  )}
                </li>
              ))}
            </ul>
          </details>
        )}
      </div>
      {tip && <Tooltip tip={tip} lang={lang} />}
    </>
  );
}

// In the Steam Deck plugin (decky/, built with VITE_DECK=1) the saves come from the plugin's server
// on the Deck instead of a file picker.
export const onDeck = import.meta.env.VITE_DECK === "1";

const get = async (url) => {
  const response = await fetch(url);
  if (!response.ok) throw new Error(`${url}: ${response.status}`);
  return response;
};

const post = (url, body) => fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

// The close button: the plugin leaves Steam's browser and stops its server
export const closeDeck = () => post("/api/close", {});

// The plugin's backups of the save folder, newest first: [{ name: "YYYYMMDD-HHMMSS", characters }]; restoring one
// backs up the folder as it is first
export const deckBackups = async () => (await get("/api/backups")).json();
// The backup of an operation that was cut off, to restore or dismiss before anything is written, or null; it may not be
// among deckBackups (deleted by hand, another save folder's, "unreadable")
export const deckInterrupted = async () => (await (await get("/api/interrupted")).json()).backup;
export const restoreDeck = (name) => post("/api/restore", { name });
// Organized saves to write, characters to delete (write_saves in decky/py_modules/tracker.py)
export const writeDeck = (body) => post("/api/write", body);
export const deleteDeckBackup = (name) => post("/api/delete-backup", { name });
// Go on without restoring the interrupted backup: writing is allowed again and that backup is kept for good
export const dismissDeckInterrupted = (name) => post("/api/dismiss", { name });

export async function deckSaveFiles() {
  const names = await (await get("/api/saves")).json();
  return Promise.all(names.map(async (name) => new File([await (await get(`/api/saves/${encodeURIComponent(name)}`)).blob()], name)));
}

// Saved loadouts, kept by the plugin (read_loadouts / write_loadouts in decky/py_modules/tracker.py): { loadouts: [...] },
// stored whole (src/lib/loadouts.js)
export const deckLoadouts = async () => (await get("/api/loadouts")).json();
export const saveDeckLoadouts = (doc) => post("/api/loadouts", doc);

// For writeDeck: a file's bytes as base64, and { name: sha256 hex } of the saves read (the plugin writes only if the
// folder still holds exactly these)
export const toBase64 = (bytes) => {
  let s = "";
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(s);
};
export const hashes = async (files) =>
  Object.fromEntries(
    await Promise.all(
      files.map(async (f) => [f.name, [...new Uint8Array(await crypto.subtle.digest("SHA-256", f.bytes))].map((b) => b.toString(16).padStart(2, "0")).join("")]),
    ),
  );

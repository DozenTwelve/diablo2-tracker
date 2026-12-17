// Regression checks for organizing, cleaning TRASH, loadouts and reading on made-up saves, written by the parser itself:
// no save folder needed.
// Usage: node scripts/check-synthetic.mjs
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { assertNoPrefixLoses, withApp } from "./load.mjs";

// A save's JSON as the parser gives it, with nothing in it
const zeros = (n) => Array(n).fill(0);
const flagsOf = (names) => Object.fromEntries(names.split(" ").map((n) => [n, ""]));
const quests = () => ({
  act1: flagsOf("introduction den_of_evil sisters_burial_grounds tools_of_the_trade the_search_for_cain the_forgotten_tower sisters_to_the_slaughter completion"),
  act2: flagsOf("introduction radaments_lair the_horadric_staff tainted_sun arcane_sanctuary the_summoner the_seven_tombs completion"),
  act3: flagsOf("introduction lam_esens_tome khalims_will blade_of_the_old_religion the_golden_bird the_blackened_temple the_guardian completion"),
  act4: flagsOf("introduction the_fallen_angel terrors_end hellforge completion flavie_gossip guard_gossip1 guard_gossip2"),
  act5: flagsOf("dark_wanderer hadriel_gossip unused34 siege_on_harrogath rescue_on_mount_arreat prison_of_ice betrayal_of_harrogath rite_of_passage eve_of_destruction akara_respec unused42 unused43 unused44 unused45 unused46 unused47"),
});
const waypoints = () => ({ version: 258, act1: "", act2: "", act3: "", act4: "", act5: "", extra_waypoint_bits: 0, extra_waypoint_bytes: zeros(8), reserved: zeros(8) });
const intro = () => ({ quest_intro_flags: zeros(8), npc_intro_flags: zeros(8) });
const perDifficulty = (f) => ({ normal: f(), nightmare: f(), hell: f() });
const skill = { skill_id: 0, side: "Right", item_index: 0 };
const look = { code: 0, transform: 0, quality: { Unknown: 0 }, file_index: 0, flags: "" };
const character = (name, items, { level = 1, flags = "" } = {}) => ({
  version: 105, file_size: 0, checksum: 0,
  character: {
    weapon_switch: 0, name: "", flags, class: "Barbarian", num_stats: 16, num_skills: 30, level, create_time: 0, last_save_time: 1, play_time: 0,
    skill_hotkeys: Array(16).fill({ skill_id: 32767, side: "Left", item_index: 0 }), left_skill: skill, right_skill: skill, switch_left_skill: skill, switch_right_skill: skill,
    appearance_graphics: zeros(16), appearance_tints: zeros(16), town_difficulty: zeros(3), map_seed: 1,
    merc: { flags: 0, seed: 0, name_index: 0, hireling_id: 0, experience: 0 },
    preview: {
      save_times: zeros(6), experiences: zeros(6), guild_emblem_color: 0, game_version: "ReignOfTheWarlock", preview_padding: 0,
      left_hand: look, right_hand: look, torso: look, head: look, name, reserved: 0,
    },
  },
  quests: { version: 6, section_size: 298, ...perDifficulty(quests) },
  waypoints: { version: 1, section_size: 80, ...perDifficulty(waypoints) },
  player_intro: { header: 30465, section_size: 52, ...perDifficulty(intro) },
  stats: [{ id: 0, layer: 0, value: 30 }, { id: 12, layer: 0, value: level }],
  skills: { class: "Barbarian", levels: zeros(30) },
  items, corpses: [], merc_items: { items: [] }, iron_golem: { golem_item: null },
  demon: { section_version: 1, has_demon: false, padding: 0, demon: null }, trailing_data: [],
});
const page = (items) => ({
  stash_format: 2, save_version: 105, gold: 0, season: 0, tab_type: "Normal", padding_21: zeros(3), withdraw_only_data: zeros(20), padding_44: zeros(20), items, chronicle: null,
});

const EQUIPPED = { Head: 1, Neck: 2, RightRing: 6, LeftRing: 7 };
let seed = 1000;
const numberOf = (code) => [...code.padEnd(4)].reduce((n, c, i) => n + c.charCodeAt(0) * 256 ** i, 0);
// at: ["Stash" | "Inventory", x, y] or an equipment slot
const item = (code, quality, at, more) => ({
  flags: "IDENTIFIED", version: 101,
  position: {
    mode: "Stored", ground_x: 0, ground_y: 0, body_location: "None",
    ...(typeof at === "string" ? { mode: "Equipped", body_location: at, inv_x: EQUIPPED[at], inv_y: 0, store_page: "Null" } : { inv_x: at[1], inv_y: at[2], store_page: at[0] }),
  },
  code: numberOf(code), ear_file_index: 0, ear_level: 0, ear_name: "", gold_amount: 0, player_gold: false, quest_difficulty: null,
  seed: seed++, level: 50, quality, variable_gfx_id: null, auto_affix_id: null, quality_data: null, runeword_id: null, personalized_name: "", realm_data: null,
  defense: null, max_durability: null, durability: null, quantity: null, set_item_mask: null, stats: [], set_bonus_stats: [], runeword_stats: null, sockets: [],
  chronicle_id: null, chronicle_timestamp: null, chronicle_recipients: null, advanced_stash_stack_size: null, ...more,
});

await withApp(async ({ load, parser }) => {
  const wasm = await parser();
  const { organizeFiles, readSaves, roundTrips, trashMules } = await load("/src/lib/organize.js");
  const { applyLoadoutFiles, loadoutOf } = await load("/src/lib/loadouts.js");
  const { parseSaveFiles } = await load("/src/lib/parseSaves.js");
  const { codeOfNumber, idOf } = await load("/src/lib/gameData.js");

  const parse = (name, bytes) => JSON.parse(name.endsWith(".d2s") ? wasm.parseD2s(bytes) : wasm.parseD2i(bytes));
  // Written, read and written again: the bytes a save has once its size and checksum are its own
  const file = (name, json) => {
    const write = name.endsWith(".d2s") ? wasm.writeD2s : wasm.writeD2i;
    return { name, bytes: write(JSON.stringify(parse(name, write(JSON.stringify(json))))) };
  };
  const d2s = (name, items = [], more) => file(`${name}.d2s`, character(name, items, more));
  const d2i = (name, ...pages) => file(`${name}.d2i`, pages.map(page));
  const after = (files, out) => [...new Map([...files, ...out].map((f) => [f.name, f])).values()];
  const itemsOf = (files, name) => parse(name, files.find((f) => f.name === name).bytes).items;
  const id = (i) => idOf(i, codeOfNumber(i.code));
  const STASH = "ModernSharedStashSoftCoreV2";
  const tests = [];
  const check = (what, fn) => tests.push([what, fn]);

  const magic = (code, at, value = 1) => item(code, "Magic", at, { quality_data: { Magic: { prefix: 0, suffix: 0 } }, stats: [{ id: 7, layer: 0, value: value * 256 }] });
  const ring = (at) => magic("rin", at);
  const charm = (at, code = "cm1") => magic(code, at, 60);
  const axe = (at) => item("hax", "Normal", at, { max_durability: 28, durability: 28 });

  // Every cut of the writes keeps every item; organized again, nothing changes
  const organized = (files, options) => {
    const { files: out, report } = organizeFiles(files, wasm, options);
    assertNoPrefixLoses(files, out, { parse, dropped: report.dropped });
    assert.deepEqual(organizeFiles(after(files, out), wasm, options).files.map((f) => f.name), []);
    return { out, report };
  };

  // The files written, but for the museum's new mules: every run makes those that aren't there
  const written = (out) => out.map((f) => f.name).filter((n) => !/^(UW|UA|UJ|SET)-/.test(n));

  check("made-up saves read and write back the same", async () => {
    const files = [d2s("BASE-A", [axe(["Stash", 0, 0]), ring(["Stash", 4, 0]), charm(["Inventory", 0, 0])]), d2i(STASH, [ring(["Stash", 0, 0])])];
    assert.equal(readSaves(files, wasm).saves.length, 2);
    const data = await parseSaveFiles(files.map((f) => new File([f.bytes], f.name)));
    assert.deepEqual([data.errors, data.damaged, data.items.length], [[], [], 4]);
  });

  check("organizing, a mule giving to another already there: the receiver is written first", () => {
    const { out } = organized([d2s("BASE-A", [axe(["Stash", 0, 0]), ring(["Stash", 4, 0])]), d2s("RING-A")]);
    assert.deepEqual(written(out), ["RING-A.d2s", "BASE-A.d2s"]);
  });
  check("organizing, two mules trading items: one is written twice, holding both in between", () => {
    const { out } = organized([d2s("BASE-A", [ring(["Stash", 0, 0])]), d2s("RING-A", [axe(["Stash", 0, 0])]), d2i(STASH, [ring(["Stash", 0, 0])])]);
    assert.deepEqual(written(out), ["BASE-A.d2s", "RING-A.d2s", "BASE-A.d2s", `${STASH}.d2i`]);
  });
  check("organizing, three mules passing items around, with new mules: no cut loses one", () => {
    const { out } = organized([
      d2s("BASE-A", [ring(["Stash", 0, 0]), ring(["Inventory", 3, 2])]), d2s("RING-A", [charm(["Stash", 0, 0])]), d2s("CHARM-A", [axe(["Stash", 0, 0]), magic("jew", ["Stash", 3, 0], 60)]),
    ]);
    assert.equal(written(out)[0], "JEWEL-A.d2s"); // the new mule first
  });
  // Items of this size filling a mule: stash, then inventory
  const full = (make, w = 1, h = 1) =>
    [["Stash", 10, 10], ["Inventory", 10, 4]].flatMap(([p, W, H]) => {
      const [cols, rows] = [Math.floor(W / w), Math.floor(H / h)];
      return Array.from({ length: cols * rows }, (_, i) => make([p, (i % cols) * w, Math.floor(i / cols) * h]));
    });
  check("organizing, one of two trading mules full: the one with room holds both", () => {
    const [, ...charms] = full(charm);
    const { out } = organized([d2s("CHARM-A", [ring(["Stash", 0, 0]), ...charms]), d2s("RING-A", [charm(["Stash", 0, 0])])]);
    assert.deepEqual(written(out), ["RING-A.d2s", "CHARM-A.d2s", "RING-A.d2s"]);
  });
  check("organizing, two trading mules with room only for what is on no other save yet: no cut loses one", () => {
    const charms = full(charm);
    const [one, two] = charms.splice(0, 2);
    const [first, ...rings] = full(ring);
    const files = [d2s("CHARM-A", [{ ...ring(["Stash", 0, 0]), position: one.position }, magic("jew", ["Stash", two.position.inv_x, two.position.inv_y], 60), ...charms]), d2s("RING-A", [charm(["Stash", first.position.inv_x, first.position.inv_y]), ...rings])];
    organized(files);
  });
  check("organizing, the same with identical twins, one of them on another save already", () => {
    const charms = full(charm);
    const [one, two] = charms.splice(0, 2);
    // Ethereal sorts last: one twin goes to RING-A's one free cell, the other to the new RING-B
    const twin = { ...ring(["Stash", 0, 0]), flags: "IDENTIFIED | ETHEREAL" };
    const [first, ...rings] = full(ring);
    const files = [d2s("CHARM-A", [{ ...twin, position: one.position }, { ...twin, position: two.position }, ...charms]), d2s("RING-A", [charm(["Stash", first.position.inv_x, first.position.inv_y]), ...rings])];
    const { out } = organized(files);
    assert(written(out).includes("RING-B.d2s"), written(out).join(" "));
  });
  check("organizing, two full trading mules and one that only gives: that one is written after its receiver", () => {
    const [first, , ...charms] = full(charm);
    const [other, ...rings] = full(ring);
    const files = [d2s("AAA", [charm(["Stash", 0, 0])]), d2s("CHARM-A", [{ ...ring(["Stash", 0, 0]), position: first.position }, ...charms]), d2s("RING-A", [{ ...charm(["Stash", 0, 0]), position: other.position }, ...rings])];
    const names = written(organizeFiles(files, wasm).files);
    assert.equal(names.length, 3, names.join(" ")); // none with room to hold both
    assert(names.indexOf("AAA.d2s") > names.indexOf("CHARM-A.d2s"), names.join(" "));
  });
  check("organizing, every trading save full: still organized, each written once as it ends up", () => {
    const [first, ...charms] = full(charm);
    const [other, ...rings] = full(ring);
    const files = [d2s("CHARM-A", [{ ...other, position: first.position }, ...charms]), d2s("RING-A", [{ ...first, position: other.position }, ...rings])];
    assert.deepEqual(written(organizeFiles(files, wasm).files), ["CHARM-A.d2s", "RING-A.d2s"]);
  });

  check("the command line counts a save written twice once, and writes it as it ends up", () => {
    const dir = mkdtempSync(join(tmpdir(), "d2r-check-"));
    try {
      const files = [d2s("BASE-A", [ring(["Stash", 0, 0])]), d2s("RING-A", [axe(["Stash", 0, 0])]), d2s("Old 'n Bob", []), d2s("Main", [], { level: 40 })];
      const saves = join(dir, "saves");
      const out = join(dir, "out");
      mkdirSync(saves);
      files.forEach((f) => writeFileSync(join(saves, f.name), f.bytes));
      const said = execFileSync(process.execPath, [new URL("organize.mjs", import.meta.url).pathname, saves, out, "--delete", "Old 'n Bob", "--yes"], { encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] });
      const { files: want } = organizeFiles(files, wasm);
      assert.match(said, new RegExp(`check passed, ${new Set(want.map((f) => f.name)).size} saves changed`));
      assert(want.length > new Set(want.map((f) => f.name)).size);
      for (const f of after([], want)) assert(Buffer.from(f.bytes).equals(readFileSync(join(out, f.name))), f.name);
      // docs/saves.md's delete command, run here instead of over ssh: only the file listed goes, whatever its name
      const doc = readFileSync(new URL("../docs/saves.md", import.meta.url), "utf8");
      const command = doc.match(/^test -f delete\.txt && ssh [^"]*"(.*)" < delete\.txt$/m)?.[1];
      assert(command, "the delete command in docs/saves.md");
      writeFileSync(join(saves, "n"), "another file");
      execFileSync("sh", ["-c", command.replace("<save folder>", saves)], { input: readFileSync(join(out, "delete.txt")) });
      assert.deepEqual(readdirSync(saves).sort(), ["BASE-A.d2s", "Main.d2s", "RING-A.d2s", "n"]);
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });

  check("cleaning TRASH refuses a main by the player's choice and a damaged save", () => {
    const trash = d2s("TRASH-A", [ring(["Stash", 0, 0])]);
    const broken = { name: "TRASH-B.d2s", bytes: trash.bytes.slice() };
    broken.bytes[12] ^= 1; // the checksum
    const saves = [trash, broken].map((f) => {
      const json = parse(f.name, f.bytes);
      return { name: f.name.slice(0, -4), ext: "d2s", json, damaged: !roundTrips({ ext: "d2s", json }, f.bytes, wasm) };
    });
    const refused = (mules) => trashMules(saves, "SoftCore:Modern", [], mules).map((m) => m.refused);
    assert.deepEqual(refused(["TRASH-A", "TRASH-B"]), [undefined, "damaged"]);
    assert.deepEqual(refused(["TRASH-B", "trash-a"]), ["main", "damaged"]); // by its exact name: the Deck's disk tells case apart
  });

  check("two shared stashes of one mode stop organizing and loadouts, naming both; another mode's doesn't", () => {
    const old = "ModernSharedStashSoftCore";
    const files = [d2s("BASE-A", [ring(["Stash", 0, 0])]), d2s("Main", [ring("LeftRing")], { level: 40 }), d2i(STASH, [ring(["Stash", 0, 0])]), d2i(old, [ring(["Stash", 0, 0])])];
    const both = (e) => e.message.includes(`${STASH}.d2i`) && e.message.includes(`${old}.d2i`);
    assert.throws(() => organizeFiles(files, wasm, { inbox: [1] }), both);
    const loadout = { character: "Main", pieces: [] };
    assert.throws(() => applyLoadoutFiles(files, wasm, loadout, { mules: ["BASE-A"] }), both);
    // Also when nothing comes off, so nothing is organized
    assert.throws(() => applyLoadoutFiles(files.with(1, d2s("Main", [], { level: 40 })), wasm, loadout, { mules: ["BASE-A"] }), both);
    const others = [...files.slice(0, 3), d2i("ModernSharedStashHardCoreV2", []), d2i("SharedStashSoftCoreV2", []), d2i(`${STASH} - Copy`, [])];
    organizeFiles(others, wasm, { inbox: [1] });
    applyLoadoutFiles(others, wasm, loadout, { mules: ["BASE-A"] });
  });

  check("a level 1 character that levelled since is no mule, unless the player said so", () => {
    const mine = ring(["Stash", 0, 0]);
    const files = [d2s("Main", [ring("LeftRing")], { level: 40 }), d2s("Bob", [mine], { level: 42 }), d2s("MAG-A")];
    const loadout = { character: "Main", pieces: [] };
    const run = (roles) => applyLoadoutFiles(files, wasm, loadout, { roles });
    const { files: out, report, mules } = run({});
    assert.equal(report.off.length, 1);
    assert.deepEqual(mules, ["MAG-A"]);
    assert(!out.some((f) => f.name === "Bob.d2s"));
    assertNoPrefixLoses(files, out, { parse });
    assert.deepEqual(run({ Bob: "mule" }).mules, ["Bob", "MAG-A"]);
  });

  // A loadout's charm piece for the item, at x, y
  const piece = (i, x, y) => ({ id: id(i), key: `b:${codeOfNumber(i.code)}:Magic`, code: codeOfNumber(i.code), place: "inventory", x, y });
  check("a charm piece not put on leaves the charms in its cells; one a piece put on needs still comes off", () => {
    const [small, low, wanted] = [charm(["Inventory", 0, 0]), charm(["Inventory", 0, 2]), charm(["Stash", 0, 0], "cm3")];
    const other = charm(["Inventory", 5, 0]);
    const files = [d2s("Main", [small, low, other], { level: 40 }), d2s("CHARM-A", [wanted])];
    const loadout = (...pieces) => ({ character: "Main", pieces });
    const grand = piece(wanted, 0, 0); // 1x3: over both charms on the left
    const run = (lo, leave = [], on = files) => {
      const result = applyLoadoutFiles(on, wasm, lo, { mules: ["CHARM-A"], leave });
      assertNoPrefixLoses(on, result.files, { parse });
      return { ...result, off: result.report.off.map((o) => id(o.item)).sort() };
    };
    const ids = (...list) => list.map(id).sort();
    assert.deepEqual(run(loadout(grand)).off, ids(small, low, other));
    // Unticked: both stay where they are, the charm nothing speaks for comes off
    const left = run(loadout(grand), [grand.id]);
    assert.deepEqual(left.off, ids(other));
    const now = itemsOf(after(files, left.files), "Main.d2s");
    assert.deepEqual(now.map((i) => [id(i), i.position.inv_x, i.position.inv_y]), [[id(small), 0, 0], [id(low), 0, 2]]);
    // Missing: the same
    assert.deepEqual(run(loadout({ ...grand, id: "cm3:1:Magic" })).off, ids(other));
    // Another piece goes on the lower one's cell: that one comes off, the upper one stays
    const second = charm(["Stash", 4, 0]);
    const more = [files[0], d2s("CHARM-A", [wanted, second])];
    const mixed = run(loadout(grand, piece(second, 0, 2)), [grand.id], more);
    assert.deepEqual(mixed.off, ids(low, other));
    assert.deepEqual(itemsOf(after(more, mixed.files), "Main.d2s").map(id).sort(), ids(small, second));
  });

  check("a dead hardcore character's loadout can't be taken from its save", async () => {
    const read = (flags) => parseSaveFiles([d2s("Hero", [ring("LeftRing")], { level: 40, flags })].map((f) => new File([f.bytes], f.name)));
    assert.equal(loadoutOf(await read("HARDCORE"), "Hero").pieces.length, 1);
    const dead = await read("HARDCORE | DEAD");
    assert.throws(() => loadoutOf(dead, "Hero"), /dead/);
  });

  let failed = 0;
  for (const [what, fn] of tests) {
    try {
      await fn();
      console.log(`ok  ${what}`);
    } catch (e) {
      failed++;
      console.log(`FAIL  ${what}: ${e.stack}`);
    }
  }
  if (failed) process.exitCode = 1;
});

const test = require("node:test");
const assert = require("node:assert/strict");
const S = require("../../lib/TWCManager/Control/static/js/schedule.js");

test("an incomplete line names what is missing and is not a rule", () => {
  const cases = [
    [{ timing: "start", time: "00:00", until: "", repeat: "weekly", days: 1 }, /until/],
    [{ timing: "late", time: "", repeat: "weekly", days: 1 }, /time/],
    [{ timing: "late", time: "07:00", repeat: "weekly", days: 0 }, /day/],
    [{ timing: "late", time: "07:00", repeat: "once", date: "" }, /date/],
  ];
  for (const [fields, missing] of cases) {
    assert.match(S.ruleFromLine(fields).error, missing);
  }
});

test("a once finishing-at line becomes a dated rule with no days", () => {
  assert.deepEqual(
    S.ruleFromLine({ car: "VIN1", limit: "100", timing: "late", time: "11:00", repeat: "once", date: "2026-12-25", days: 127 }),
    { car: "VIN1", limit: 100, timing: "late", to: 660, date: "2026-12-25" });
});

test("rule and line round-trip, including its own limit and all cars", () => {
  const lines = [
    // start: from is the time, to is until; the late-only fields are dropped
    { id: "a1", active: false, car: "", limit: "", timing: "start", time: "22:30",
      until: "06:15", notBefore: "", repeat: "weekly", days: 0x41, date: "",
      overrun: null, amps: "" },
    // late: from is "no earlier than", and a set "if not done" choice is kept
    { id: "b2", active: true, car: "VIN1", limit: "80", timing: "late", time: "07:00",
      until: "", notBefore: "01:00", repeat: "once", date: "2026-12-25", days: 0,
      overrun: false, amps: "16" },
  ];
  for (const line of lines) {
    assert.deepEqual(S.lineFromRule(S.ruleFromLine(line)), line);
  }
});

test("changing a line's timing keeps its window", () => {
  const late = { time: "05:00", until: "", notBefore: "00:00" };
  const start = { time: "00:00", until: "05:00", notBefore: "" };
  assert.deepEqual(S.retimed(late, "start"), start);
  assert.deepEqual(S.retimed(start, "late"), late);
});

test("status text", () => {
  // Monday 21 December 2026, 20:00 local
  const now = new Date(2026, 11, 21, 20, 0);
  const vehicles = [{ vin: "VIN1", name: "Model Y" }, { vin: "VIN2", name: "" }];
  const row = (fields) => Object.assign({ rule: "r", vin: "VIN1", plannedStart: null,
    started: false, blockedBy: null, amps: null, reached: false, late: false }, fields);
  const late = { active: true, timing: "late", car: "VIN1", next: "2026-12-21T19:00:00" };
  const all = { active: true, timing: "start", car: null, next: "2026-12-22T00:00:00" };
  const cases = [
    [late, [row({ plannedStart: "2026-12-21T23:40:00" })], "starts about 23:40"],
    [late, [row({ plannedStart: "2026-12-22T03:10:00" })], "starts about Tue 03:10"],
    [late, [row({ plannedStart: "2026-12-22T00:00:00", mayMiss: true, target: 90, deadline: "2026-12-22T05:00:00" })],
     "starts about Tue 00:00, may not reach 90% by Tue 05:00"],
    [late, [row({ started: true, amps: 24, mayMiss: true, target: 90, deadline: "2026-12-21T23:00:00" })],
     "charging at 24 A, may not reach 90% by 23:00"],
    [late, [row({ blockedBy: "Peak Electricity" })], "blocked by Peak Electricity"],
    [late, [row({ blockedBy: "no charging point" })], "no charging point"],
    // Held rates are watts over volts, so rarely whole amps
    [late, [row({ started: true, amps: 27.77777777777778 })], "charging at 28 A"],
    [late, [row({ started: true, amps: 32, late: true })], "late, still charging"],
    [late, [row({ started: true, amps: 16, reached: true })], "done"],
    [late, [], "waiting"],
    [Object.assign({}, late, { active: false }), [row({ started: true, amps: 16 })], "off"],
    [Object.assign({}, late, { car: "VIN9" }), [], "car not known"],
    [late, [row({ blockedBy: "unknown car" })], "car not known"],
    // An every-car start rule has no rows: it runs as the Scheduled Charging policy
    [all, [], "starts Tue 00:00"],
    [Object.assign({}, all, { next: "2026-12-21T19:00:00" }), [], "on now"],
    [Object.assign({}, all, { timing: "late" }),
     [row({ started: true, amps: 10 }), row({ vin: "VIN2", plannedStart: "2026-12-21T23:00:00" })],
     "Model Y charging at 10 A; VIN2 starts about 23:00"],
  ];
  for (const [rule, status, text] of cases) {
    assert.equal(S.statusText(rule, status, vehicles, now), text);
  }
});

test("days in words", () => {
  const cases = [
    [127, "every day"],
    [31, "weekdays"],
    [15, "Mon–Thu"],
    [21, "Mon, Wed, Fri"],
    [3, "Mon, Tue"],
    // a run over the weekend into Monday reads as one
    [99, "Sat–Tue"],
    [0, "no days"],
  ];
  for (const [days, text] of cases) {
    assert.equal(S.daysText(days), text);
  }
});

test("green energy and Otherwise choices become the settings the policy list reads", () => {
  const cases = [
    [["-1", "16"], { nonScheduledAction: 1, nonScheduledAmpsMax: 16, hourResumeTrackGreenEnergy: -1 }],
    [["9", "0"], { nonScheduledAction: 1, nonScheduledAmpsMax: 0, hourResumeTrackGreenEnergy: 9 }],
    // charging at a rate with no green energy
    [["off", "16"], { nonScheduledAction: 1, nonScheduledAmpsMax: 16, hourResumeTrackGreenEnergy: 24 }],
    [["off", "0"], { nonScheduledAction: 2 }],
    [["any", "16"], { nonScheduledAction: 3 }],
  ];
  for (const [args, settings] of cases) {
    assert.deepEqual(S.otherwiseSettings(...args), settings);
  }
});

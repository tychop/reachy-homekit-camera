const assert = require("assert");
const {
  cloneWindows,
  scheduleSignature,
  shouldApplyServerSchedule,
  shouldApplyServerField,
} = require("../reachy_homekit_camera/static/schedule.js");

const empty = [];
const draft = [{ days: ["mon", "tue", "wed", "thu", "fri"], start: "18:00", end: "23:00" }];

assert.strictEqual(shouldApplyServerSchedule({ scheduleLoaded: false, scheduleDirty: false, scheduleSig: "" }, empty), true);

const loaded = { scheduleLoaded: true, scheduleDirty: false, scheduleSig: scheduleSignature(empty) };
assert.strictEqual(shouldApplyServerSchedule(loaded, empty), false);
assert.strictEqual(shouldApplyServerSchedule(loaded, draft), true);

const dirty = { scheduleLoaded: true, scheduleDirty: true, scheduleSig: scheduleSignature(empty) };
assert.strictEqual(shouldApplyServerSchedule(dirty, empty), false);
assert.strictEqual(shouldApplyServerSchedule(dirty, draft), false);

assert.deepStrictEqual(cloneWindows(draft)[0].days, draft[0].days);
cloneWindows(draft)[0].days.push("sat");
assert.deepStrictEqual(draft[0].days, ["mon", "tue", "wed", "thu", "fri"]);

assert.strictEqual(shouldApplyServerField(true, false), false);
assert.strictEqual(shouldApplyServerField(false, true), false);
assert.strictEqual(shouldApplyServerField(false, false), true);

console.log("ok");

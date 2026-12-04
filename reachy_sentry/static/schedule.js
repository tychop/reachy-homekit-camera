/* Shared draft/dirty helpers for the schedule editor. Safe to load in Node. */
(function (root) {
  function cloneWindows(windows) {
    return (windows || []).map(function (item) {
      return {
        days: Array.isArray(item.days) ? item.days.slice() : [],
        start: item.start,
        end: item.end,
        pattern: item.pattern || "sweep",
      };
    });
  }

  function scheduleSignature(windows) {
    return JSON.stringify(cloneWindows(windows));
  }

  function shouldApplyServerSchedule(state, serverWindows) {
    if (!state.scheduleLoaded) return true;
    if (state.scheduleDirty) return false;
    return scheduleSignature(serverWindows) !== state.scheduleSig;
  }

  function shouldApplyServerField(dirty, pending) {
    return !dirty && !pending;
  }

  var api = {
    cloneWindows: cloneWindows,
    scheduleSignature: scheduleSignature,
    shouldApplyServerSchedule: shouldApplyServerSchedule,
    shouldApplyServerField: shouldApplyServerField,
  };
  root.ReachySchedule = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window : globalThis);

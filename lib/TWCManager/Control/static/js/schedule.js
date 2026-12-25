// The Schedule page: one line for each charge rule, saved through the rule
// API one rule at a time, so two tabs editing different rules never undo
// each other. Rules are not ordered; lines are shown in the order stored.
var Schedule = (function () {
  var S = {};

  var WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  // Monday is bit 0 of a rule's days
  var DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

  function minutes(text) {
    var m = /^(\d\d):(\d\d)/.exec(text || "");
    return m ? Number(m[1]) * 60 + Number(m[2]) : null;
  }

  function formatters() {
    if (typeof Format !== "undefined") {
      return Format;
    }
    return require("./format.js");
  }

  // "HH:MM" for a time input; empty for a time the rule leaves out
  function clock(minute) {
    return minute == null ? "" : formatters().clock(minute / 60);
  }

  function json(url) {
    return fetch(url, { cache: "no-store" }).then(function (r) {
      return r.json();
    });
  }

  // ---- Pure helpers (tested under Node) ----

  // Form values to rule JSON, or {error: what is missing}. Keys the server
  // defaults (active, overrun, every car, the car's own limit) are left out
  // when the line leaves them at that default.
  S.ruleFromLine = function (f) {
    var rule = {};
    if (f.id) {
      rule.id = f.id;
    }
    if (f.active === false) {
      rule.active = false;
    }
    if (f.car) {
      rule.car = f.car;
    }
    if (f.limit) {
      rule.limit = Number(f.limit);
    }
    rule.timing = f.timing;
    var time = minutes(f.time);
    if (time == null) {
      return { error: f.timing === "start" ? "needs a start time" : "needs a finish time" };
    }
    if (f.timing === "start") {
      var until = minutes(f.until);
      if (until == null) {
        return { error: "needs a time to charge until" };
      }
      rule.from = time;
      rule.to = until;
    } else {
      var notBefore = minutes(f.notBefore);
      if (notBefore != null) {
        rule.from = notBefore;
      }
      rule.to = time;
      if (f.overrun === true || f.overrun === false) {
        rule.overrun = f.overrun;
      }
    }
    if (f.repeat === "once") {
      if (!f.date) {
        return { error: "needs a date" };
      }
      rule.date = f.date;
    } else {
      if (!f.days) {
        return { error: "needs at least one day" };
      }
      rule.days = f.days;
    }
    if (f.amps) {
      var amps = Number(f.amps);
      if (!(amps > 0)) {
        return { error: "needs at most a number of amps above 0" };
      }
      rule.amps = amps;
    }
    return rule;
  };

  // The times a line keeps when its timing changes: the same window, read
  // the other way. "Finishing at 05:00, no earlier than 00:00" and
  // "starting at 00:00, until 05:00" cover the same hours
  S.retimed = function (f, timing) {
    if (timing === "start") {
      return { time: f.notBefore, until: f.time, notBefore: "" };
    }
    return { time: f.until, until: "", notBefore: f.time };
  };

  // Rule JSON to form values; the inverse of ruleFromLine
  S.lineFromRule = function (rule) {
    var start = rule.timing === "start";
    return {
      id: rule.id || "",
      active: rule.active !== false,
      car: rule.car || "",
      limit: rule.limit == null ? "" : String(rule.limit),
      timing: rule.timing,
      time: clock(start ? rule.from : rule.to),
      until: start ? clock(rule.to) : "",
      notBefore: start ? "" : clock(rule.from),
      repeat: rule.date ? "once" : "weekly",
      days: rule.date ? 0 : rule.days || 0,
      date: rule.date || "",
      overrun: start || rule.overrun == null ? null : rule.overrun,
      amps: rule.amps == null ? "" : String(rule.amps),
    };
  };

  // "03:10" today, else "Tue 03:10"; at is a local time without an offset
  function when(at, now) {
    var d = new Date(at);
    var time = clock(d.getHours() * 60 + d.getMinutes());
    return d.toDateString() === now.toDateString() ? time : WEEKDAYS[d.getDay()] + " " + time;
  }

  function carText(row, now) {
    if (row.reached) {
      return "done";
    }
    if (row.blockedBy === "no charging point") {
      return "no charging point";
    }
    if (row.blockedBy) {
      return "blocked by " + row.blockedBy;
    }
    if (row.late) {
      return "late, still charging";
    }
    var text = "waiting";
    if (row.amps != null) {
      text = "charging at " + Math.round(row.amps) + " A";
    } else if (row.plannedStart && new Date(row.plannedStart) > now) {
      text = "starts about " + when(row.plannedStart, now);
    }
    // "May": the room a grid limit leaves is forecast from the house's past
    // load, and a car's pack may be larger or smaller than assumed
    if (row.mayMiss) {
      text += ", may not reach " + row.target + "% by " + when(row.deadline, now);
    }
    return text;
  }

  // What the rule is doing, from its status rows (see getChargeRules)
  // The settings the policy list reads for the green energy and Otherwise
  // choices. green is "off", "any", or the hour daylight charging starts
  // ("-1" for sunrise). Not charging with no green energy is "Do not
  // Charge", which other clients know; 24 is an hour that never comes.
  S.otherwiseSettings = function (green, choice) {
    if (green === "any") {
      return { nonScheduledAction: 3 };
    }
    var amps = Number(choice);
    if (green === "off" && amps === 0) {
      return { nonScheduledAction: 2 };
    }
    return {
      nonScheduledAction: 1,
      nonScheduledAmpsMax: amps,
      hourResumeTrackGreenEnergy: green === "off" ? 24 : Number(green),
    };
  };

  // A days bitmap in words: "weekdays", "Mon–Thu", "Mon, Wed, Fri"
  S.daysText = function (days) {
    var names = { 0: "no days", 127: "every day", 31: "weekdays", 96: "weekends" };
    if (names[days]) {
      return names[days];
    }
    var on = function (i) {
      return !!(days & (1 << ((i + 7) % 7)));
    };
    var runs = [];
    for (var i = 0; i < 7; i++) {
      // A run starts on a day that is on after one that is off, so a run
      // over the weekend into Monday reads as one
      if (on(i) && !on(i - 1)) {
        var end = i;
        while (on(end + 1)) {
          end++;
        }
        var first = DAY_NAMES[i];
        var last = DAY_NAMES[end % 7];
        var length = end - i + 1;
        runs.push(length === 1 ? first : length === 2 ? first + ", " + last : first + "\u2013" + last);
      }
    }
    return runs.join(", ");
  };

  S.statusText = function (rule, status, vehicles, now) {
    if (!rule.active) {
      return "off";
    }
    var known = (vehicles || []).some(function (v) {
      return v.vin === rule.car;
    });
    var unknown = status.some(function (row) {
      return row.blockedBy === "unknown car";
    });
    if ((rule.car && !known) || unknown) {
      return "car not known";
    }
    if (!status.length) {
      // An every-car start rule runs as the Scheduled Charging policy, so
      // its window is all there is to say; other rules wait for a car
      if (rule.timing !== "start" || rule.car || !rule.next) {
        return "waiting";
      }
      return new Date(rule.next) > now ? "starts " + when(rule.next, now) : "on now";
    }
    return status
      .map(function (row) {
        if (rule.car) {
          return carText(row, now);
        }
        var car = (vehicles || []).find(function (v) {
          return v.vin === row.vin;
        });
        return ((car && car.name) || row.vin) + " " + carText(row, now);
      })
      .join("; ");
  };

  // ---- The page ----

  function el(tag, attrs, children) {
    var node = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) {
      if (k === "text") {
        node.textContent = attrs[k];
      } else {
        node.setAttribute(k, attrs[k]);
      }
    });
    (children || []).forEach(function (c) {
      node.appendChild(c);
    });
    return node;
  }

  // Text between the controls of a line, which lays out as a flex row
  function word(text) {
    return el("span", { class: "mx-1", text: text });
  }

  // A run of controls that a line shows or hides together; an inline style
  // so that the hidden attribute still hides it
  function part(children) {
    return el("span", { style: "display: inline-flex; align-items: center" }, children);
  }

  function select(options, value) {
    var s = el("select", { class: "form-control form-control-sm d-inline-block w-auto" });
    options.forEach(function (o) {
      s.appendChild(el("option", { value: o[0], text: o[1] }));
    });
    s.value = value;
    return s;
  }

  // Shows a stored limit that is not one of the steps, such as 72
  function limitOptions(value) {
    var options = [["", "its own limit"]];
    for (var l = 50; l <= 100; l += 5) {
      options.push([String(l), l + "%"]);
    }
    if (value && !options.some(function (o) { return o[0] === value; })) {
      options.push([value, value + "%"]);
      options.sort(function (a, b) {
        return (Number(a[0]) || 0) - (Number(b[0]) || 0);
      });
    }
    return options;
  }

  function timeInput(value) {
    var input = el("input", { type: "time", step: "900", class: "form-control form-control-sm d-inline-block w-auto" });
    input.value = value;
    return input;
  }

  // The stored answer, or {error, status}; never rejects, so a dropped
  // connection does not stop a line's later saves
  function send(url, body) {
    return fetch(url, { method: "POST", body: JSON.stringify(body) })
      .then(function (r) {
        return r.status === 204 ? {} : r.json().then(function (data) {
          return r.ok ? data : { error: data.error || "not saved", status: r.status };
        });
      })
      .catch(function () {
        return { error: "not saved" };
      });
  }

  function Line(page, rule) {
    var line = this;
    var f = S.lineFromRule(rule);
    var cars = [["", "all cars"]].concat(
      page.vehicles.map(function (v) {
        return [v.vin, v.name || v.vin];
      })
    );
    if (f.car && !cars.some(function (c) { return c[0] === f.car; })) {
      cars.push([f.car, f.car]);
    }
    this.page = page;
    this.id = f.id;
    this.overrunSet = f.overrun != null;
    this.saving = Promise.resolve();

    this.active = el("input", { type: "checkbox", class: "rule-switch", role: "switch", title: "on or off" });
    this.active.checked = f.active;
    this.car = select(cars, f.car);
    this.limit = select(limitOptions(f.limit), f.limit);
    this.timing = select([["start", "starting at"], ["late", "finishing at"]], f.timing);
    this.time = timeInput(f.time);
    this.until = timeInput(f.until);
    this.repeat = select([["weekly", "weekly"], ["once", "once"]], f.repeat);
    this.date = el("input", { type: "date", class: "form-control form-control-sm d-inline-block w-auto" });
    this.date.value = f.date;
    this.days = DAY_NAMES.map(function (name, i) {
      var box = el("input", { type: "checkbox" });
      box.checked = !!(f.days & (1 << i));
      return box;
    });
    this.notBefore = timeInput(f.notBefore);
    this.overrun = select([["keep", "keep charging"], ["stop", "stop"]], f.overrun ? "keep" : "stop");
    this.amps = el("input", { type: "number", min: "1", step: "1", class: "form-control form-control-sm d-inline-block", style: "width: 5em" });
    this.amps.value = f.amps;
    this.status = el("span", { class: "text-muted rule-status" });

    this.untilPart = part([word("until"), this.until]);
    // A drop-down of day boxes, its button naming the days chosen
    this.daysButton = el("button", { type: "button", class: "btn btn-sm btn-outline-secondary dropdown-toggle", "data-toggle": "dropdown" });
    var dayMenu = el("div", { class: "dropdown-menu px-3" },
      this.days.map(function (box, i) {
        return el("label", { class: "d-block mb-1" }, [box, document.createTextNode(" " + DAY_NAMES[i])]);
      })
    );
    // Stays open while days are ticked
    dayMenu.addEventListener("click", function (event) {
      event.stopPropagation();
    });
    this.daysPart = part([word("on"), el("div", { class: "dropdown" }, [this.daysButton, dayMenu])]);
    this.datePart = part([word("on"), this.date]);
    // Each a choice of its own, spaced apart by the panel
    this.notBeforePart = part([word("no earlier than"), this.notBefore]);
    this.overrunPart = part([word("if not done by then:"), this.overrun]);
    this.more = el("div", { class: "rule-more form-inline", hidden: "" }, [
      this.notBeforePart, this.overrunPart, part([word("at most"), this.amps, word("A")]),
    ]);
    this.moreButton = el("button", { type: "button", class: "btn btn-sm btn-link rule-expand", "aria-expanded": "false" });
    var remove = el("button", { type: "button", class: "btn btn-sm btn-outline-danger", text: "×", title: "delete" });
    // Each cell is a column of the page's grid, so the same piece of every
    // line sits in the same column
    this.cells = [
      part([this.active, word("Charge")]),
      this.car,
      part([word("to"), this.limit]),
      this.timing,
      this.time,
      this.untilPart,
      this.repeat,
      el("span", {}, [this.daysPart, this.datePart]),
      this.moreButton,
      remove,
      this.status,
    ];
    this.node = el("div", { class: "rule-line" }, this.cells.concat([this.more]));

    this.moreButton.addEventListener("click", function () {
      line.more.hidden = !line.more.hidden;
      line.show();
    });
    remove.addEventListener("click", function () {
      line.remove();
    });
    this.timing.addEventListener("change", function () {
      var times = S.retimed(line.fields(), line.timing.value);
      line.time.value = times.time;
      line.until.value = times.until;
      line.notBefore.value = times.notBefore;
    });
    this.overrun.addEventListener("change", function () {
      line.overrunSet = true;
    });
    this.node.addEventListener("change", function () {
      line.show();
      line.save();
    });
    this.show();
  }

  Line.prototype.fields = function () {
    return {
      id: this.id,
      active: this.active.checked,
      car: this.car.value,
      limit: this.limit.value,
      timing: this.timing.value,
      time: this.time.value,
      until: this.until.value,
      notBefore: this.notBefore.value,
      repeat: this.repeat.value,
      days: this.days.reduce(function (sum, box, i) {
        return sum + (box.checked ? 1 << i : 0);
      }, 0),
      date: this.date.value,
      overrun: this.overrunSet ? this.overrun.value === "keep" : null,
      amps: this.amps.value,
    };
  };

  // Shows the parts this line's choices use
  Line.prototype.show = function () {
    var start = this.timing.value === "start";
    var once = this.repeat.value === "once";
    // Kept in its column on a wide screen, so the columns after it stay
    // aligned; the page's style sheet decides
    this.untilPart.classList.toggle("rule-unused", !start);
    this.notBeforePart.hidden = start;
    this.overrunPart.hidden = start;
    this.daysPart.hidden = once;
    this.datePart.hidden = !once;
    this.daysButton.textContent = S.daysText(this.fields().days);
    if (!this.overrunSet) {
      // A once rule is for a deadline that matters; a weekly one is routine
      this.overrun.value = once ? "keep" : "stop";
    }
    var open = !this.more.hidden;
    // Marked when a field inside is set, so a closed panel does not hide it
    var usual = once ? "keep" : "stop";
    var set = this.amps.value || (!start && (this.notBefore.value || this.overrun.value !== usual));
    this.moreButton.textContent = (open ? "\u25be more" : "\u25b8 more") + (set && !open ? " \u2022" : "");
    this.moreButton.setAttribute("aria-expanded", String(open));
    var opacity = this.active.checked ? "" : "0.5";
    // The switch stays clear, so an off rule shows how to turn it on
    this.cells.slice(1).concat([this.more]).forEach(function (cell) {
      cell.style.opacity = opacity;
    });
  };

  Line.prototype.save = function () {
    var line = this;
    // One save at a time, so a new line is added once and then replaced
    this.saving = this.saving.then(function () {
      var rule = S.ruleFromLine(line.fields());
      if (rule.error) {
        line.status.textContent = rule.error;
        return;
      }
      line.status.textContent = "saving";
      return send("/api/setChargeRule", rule).then(function (stored) {
        // Kept until a save succeeds, so a refresh cannot hide that the
        // inputs differ from the stored rule
        line.error = stored.error;
        if (stored.error) {
          line.status.textContent = stored.error;
          return;
        }
        line.id = stored.id;
        line.page.refresh();
      });
    });
  };

  Line.prototype.remove = function () {
    var line = this;
    this.saving = this.saving.then(function () {
      var done = line.id ? send("/api/deleteChargeRule", { id: line.id }) : Promise.resolve({});
      return done.then(function (answer) {
        // 404: already deleted, from another tab
        if (answer.error && answer.status !== 404) {
          // Kept, as a failed save is, so a refresh does not hide it
          line.error = answer.error;
          line.status.textContent = answer.error;
          return;
        }
        line.drop();
      });
    });
  };

  // Removes the line from the page, once
  Line.prototype.drop = function () {
    var i = this.page.lines.indexOf(this);
    if (i >= 0) {
      this.page.lines.splice(i, 1);
      this.node.remove();
    }
  };

  function Page(root, vehicles, config) {
    this.root = root;
    this.vehicles = vehicles;
    var limit = config.scheduledLimit;
    this.defaultLimit = limit >= 50 && limit <= 100 ? limit : null;
    this.lines = [];
  }

  Page.prototype.add = function (rule) {
    var line = new Line(this, rule);
    this.lines.push(line);
    this.root.appendChild(line.node);
    return line;
  };

  // Status, and the lines of rules gone: lines keep what is typed into them
  Page.prototype.refresh = function () {
    var page = this;
    return json("/api/getChargeRules").then(function (data) {
      page.showStatus(data.rules);
      return data.rules;
    });
  };

  Page.prototype.showStatus = function (rules) {
    var page = this;
    var now = new Date();
    this.lines.slice().forEach(function (line) {
      var missing = S.ruleFromLine(line.fields()).error;
      var rule = rules.find(function (r) {
        return r.id === line.id;
      });
      // A line whose rule the server has listed and no longer does was
      // deleted in another tab, or was a once rule that is done. One not yet
      // listed may be saving, and an answer read before it saved lacks it
      if (!rule && line.listed) {
        line.drop();
        return;
      }
      line.listed = !!rule;
      var error = missing || line.error;
      if (error || rule) {
        line.status.textContent = error || S.statusText(rule, rule.status, page.vehicles, now);
      }
    });
  };

  S.start = function () {
    var root = document.getElementById("rules");
    Promise.all([json("/api/getVehicles"), json("/api/getConfig")]).then(function (answers) {
      var vehicles = answers[0].vehicles.filter(function (v) {
        return v.vin;
      });
      var page = new Page(root, vehicles, answers[1].config || {});
      json("/api/getChargeRules").then(function (data) {
        data.rules.forEach(function (rule) {
          page.add(rule);
        });
        page.showStatus(data.rules);
        setInterval(function () {
          page.refresh();
        }, 10000);
      });
      document.getElementById("addRule").addEventListener("click", function () {
        page.add({ timing: "start", days: 127, limit: page.defaultLimit });
        page.refresh();
      });
    });
    // The green energy and Otherwise choices and their limits save through
    // the Settings form handler, which writes settings.json
    var green = document.getElementById("greenChoice");
    var choice = document.getElementById("otherwiseChoice");
    document.getElementById("otherwise").addEventListener("change", function () {
      // At any hour, green energy leaves nothing for Otherwise
      document.getElementById("otherwiseRow").hidden = green.value === "any";
      document.getElementById("greenLimitPart").hidden = green.value === "off";
      document.getElementById("otherLimitPart").hidden = choice.value === "0";
      var fields = S.otherwiseSettings(green.value, choice.value);
      ["greenEnergyLimit", "nonScheduledLimit"].forEach(function (name) {
        fields[name] = document.getElementById(name).value;
      });
      fetch("/settings/save", {
        method: "POST",
        headers: { "Content-Type": "application/x-www-form-urlencoded" },
        body: Object.keys(fields).map(function (k) {
          return encodeURIComponent(k) + "=" + encodeURIComponent(fields[k]);
        }).join("&"),
        // It answers with a redirect to the home page, which is not needed
        redirect: "manual",
      });
    });
  };

  return S;
})();
if (typeof module !== "undefined") {
  module.exports = Schedule;
}

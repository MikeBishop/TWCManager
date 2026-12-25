"""
Per-car charge requests: the cars here a rule must start now, and the
rate each started car is held at.

A car stays started (latched) under a rule until its window ends or it
reaches its target, so a moving estimate of its need never stops and
restarts it. Under an overrun rule a car still short at the deadline stays
started until it reaches its target or leaves.
Rules and latches live in settings, which loadSettings replaces after the
master is built, so they are read afresh each pass.

House load comes and goes, so a start is also planned against the house's
own draw at the same time on each of the last two days, kept in settings as
a mean per 15-minute slot. The draw, not what a grid limit left, so the
history holds when the limit changes.
"""

import dataclasses
import datetime
import functools
import json
import logging
import math
import uuid
from typing import Callable, FrozenSet, List, NamedTuple, Optional

from TWCManager.ChargeRules import Planner
from TWCManager.ChargeRules.Rule import (
    Rule,
    Window,
    between,
    chargeLimit,
    closed,
    fromJSON,
    legacyRule,
    number,
    toJSON,
    windows,
)
from TWCManager.Vehicle import Presence
from TWCManager.Vehicle.Phases import carPhases
from TWCManager.Vehicle.Providers.Provider import vehicleMaxAmps
from TWCManager.Vehicle.Registry.Fields import READ_MAX_AGE

logger = logging.getLogger(__name__.split(".")[0] + ".ChargeRules")

CHARGE_EFFICIENCY = 0.9
REPLAN_SECS = 300
# A started car whose start, replanned from its level now, is this far off
# stops until then. Started cars are held at no less than half their full
# rate, so each finishes early and its replanned start comes after now; the
# gap from that start being reached to this keeps a car from flapping
RELEASE_AFTER = datetime.timedelta(hours=1)
SELF_CAPPED = 0.9  # of its offer
KEY = "chargeRequests"
SLOT = 900
DAY = 86400 // SLOT
RULES = "chargeRules"


class PointFact(NamedTuple):
    maxWatts: float
    minWatts: float
    budgets: FrozenSet[str]
    offered: float  # its target as last distributed


class Hold(NamedTuple):
    watts: float
    limit: Optional[int]  # None: the car's own limit
    rule: str


class Latch(NamedTuple):
    end: datetime.datetime  # naive local, its window's end
    start: datetime.datetime  # when it latched: the car's planned start since


class _Car(NamedTuple):
    # A plugged-in car under a rule that plans it; planned when its point is
    # known
    rule: Rule
    row: dict  # its status
    fact: Optional[PointFact]
    demand: Optional[Planner.Demand]
    span: Window  # its occurrence
    own: Optional[int]  # its own limit
    # The Wh it owes from a given level, or from its level now if higher, at
    # a rate it will get: the slow last points take longer at a higher rate
    owedFrom: Optional[Callable[..., float]] = None
    soc: Optional[float] = None  # its level now, where known
    reported: bool = False  # owing what its own time to full implies


def _latch(entry):
    # A stored latch, or None
    try:
        end, start = map(
            datetime.datetime.fromisoformat, (entry["end"], entry["start"])
        )
        naive = end.tzinfo is None and start.tzinfo is None
        return Latch(end, start) if naive else None
    except (TypeError, KeyError, ValueError):
        return None


def _reportedNeed(car, target, fact, full):
    # The offered Wh a charging car's own time to its limit implies, when that
    # limit is the target: its time already allows for its taper. Its amps by
    # its volts are apparent watts, as the plan counts them
    age = car.age("timeToFullCharge")
    if age is None or age > READ_MAX_AGE or car.value("chargingState") != "Charging":
        return None
    if number(car.value("chargeLimit")) != target:
        return None
    fields = ("timeToFullCharge", "actualCurrent", "voltage")
    hours, amps, volts = (number(car.value(f), 0) for f in fields)
    watts = amps * volts * (carPhases(car) or 1)
    if hours <= 0 or watts <= 0:
        return None
    # A car drawing well under its offer is capping itself, so more would not
    # shorten its time. A tenth clears whole-amp rounding; a taper step is 12%.
    # A car on fewer phases than its point offers looks capped too: planned at
    # full rate, it starts early
    return hours * (full if watts < SELF_CAPPED * fact.offered else watts)


def _plans(rule):
    # A start rule for every car is the site policy's, not the planner's
    return rule.timing == "late" or rule.car is not None


def _index(entries, ruleId):
    # The stored entry with that id, by its place in the list, or None
    return next(
        (
            i
            for i, e in enumerate(entries)
            if isinstance(e, dict) and e.get("id") == ruleId
        ),
        None,
    )


def isoRows(rows):
    """rows with their times as ISO text, for JSON."""
    iso = lambda v: v.isoformat() if isinstance(v, datetime.datetime) else v
    return [{k: iso(v) for k, v in row.items()} for row in rows]


def _rule(entry):
    # A stored entry as every read takes it; raises ValueError
    rule = fromJSON(entry)
    if rule.id is None:
        raise ValueError("A stored rule needs an id")
    if rule.timing == "cheap":
        raise ValueError("Charging when cheapest needs a price forecast")
    return rule


def _row(**fields):
    # A status row (see status()), not yet started
    row = dict.fromkeys(("packKWh", "deadline", "plannedStart", "blockedBy", "amps"))
    row.update(started=False, reached=False, late=False, mayMiss=False)
    return dict(row, **fields)


def _stored(latches):
    stored = {}
    for (key, ruleId), x in latches.items():
        latch = {"end": x.end.isoformat(), "start": x.start.isoformat()}
        stored.setdefault(key, {})[ruleId] = latch
    return stored


def _slots(store):
    # The recorded slots, as slot: mean amps. Stored compactly, as the first
    # slot's number and a mean or null for each slot from it
    raw = store.get("load") if isinstance(store, dict) else None
    try:
        first, amps = int(raw["from"]), raw["amps"]
    except (KeyError, TypeError, ValueError):
        return {}
    slots = {}
    for slot, x in enumerate(amps if isinstance(amps, list) else (), first):
        try:
            slots[slot] = float(x)
        except (TypeError, ValueError):
            pass
    return slots


class ChargeRequests:
    def __init__(self, master):
        self.master = master
        self.holds = {}
        self.changed = frozenset()
        self.blockedBy = None
        # Each held (key, rule id)'s rate before its rule's cap is shared,
        # and when set
        self._rated = {}
        self._status = []
        # The load slot in progress: its number, unrounded mean and readings
        self._running = (None, 0, 0)
        # The stored rules already warned of
        self._skipped = set()

    def rules(self) -> List[Rule]:
        """The stored rules that are valid."""
        self._upgrade()
        with self.master.settingsLock:
            entries = list(self._entries())
        found = []
        for entry in entries:
            try:
                found.append(_rule(entry))
            except ValueError as e:
                # Read every pass: warn once a run, not once a second
                text = json.dumps(entry, sort_keys=True, default=str)
                if text not in self._skipped:
                    self._skipped.add(text)
                    logger.warning("Skipped a stored charge rule: %s: %s", e, text)
        return found

    def _upgrade(self):
        # The first read makes the list from the old schedule keys, and
        # leaves those keys as they are, so a rollback finds the schedule as
        # it was. The limit is read with no lock held: a policy value may
        # read a module
        if RULES in self.master.settings:
            return
        limit = self._upgradeLimit()
        with self.master.settingsLock:
            settings = self.master.settings
            if RULES in settings:
                return
            rule = legacyRule(settings, limit)
            if rule:
                now = datetime.datetime.now().replace(microsecond=0)
                rule = dataclasses.replace(rule, legacy=True, created=now)
            settings[RULES] = [toJSON(rule)] if rule else []
        self.master.queue_background_task({"cmd": "saveSettings"})

    def _entries(self):
        # The stored list, under settingsLock. Settings loaded since the
        # upgrade ran may not have it yet
        entries = self.master.settings.get(RULES, [])
        if isinstance(entries, list):
            return entries
        if "list" not in self._skipped:
            self._skipped.add("list")
            logger.warning("Ignored stored charge rules that are not a list")
        return []

    def _upgradeLimit(self):
        # The Scheduled Charging policy's limit as it stands, override
        # included: the old schedule charged to it. Outside 50 to 100 it set
        # none, and the car kept its own
        policy = self.master.getModuleByName("Policy")
        scheduled = policy.getPolicyByName("Scheduled Charging") if policy else None
        limit = scheduled and scheduled.get("charge_limit")
        # The default entry reads its limit from the rules, so it has none to
        # give the first one; it stands for scheduledLimit
        if not scheduled or limit == "scheduledChargeLimit()":
            return self._configLimit()
        return chargeLimit(policy.policyValue(limit))

    def _configLimit(self):
        return chargeLimit(self.master.config["config"].get("scheduledLimit"))

    def _save(self, entries):
        # Under settingsLock
        self.master.settings[RULES] = entries
        self.master.queue_background_task({"cmd": "saveSettings"})

    def _put(self, rule):
        # Stores rule in place of the entry with its id, else as a new one
        # (id None: a new id); under settingsLock. Raises ValueError for a
        # rule no read would load
        entries = list(self._entries())
        index = None if rule.id is None else _index(entries, rule.id)
        now = datetime.datetime.now().replace(microsecond=0)
        rule = dataclasses.replace(
            rule, id=rule.id or uuid.uuid4().hex[:8], created=rule.created or now
        )
        _rule(toJSON(rule))
        if index is None:
            entries.append(toJSON(rule))
        else:
            entries[index] = toJSON(rule)
        self._save(entries)
        return rule

    def setRule(self, rule: Rule) -> Rule:
        """Adds rule (id None: a new id) or replaces the one with its id.
        Raises ValueError for an id not stored, or a rule no read would load."""
        self._upgrade()
        with self.master.settingsLock:
            entries = self._entries()
            index = None if rule.id is None else _index(entries, rule.id)
            if rule.id is not None and index is None:
                raise ValueError("No rule has the id " + rule.id)
            try:
                old = None if index is None else fromJSON(entries[index])
            except ValueError:
                old = None
            # Whether the old API owns it is the store's to say, not the
            # caller's. The old fields name no car and no date, and always a
            # start hour
            legacy = bool(old and old.legacy)
            legacy = legacy and not (rule.car or rule.date or rule.fromMinute is None)
            created = old and old.created
            return self._put(dataclasses.replace(rule, created=created, legacy=legacy))

    def deleteRule(self, ruleId: str) -> bool:
        """Removes the rule with that id; False if there is none."""
        self._upgrade()
        with self.master.settingsLock:
            entries = list(self._entries())
            index = _index(entries, ruleId)
            if index is None:
                return False
            del entries[index]
            self._save(entries)
        return True

    def legacyRule(self) -> Optional[Rule]:
        """The rule the old schedule API owns, or None."""
        # A hand-edited one with no start hour cannot be put in its fields
        owned = (r for r in self.rules() if r.legacy and r.fromMinute is not None)
        return next(owned, None)

    def setLegacySchedule(
        self,
        enabled: bool,
        fromMinute: int,
        toMinute: int,
        days: int,
        amps: float,
        late: bool,
    ) -> None:
        """The old API's schedule: replaces, makes or (not enabled) removes
        the rule it owns, mapped as the upgrade maps the old keys."""
        self._upgrade()
        with self.master.settingsLock:
            old = self.legacyRule()
            # The old fields carry no limit: the rule keeps its own
            limit = old.limit if old else self._configLimit()
            schedule = {
                "scheduledAmpsMax": amps,
                "scheduledAmpsStartHour": fromMinute / 60,
                "scheduledAmpsEndHour": toMinute / 60,
                "scheduledAmpsDaysBitmap": days,
                "scheduledAmpsFlexStart": int(late),
            }
            rule = legacyRule(schedule, limit) if enabled else None
            if rule:
                self._put(
                    dataclasses.replace(
                        rule,
                        id=old and old.id,
                        created=old and old.created,
                        legacy=True,
                    )
                )
            elif old:
                self.deleteRule(old.id)

    def scheduledNow(self, now):
        """Of the every-car "start" rules whose window holds now, the one
        whose window ends last."""
        starts = [r for r in self.rules() if r.timing == "start" and r.car is None]
        held = [(w.end, r) for r in starts for w in windows(r, now) if w.start <= now]
        return max(held, key=lambda x: x[0])[1] if held else None

    def _load(self):
        # The valid stored latches by (key, rule id), and whether the store
        # holds anything else
        latches, dropped = {}, []
        with self.master.settingsLock:
            store = self.master.settings.get(KEY)
            raw = store.get("latches") if isinstance(store, dict) else None
            stored = raw if isinstance(raw, dict) else {}
            for key, byRule in stored.items():
                # A store written before a car could be latched under
                # several rules holds one latch a car, naming its rule
                if isinstance(byRule, dict) and isinstance(byRule.get("rule"), str):
                    byRule = {byRule["rule"]: byRule}
                if not isinstance(byRule, dict):
                    dropped.append(key)
                    continue
                for ruleId, entry in byRule.items():
                    latch = _latch(entry)
                    if latch:
                        latches[(key, ruleId)] = latch
                    else:
                        dropped.append(key + "/" + ruleId)
        dropped.sort()
        if dropped:
            logger.warning("Dropped malformed charge request latches: %s", dropped)
        return latches, bool(dropped) or (store is not None and stored is not raw)

    def _store(self, latches):
        with self.master.settingsLock:
            store = self.master.settings.get(KEY)
            store = store if isinstance(store, dict) else {}
            self.master.settings[KEY] = dict(store, latches=_stored(latches))
        self.master.queue_background_task({"cmd": "saveSettings"})

    def record(self, when):
        """Add the house's net load at epoch time when, once an EMS has
        reported. Every value 0 is no reading: an EMS that has never answered
        reports 0, and a metered house never draws nothing."""
        m = self.master
        if not any([*m.consumptionValues.values(), *m.generationValues.values()]):
            return
        amps = m.getNetLoadAmps()
        slot = int(when // SLOT)
        with m.settingsLock:
            store = m.settings.get(KEY)
            store = store if isinstance(store, dict) else {}
            # Dropping slots ahead of a clock set back bounds the list
            slots = {
                k: x for k, x in _slots(store).items() if slot - 2 * DAY <= k <= slot
            }
            new = slot not in slots
            running, mean, count = self._running
            if new:
                mean, count = 0, 0
            elif running != slot:  # restarted: the stored mean is one reading
                mean, count = slots[slot], 1
            mean += (amps - mean) / (count + 1)
            self._running = (slot, mean, count + 1)
            slots[slot] = round(mean, 1)
            first = min(slots)
            load = [slots.get(k) for k in range(first, slot + 1)]
            m.settings[KEY] = dict(store, load={"from": first, "amps": load})
        # Saved hourly; a deliberate shutdown saves settings, so only a
        # power loss can lose up to the hour in progress
        if new and slot % 4 == 0:
            m.queue_background_task({"cmd": "saveSettings"})

    def pastLoad(self, start, end):
        """The mean load over start to end (naive local) on the last two
        days, or None with no history then."""
        with self.master.settingsLock:
            slots = _slots(self.master.settings.get(KEY))
        means = []
        for slot in range(
            int(start.timestamp() // SLOT), int(end.timestamp() // SLOT) + 1
        ):
            seen = [slots[s] for s in (slot - DAY, slot - 2 * DAY) if s in slots]
            if seen:
                means.append(sum(seen) / len(seen))
        return sum(means) / len(means) if means else None

    def update(self, now, blockedBy):
        before, self.blockedBy = self.holds, blockedBy
        latches, stale = self._load()
        rules = self.rules()
        # An overriding policy holds no car, but a started car stays started
        holds, kept = ({}, latches) if blockedBy else self._plan(now, rules, latches)
        if stale or kept != latches:
            self._store(kept)
        # A once rule is done when its window has closed and no car is still
        # charging past its deadline under it
        named = {ruleId for _, ruleId in kept}
        for rule in rules:
            if rule.id not in named and closed(rule, now):
                self._expire(rule.id, now)
        # changed first: a reader that sees the new holds sees their changes
        self.changed, self.holds = frozenset(before.keys() ^ holds.keys()), holds

    def _expire(self, ruleId, now):
        # Removes the once rule with that id if it is still closed as stored:
        # an edit since this pass read the rules may have given it a new date
        with self.master.settingsLock:
            entries = self._entries()
            index = _index(entries, ruleId)
            try:
                done = index is not None and closed(fromJSON(entries[index]), now)
            except ValueError:
                done = False
            if done:
                self.deleteRule(ruleId)

    def drop(self):
        # Every car follows the site policy; latches are left as stored
        self.changed, self.holds = frozenset(self.holds), {}

    def _demands(self, now, rules, supply, latches):
        # Each plugged-in car under each rule that plans it, by (key, rule),
        # with a charging point or not: a late rule, a start rule for one car,
        # and an overrun rule whose latch on the car is past its deadline
        master, found = self.master, {}
        # The setting stands in for a car whose pack is neither reported nor learned
        packKWh = number(master.getScheduledAmpsBatterySize()) or 100
        for rule in (r for r in rules if _plans(r)):
            spans = windows(rule, now)
            overruns = rule.active and rule.overrun and rule.timing != "start"
            for car in master.vehicleRegistry.vehicles():
                # An unnamed car may be named mid-plan; its latch would not follow
                if car.vin is None or rule.car not in (None, car.vin):
                    continue
                latch = latches.get((car.key, rule.id))
                overdue = overruns and latch is not None and latch.end <= now
                if not (spans or overdue) or not Presence.pluggedHere(master, car):
                    continue
                # A limit we hold the car at is ours, not its own
                held = master.heldLimits.get(car.vin)
                own = held.outside if held else number(car.value("chargeLimit"))
                target = rule.limit or own or 100
                soc = number(car.value("batteryLevel"))
                reached = soc is not None and soc >= target
                # Past the deadline, a car at the limit it reports has stopped
                # short: its own limit not read, or ours not set. One never
                # seen to reach its target ends at the deadline
                reported = number(car.value("chargeLimit"))
                stopped = None not in (soc, reported) and soc >= reported
                late = overdue and soc is not None and not (reached or stopped)
                if not (spans or late):
                    continue
                # A late car is under the occurrence it missed, not the next
                span = Window(latch.start, latch.end) if late else spans[0]
                fact = master.pointFacts.get(car.key)
                row = _row(
                    rule=rule.id,
                    vin=car.vin,
                    target=target,
                    packKWh=car.pack() or packKWh,
                    deadline=span.end,
                    blockedBy=None if fact else "no charging point",
                    reached=reached,
                    late=late,
                )
                demand = owedFrom = reported = None
                if fact is not None:
                    # Planned in the watts offered, as the budgets count them:
                    # each delivers the power factor's share at the car
                    amps = master.convertWattsToAmps(fact.maxWatts)
                    factor = master.getRealPowerFactor(amps)
                    # Wh offered per point of charge
                    perPoint = row["packKWh"] * 10 / CHARGE_EFFICIENCY / factor
                    # The car's own maximum where known, else the point's
                    carAmps = vehicleMaxAmps(car, {"wiringMaxAmpsPerTWC": amps})
                    carWatts = master.convertAmpsToWatts(carAmps)
                    # It charges no faster than the slower of it and its point
                    full = min(fact.maxWatts, carWatts)
                    reported = _reportedNeed(car, target, fact, full)

                    def owedFrom(
                        level,
                        watts=full,
                        soc=soc or 0,
                        target=target,
                        args=(perPoint, full, carWatts),
                    ):
                        perPoint, full, carWatts = args
                        rate = min(full, watts)
                        return Planner.owedWattHours(
                            max(soc, level), target, perPoint, rate, carWatts
                        )

                    wattHours = reported or owedFrom(0)

                    budgets = fact.budgets | {"site", "rule:" + rule.id} & supply.keys()
                    demand = Planner.Demand(
                        car.key,
                        rule.id,
                        *span,
                        wattHours,
                        full,
                        frozenset(budgets),
                    )
                found[(car.key, rule.id)] = _Car(
                    rule, row, fact, demand, span, own, owedFrom, soc, bool(reported)
                )
        return found

    @staticmethod
    def _earlier(found, car, now):
        # The car's rule due before car's that holds it at the highest
        # target, among those not yet reached, or None
        mine = [
            (other.row["target"], pair)
            for pair, other in found.items()
            if other.demand
            and other.demand.key == car.demand.key
            and now < other.span.end < car.span.end
            and not other.row["reached"]
        ]
        return max(mine)[1] if mine else None

    def _shownStarts(self, found, waits, supply, now):
        # The start each waiting late rule shows. The plan owes from the
        # car's level now, so a rule due after another for the same car
        # would show a start it moves once the first rule charges the car.
        # Shown instead: its own start if that comes before the first rule's;
        # else its start from the first rule's target, if that comes after
        # the first rule's deadline; else the first rule's start, since the
        # car charges on from there
        after = {}
        for pair, car in found.items():
            if car.demand and car.span.end > now:
                first = self._earlier(found, car, now)
                if first is not None:
                    after[pair] = first
        demands = []
        for pair, car in found.items():
            if not car.demand or car.span.end <= now:
                continue
            if pair in after:
                level = found[after[pair]].row["target"]
                owed = car.owedFrom(level)
                demands.append(car.demand._replace(wattHours=owed))
            else:
                demands.append(car.demand)
        chained = Planner.slack(demands, supply, now)
        # Waits are real time: added to now as an aware time, so a start
        # across a clock change lands on the right local hour
        here = now.astimezone()
        at = lambda wait: here + max(wait, datetime.timedelta())
        starts = {}
        for pair, wait in waits.items():
            first = after.get(pair)
            if first is None:
                starts[pair] = at(wait)
                continue
            other = found[first]
            if other.rule.timing == "start":
                firstStart = other.span.start.astimezone()
            elif first in waits:
                firstStart = at(waits[first])
            else:
                firstStart = here
            if at(wait) <= firstStart:
                starts[pair] = at(wait)
            elif pair not in chained:
                # The first rule's target covers it
                continue
            elif at(chained[pair]) >= other.span.end.astimezone():
                starts[pair] = at(chained[pair])
            else:
                starts[pair] = max(firstStart, here)
        return starts

    def _plan(self, now, rules, latches):
        # The latches kept or begun this pass, and the holds they make
        master = self.master
        supply = {k: w for k, w in master._budgets().items() if w != math.inf}
        grid = master.gridAllowanceAmps  # the wiring's where no grid limit is set
        wiring = master.config["config"]["wiringMaxAmpsAllTWCs"]
        site = wiring if grid is None else min(wiring, grid)
        supply["site"] = master.convertAmpsToWatts(site)
        for rule in rules:
            if rule.amps:
                supply["rule:" + rule.id] = master.convertAmpsToWatts(rule.amps)
        found = self._demands(now, rules, supply, latches)
        # A deadline already past has no time left to plan in
        demands = [c.demand for c in found.values() if c.demand and c.span.end > now]
        # What the limit leaves over the house's usual draw until the last
        # deadline. Not the reading now: a latch lasts, so one reading in a
        # spike of house load would start a car hours early. The live
        # allowance still caps the rate it is held at
        limit = master.config["config"].get("maxAmpsAllowedFromGrid")
        last = max((d.deadline for d in demands), default=None)
        load = self.pastLoad(now, last) if limit and last else None
        if load is not None:
            room = master.getGridRoom(limit, load)
            supply["site"] = master.convertAmpsToWatts(min(wiring, room))
        # Each car owes its slow last points at the most it can draw from
        # its budgets, as it will charge them
        for pair, car in found.items():
            if car.demand:
                watts = [car.demand.fullWatts]
                watts += [supply[b] for b in car.demand.budgets if b in supply]
                owedFrom = functools.partial(car.owedFrom, watts=min(watts))
                car = car._replace(owedFrom=owedFrom)
                if not car.reported:
                    demand = car.demand._replace(wattHours=owedFrom(0))
                    car = car._replace(demand=demand)
                found[pair] = car
        demands = [c.demand for c in found.values() if c.demand and c.span.end > now]
        waits = Planner.slack(demands, supply, now)
        shorts = Planner.short(demands, supply, now)
        # A started car is released on the plan it would have once stopped:
        # one that releases on its own time to full, which a stopped car does
        # not report, starts again on the next pass
        stopped = [
            c.demand._replace(wattHours=c.owedFrom(0))
            for c in found.values()
            if c.demand and c.span.end > now
        ]
        restarts = Planner.slack(stopped, supply, now)
        shownStarts = self._shownStarts(found, waits, supply, now)
        # A latch lasts while the window it ends with has opened, in real
        # time across a clock change; past it only while the car is late
        opened = lambda w: between(w.start, now) >= datetime.timedelta()
        ends = {
            r.id: {w.end for w in windows(r, now) if opened(w)}
            for r in rules
            if _plans(r)
        }
        kept = {}
        for pair, latch in latches.items():
            car = found.get(pair)
            if car and car.row["reached"]:
                continue
            # Charged ahead of need, or started on a reading that has passed.
            # A car of unknown level owes all its charge, and one late past
            # its deadline has no start, so neither is released
            wait = restarts.get(pair)
            ahead = car and car.rule.timing != "start" and car.soc is not None
            if ahead and wait is not None and wait >= RELEASE_AFTER:
                continue
            if latch.end in ends.get(pair[1], ()) or (car and car.row["late"]):
                kept[pair] = latch
        rated = {}
        for pair, car in found.items():
            key, rule, starts = pair[0], car.rule, car.rule.timing == "start"
            car.row["mayMiss"] = pair in shorts
            # A car at its target owes nothing, so has no wait; a start rule
            # starts its car for the whole occurrence, once its point is known
            wait = waits.get(pair)
            if starts:
                due = car.demand and opened(car.span) and not car.row["reached"]
            else:
                due = wait is not None and wait <= datetime.timedelta()
            if due and pair not in kept:
                kept[pair] = Latch(car.span.end, now)
            latch = kept.get(pair)
            car.row["started"] = latch is not None
            if latch is None:
                if starts:
                    car.row["plannedStart"] = car.span.start
                elif pair in shownStarts:
                    # The wait is real time, the start a local clock time
                    begins = shownStarts[pair].astimezone()
                    car.row["plannedStart"] = begins.replace(tzinfo=None)
                continue
            car.row["plannedStart"] = latch.start
            cap = supply.get("rule:" + rule.id, math.inf)
            # Until its point is known, as after a restart, a car is held
            # at no rate of its own
            watts, at = (key in self.holds and self._rated.get(pair)) or (0, None)
            age = between(at, now).total_seconds() if at else math.inf
            if car.demand and (starts or car.row["late"]):
                watts, at = min(car.demand.fullWatts, cap), None
            elif car.demand and age >= REPLAN_SECS:
                hours = between(now, latch.end).total_seconds() / 3600
                full = min(car.demand.fullWatts, cap)
                watts = Planner.heldWatts(
                    car.demand.wattHours, hours, full, car.fact.minWatts
                )
                at = now
            rated[pair] = (watts, at, rule, cap)
        self._rated = {k: x[:2] for k, x in rated.items() if x[1]}
        # A car under several rules is held once, at the highest rate,
        # counted in that rule's total. Rules are not ordered, so a tie goes
        # to the higher limit, then the rule id
        rank = lambda p: (rated[p][0], found[p].rule.limit or found[p].own or 0, p[1])
        best = {}
        for pair in sorted(rated, key=rank):
            best[pair[0]] = rated[pair]
        # A rule's amps cap the total its cars are held at
        total = {}
        for watts, _, rule, _ in best.values():
            total[rule.id] = total.get(rule.id, 0) + watts
        holds = {}
        for key, (w, _, r, cap) in best.items():
            # The highest limit, where a rule with none asks for the car's
            # own; one not yet read may be the highest, so none is sent
            own = found[(key, r.id)].own
            limits = {found[p].rule.limit or own for p in rated if p[0] == key}
            limit = None if None in limits else max(limits)
            holds[key] = Hold(
                w * min(1, cap / max(total[r.id], 1)),
                None if limit == own else limit,
                r.id,
            )
        for (key, _), car in found.items():
            if car.row["started"] and key in holds:
                car.row["amps"] = master.convertWattsToAmps(holds[key].watts)
        # A rule for a car not known here, sold or mistyped, plans nothing
        known = {car.vin for car in master.vehicleRegistry.vehicles()}
        unknown = (r for r in rules if r.active and r.car and r.car not in known)
        self._status = [car.row for car in found.values()] + [
            _row(rule=r.id, vin=r.car, target=r.limit, blockedBy="unknown car")
            for r in unknown
        ]
        return holds, kept

    def heldWatts(self):
        return sum(h.watts for h in self.holds.values())

    def limitFor(self, vehicle, policyLimit):
        """The hold's limit for a held car (None releases), else policyLimit."""
        hold = self.holds.get(vehicle.key)
        return policyLimit if hold is None else hold.limit

    def status(self):
        """Per rule and car: rule, vin, target, packKWh, deadline, plannedStart,
        started, blockedBy (a car's own, else the overriding policy), amps
        (the car's held rate while started, else None), reached (at its
        target) and late (charging on past the deadline)."""
        # An overriding policy holds no car
        return [
            dict(
                x,
                blockedBy=x["blockedBy"] or self.blockedBy,
                amps=None if self.blockedBy else x["amps"],
            )
            for x in self._status
        ]

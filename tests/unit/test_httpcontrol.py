"""
Unit tests for TWCManager HTTPControl module.

Tests HTTP server control interface and request handling.
"""

import io
import json
from datetime import date, datetime, timedelta

import pytest
from unittest.mock import Mock, patch

from TWCManager.Control.HTTPControl import HTTPControl
from tests.unit.live_helpers import callAPI


@pytest.fixture
def make_master():
    def make(control):
        master = Mock()
        master.config = {"config": {}}
        if control is not None:
            master.config["control"] = control
        return master

    return make


@pytest.mark.parametrize(
    "control, released, port",
    [
        ({"HTTP": {"enabled": True, "listenPort": 8080}}, False, 8080),
        ({"HTTP": {"enabled": True}}, False, 8080),
        ({"HTTP": {"enabled": True, "listenPort": 65535}}, False, 65535),
        # A string port from hand-edited config is passed through unconverted.
        ({"HTTP": {"enabled": True, "listenPort": "9000"}}, False, "9000"),
        ({"HTTP": {"enabled": False, "listenPort": 8080}}, True, 8080),
        ({"HTTP": {"enabled": True, "listenPort": 0}}, True, 0),
        ({"HTTP": {"enabled": True, "listenPort": -1}}, True, -1),
        (None, True, 8080),
    ],
    ids=[
        "enabled",
        "default_port",
        "max_port",
        "string_port",
        "disabled",
        "port_zero",
        "port_negative",
        "no_control_section",
    ],
)
def test_init_loads_or_releases_module(make_master, control, released, port):
    master = make_master(control)
    with patch("TWCManager.Control.HTTPControl.createServer") as create:
        with patch("TWCManager.Control.HTTPControl.threading.Thread"):
            HTTPControl(master)
    assert master.releaseModule.called == released
    assert create.called != released
    if not released:
        assert create.call_args[0][0] == port


def test_server_startup_failure_releases_module(make_master):
    master = make_master({"HTTP": {"enabled": True, "listenPort": 8080}})
    with patch(
        "TWCManager.Control.HTTPControl.createServer", side_effect=OSError("boom")
    ):
        HTTPControl(master)
    master.releaseModule.assert_called_once()


class TestHTTPControlPostWithoutBody:
    """A POST without a Content-Length header reads an empty body (#666)."""

    def test_post_without_content_length(self):
        from TWCManager.Control.HTTPControl import CreateHTTPHandlerClass

        master = Mock()
        handler = CreateHTTPHandlerClass(master)
        request = Mock()
        request.path = "/api/saveSettings"
        request.fields = {}
        request.headers = {}
        request.rfile.read.return_value = b""
        request.do_API_POST = lambda: handler.do_API_POST(request)

        handler.do_POST(request)

        request.rfile.read.assert_called_with(0)
        master.queue_background_task.assert_called_with({"cmd": "saveSettings"})
        request.send_response.assert_called_with(204)


def _post(master, path, body):
    # The status and the JSON a POST answers
    from TWCManager.Control.HTTPControl import CreateHTTPHandlerClass

    if not isinstance(body, bytes):
        body = json.dumps(body).encode()
    handler = object.__new__(CreateHTTPHandlerClass(master))
    handler.path, handler.headers = path, {"content-length": str(len(body))}
    handler.rfile, handler.wfile = io.BytesIO(body), io.BytesIO()
    handler.client_address = ("127.0.0.1", 0)
    handler.send_response = Mock()
    handler.send_header = handler.end_headers = Mock()
    handler.do_POST()
    answer = handler.wfile.getvalue()
    return handler.send_response.call_args[0][0], answer and json.loads(answer)


def _rules(master):
    status, _, body = callAPI(master, "/api/getChargeRules")
    assert status == 200
    return json.loads(body)["rules"]


VIN = "5YJ3E1EA1KF000001"


def _master():
    from TWCManager.TWCMaster import TWCMaster

    master = TWCMaster("AB", {"config": {"wiringMaxAmpsAllTWCs": 32}})
    master.policy = Mock()
    master.getModuleByName = lambda name: master.policy if name == "Policy" else None
    master.getChargerLoad = master.getConsumption = master.getGeneration = Mock(
        return_value=0
    )
    master.vehicleRegistry.getOrCreate(VIN, "t")
    return master


def test_the_old_api_still_sets_and_reports_a_monday_flex_schedule():
    # Monday 22:30 to 06:15 is a rule finishing on Tuesday; the old fields
    # still name the evening it opens
    master = _master()
    body = {"enabled": True, "startingMinute": 1350, "endingMinute": 375}
    body.update(monday=True, amps=16, flexStartEnabled=True)
    _post(master, "/api/setScheduledChargingSettings", body)
    keys = ("timing", "from", "to", "days", "amps", "legacy")
    assert [tuple(r[k] for k in keys) for r in _rules(master)] == [
        ("late", 1350, 375, 2, 16, True)
    ]
    # Another rule charging now, every day all day, must not show through:
    # a client setting back what it read would copy it into the schedule
    always = {"timing": "start", "from": 0, "to": 0, "days": 0x7F, "amps": 10}
    _post(master, "/api/setChargeRule", always)
    schedule = master.getStatus()["ScheduledCharging"]
    assert (schedule["enabled"], schedule["amps"]) == (True, 16)
    assert (schedule["startingMinute"], schedule["endingMinute"]) == (1350, 375)
    assert (schedule["monday"], schedule["tuesday"]) == (True, False)
    assert schedule["flexStartEnabled"] == 1
    owned = next(r for r in _rules(master) if r["legacy"])
    _post(master, "/api/setChargeRule", dict(owned, active=False))
    assert master.getStatus()["ScheduledCharging"]["enabled"] is False


def test_schedule_minutes_read_back_as_set():
    # Stored as hours, 123 / 60 * 60 is 122.99999999999999
    master = _master()
    body = {"enabled": True, "startingMinute": 123, "endingMinute": 245}
    body.update(amps=16, monday=True)
    _post(master, "/api/setScheduledChargingSettings", body)
    schedule = master.getStatus()["ScheduledCharging"]
    assert (schedule["startingMinute"], schedule["endingMinute"]) == (123, 245)


def test_set_charge_rule_replaces_only_the_rule_it_names():
    # A stale tab saving one rule must not put back the others as it saw them
    master = _master()
    a = {"timing": "late", "to": 420, "days": 1, "limit": 80}
    b = {"timing": "start", "from": 0, "to": 300, "days": 0x7F, "limit": 70}
    _, a = _post(master, "/api/setChargeRule", a)
    _, b = _post(master, "/api/setChargeRule", b)
    master.policy.applyPolicyImmediately.reset_mock()
    status, stored = _post(master, "/api/setChargeRule", dict(a, limit=90))
    assert (status, stored["id"], stored["limit"]) == (200, a["id"], 90)
    limits = {r["id"]: r["limit"] for r in _rules(master)}
    assert limits == {a["id"]: 90, b["id"]: 70}
    # Applied now, not at the next policy pass
    master.policy.applyPolicyImmediately.assert_called_once_with()


NEXT_WEEK = (date.today() + timedelta(days=7)).isoformat()
YESTERDAY = (date.today() - timedelta(days=1)).isoformat()
PAST = {"id": "past", "timing": "late", "to": 660, "date": YESTERDAY}


@pytest.mark.parametrize(
    "body, status",
    [
        ({"timing": "late", "to": 660, "date": NEXT_WEEK, "car": "UNKNOWNVIN"}, 400),
        ({"timing": "cheap", "to": 420, "days": 1}, 400),
        ({"timing": "late", "to": 420, "days": 1, "id": "nosuchid"}, 400),
        ({"timing": "late", "to": 420, "days": 1, "amps": 33}, 400),
        ({"timing": "late", "to": 660, "date": YESTERDAY}, 400),
        ({"timing": "late", "days": 1}, 400),
        (b"{", 400),
        # A charge-by from home automation: full by 11:00 next week
        ({"timing": "late", "to": 660, "date": NEXT_WEEK, "limit": 100}, 200),
        ({"timing": "late", "to": 660, "date": NEXT_WEEK, "car": VIN, "amps": 32}, 200),
        # Its window has closed, but a car may still be charging on under it
        (dict(PAST, active=False), 200),
        (dict(PAST, to=600), 400),
    ],
)
def test_set_charge_rule_answers(body, status):
    master = _master()
    master.settings["chargeRules"] = [PAST]
    before = master.chargeRequests.rules()
    answer, data = _post(master, "/api/setChargeRule", body)
    assert answer == status
    if status == 400:
        assert data["error"]
        assert master.chargeRequests.rules() == before
    else:
        assert data["date"] == body["date"]
        ids = sorted(r.id for r in master.chargeRequests.rules())
        assert ids == sorted({"past", data["id"]})


def test_delete_charge_rule_answers_204_then_404():
    master = _master()
    rule = {"timing": "late", "to": 420, "days": 1}
    _, rule = _post(master, "/api/setChargeRule", rule)
    status, _ = _post(master, "/api/deleteChargeRule", {"id": rule["id"]})
    assert (status, master.chargeRequests.rules()) == (204, [])
    assert _post(master, "/api/deleteChargeRule", {"id": rule["id"]})[0] == 404


def test_a_stored_rule_for_a_car_not_known_says_so_and_plans_nothing():
    # A sold car, or a VIN mistyped into settings.json
    master = _master()
    rule = {"id": "gone", "timing": "late", "to": 420, "days": 0x7F}
    master.settings["chargeRules"] = [dict(rule, car="5YJ3E1EA1KF000009")]
    master.chargeRequests.update(datetime.now(), None)
    assert master.chargeRequests.holds == {}
    [rule] = _rules(master)
    [status] = rule["status"]
    assert (status["vin"], status["blockedBy"]) == ("5YJ3E1EA1KF000009", "unknown car")


def test_the_schedule_page_renders_with_rules_stored_and_no_schedule_tree():
    # The pages draw from the rule list: a once rule, a per-car rule and a
    # late rule with no start hour have no place in the old schedule fields
    from http.server import BaseHTTPRequestHandler
    from TWCManager.Control.HTTPControl import CreateHTTPHandlerClass

    master = _master()
    master.version, master.lastSaveFailed = "1.4.0", False
    master.settings["webControlTheme"] = "Default"
    master.checkForUpdates = lambda: False
    for rule in (
        {"timing": "start", "from": 1320, "to": 360, "days": 0x1F, "amps": 16},
        {"timing": "late", "to": 660, "date": NEXT_WEEK, "car": VIN, "limit": 100},
        {"timing": "late", "to": 420, "days": 0x60, "active": False},
    ):
        assert _post(master, "/api/setChargeRule", rule)[0] == 200
    for path, shows in (("/schedule", "/static/js/schedule.js"), ("/", "SC @ 16A")):
        with patch.object(BaseHTTPRequestHandler, "__init__", lambda *a, **k: None):
            handler = CreateHTTPHandlerClass(master)()
        handler.path, handler.headers, handler.wfile = path, {}, io.BytesIO()
        handler.send_response = Mock()
        handler.send_header = handler.end_headers = Mock()
        handler.do_GET()
        handler.send_response.assert_called_with(200)
        assert shows in handler.wfile.getvalue().decode()

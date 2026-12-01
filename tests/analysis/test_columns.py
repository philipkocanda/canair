"""The column builders return what ``prepare_series`` of their point-form twins returns.

That equality is what lets a command move from points to columns with the same report
(``plans/2026-11-30-columnar-series.md``), so it is checked field by field on PIDs with holds,
frames of two lengths, rows out of time order, equal instants and expressions that fail.
"""

import json
import random
from datetime import datetime, timedelta

import pytest

from canair.analysis import columns
from canair.analysis.align import LoadedPid, PreparedSeries, load_signal_captures, prepare_series
from canair.analysis.corrmatrix import best_partners, correlate_matrix
from canair.analysis.cross_signal import build_bit_series, build_byte_series, build_param_series
from canair.analysis.fill import FillPolicy
from canair.analysis.signal_range import signed_reading
from canair.cli.profile_context import active

SHORT = "6181{:02X}{:02X}"  # single frame: WiCAN B0 is the PCI byte
LONG = "6181{:02X}{:02X}" + "00" * 6 + "{:02X}{:02X}"  # two frames, with a second PCI byte

PARAMS = {
    "LOW": {"expression": "B4"},
    "low": {"expression": "B5"},  # a second spelling: extract_series takes the first match
    "TAIL": {"expression": "B12 - 100"},  # past the end of a short frame, so it raises there
    "BIT": {"expression": "B4:0"},
    "NONE": {"expression": ""},
    "SIGNED": {"expression": "S5"},
}


def _payload(i: int, rng: random.Random) -> str:
    a, b = rng.randrange(256), rng.choice([0, 1, 127, 128, 200, 255])
    if i % 3:
        return LONG.format(a, b, rng.randrange(4), rng.randrange(256))
    return SHORT.format(a, b)


def _run_length_pid(tmp_path) -> LoadedPid:
    """Two sessions, one ``keep:changes`` (held rows) and one ``keep:all``, with a repeated time."""
    rng = random.Random(7)
    start = datetime(2026, 7, 22, 9, 0, 0)
    sessions = []
    for s, keep in enumerate(("changes", "all")):
        caps = []
        for i in range(30):
            at = start + timedelta(hours=s, seconds=7 * i - (7 if i == 5 else 0))  # 4 and 5 tie
            caps.append(
                {"ecu": "AAF", "pid": "2181", "payload": _payload(i, rng), "time": f"{at:%H:%M:%S}"}
            )
        sessions.append(
            {"date": "2026-07-22", "label": f"s{s}", "keep_mode": keep, "captures": caps}
        )
    (tmp_path / "2026-07-22.json").write_text(json.dumps({"sessions": sessions}))
    return load_signal_captures([("AAF", "2181")], captures_dir=tmp_path, profile=active())[
        ("AAF", "2181")
    ]


def _shuffled(lp: LoadedPid) -> LoadedPid:
    out = LoadedPid(lp.ecu, lp.pid, session_ends=lp.session_ends)
    out.captures = list(lp.captures)
    random.Random(3).shuffle(out.captures)
    return out


@pytest.fixture(scope="module")
def loaded(tmp_path_factory) -> LoadedPid:
    return _run_length_pid(tmp_path_factory.mktemp("captures"))


@pytest.fixture(params=["sorted", "shuffled"])
def pid(request, loaded) -> LoadedPid:
    return loaded if request.param == "sorted" else _shuffled(loaded)


FILLS = [None, FillPolicy(), FillPolicy(max_hold_s=5)]


def _same(got: dict[str, PreparedSeries], points: dict) -> None:
    want = {name: prepare_series(s) for name, s in points.items()}
    assert list(got) == list(want)
    for name, ps in got.items():
        assert ps.ts == want[name].ts, name
        assert list(ps.values) == want[name].values, name
        assert ps.hold_ts == want[name].hold_ts, name


@pytest.mark.parametrize("fill", FILLS)
class TestEqualToPoints:
    def test_bytes(self, pid, fill):
        for distinct in (1, 2, 4):
            got = columns.byte_columns(pid, min_distinct=distinct, fill=fill)
            _same(got, build_byte_series(pid, min_distinct=distinct, fill=fill))

    def test_bits(self, pid, fill):
        _same(columns.bit_columns(pid, fill=fill), build_bit_series(pid, fill=fill))

    def test_params(self, pid, fill):
        _same(
            columns.param_columns(pid, PARAMS, fill=fill),
            build_param_series(pid, PARAMS, fill=fill),
        )

    def test_signed(self, pid, fill):
        points = build_byte_series(pid, min_distinct=2, fill=fill)
        for name, ps in columns.byte_columns(pid, min_distinct=2, fill=fill).items():
            want = signed_reading(points[name])
            got = columns.signed_column(ps)
            if want is None:
                assert got is None
            else:
                assert got is not None
                _same({name: got}, {name: want})


def test_the_fixture_has_what_it_tests(loaded):
    lp = loaded
    clock = columns.pid_clock(lp, FillPolicy())
    assert clock.hold_ts is not None and None in clock.holds  # some rows hold, some do not
    assert len({len(fr) for fr in clock.frames}) == 2
    assert len(set(clock.ts)) < len(clock.ts)
    assert _shuffled(lp).epochs != sorted(_shuffled(lp).epochs)
    tail = columns.param_columns(lp, PARAMS)["AAF:2181:TAIL"]
    assert len(tail.ts) < len(clock.ts)  # a column over some rows only


def test_a_full_column_shares_the_clock(loaded):
    lp = loaded
    cols = columns.byte_columns(lp, min_distinct=2, fill=FillPolicy())
    full = [ps for ps in cols.values() if len(ps.ts) == len(lp.epochs)]
    assert len(full) >= 2
    assert all(ps.ts is full[0].ts and ps.hold_ts is full[0].hold_ts for ps in full)


def test_empty_pid():
    lp = LoadedPid("AAF", "2181")
    assert columns.byte_columns(lp) == {}
    assert columns.bit_columns(lp) == {}
    assert columns.param_columns(lp, PARAMS) == {}


@pytest.mark.parametrize("fill", FILLS)
def test_the_joins_agree(loaded, fill):
    """The matrix and the anchors rank the same hits from either form."""
    one = loaded
    other = _shuffled(one)
    other.ecu = "BMS"
    points: dict = {}
    cols: dict = {}
    for lp in (one, other):
        points |= build_param_series(lp, PARAMS, fill=fill) | build_byte_series(lp, fill=fill)
        cols |= columns.param_columns(lp, PARAMS, fill=fill) | columns.byte_columns(lp, fill=fill)
    kwargs = {"tol_s": 3.0, "min_r": 0.0, "min_n": 5}
    hits = correlate_matrix(points, **kwargs)
    assert hits
    assert correlate_matrix(cols, **kwargs) == hits
    prepared = {name: prepare_series(s) for name, s in points.items()}
    targets = {k: v for k, v in cols.items() if k.startswith("AAF")}
    anchors = {k: v for k, v in cols.items() if k.startswith("BMS")}
    want = best_partners(
        {k: prepared[k] for k in targets}, {k: prepared[k] for k in anchors}, 3.0, 5, top=3
    )
    assert any(want.values())
    assert best_partners(targets, anchors, 3.0, 5, top=3) == want

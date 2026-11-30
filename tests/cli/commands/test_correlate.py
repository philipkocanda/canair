"""Tests for `canair correlate` cross-ECU mirror finding (T1.3)."""

import argparse
import json

from canair.cli.commands import correlate


def _write(tmp_path, keep_mode="unique"):
    """Two co-polled PIDs where IGPM B10:7 mirrors a bit on a second PID."""
    caps = []
    for i, t in enumerate(["09:00:00", "09:00:02", "09:00:04", "09:00:06"]):
        bit = 0x80 if i % 2 else 0x00  # B10 bit7 toggles
        caps.append(
            {"ecu": "IGPM", "pid": "22BC03", "payload": f"62BC03FDEE3C73{bit:02X}0000", "time": t}
        )
        # Second PID: B05 mirrors the same bit in its bit3 (0x08).
        mirror = 0x08 if i % 2 else 0x00
        caps.append(
            {
                "ecu": "IGPM",
                "pid": "22BC05",
                "payload": f"62BC057F1120{mirror:02X}000000",
                "time": t,
            }
        )
    doc = {
        "sessions": [
            {
                "date": "2026-07-24",
                "vehicle_states": ["sleep"],
                "keep_mode": keep_mode,
                "captures": caps,
            }
        ]
    }
    (tmp_path / "2026-07-24.json").write_text(json.dumps(doc))


def _redirect_store(tmp_path, monkeypatch, specs):
    """Point `correlate`'s one store read at the fixture, and its scope discovery at ``specs``.

    `run` reads the store once and hands the rows to every loader, so redirecting that
    one read redirects them all. Left alone it would read the *active profile's* whole
    capture corpus: slow, and the assertions would then pass on real data instead of
    the fixture.
    """
    from canair.captures.store import load_all_captures

    monkeypatch.setattr(
        "canair.cli.commands.correlate.uds.load_all_captures",
        lambda **kw: load_all_captures(tmp_path, profile=kw["profile"]),
    )
    monkeypatch.setattr(
        "canair.cli.commands.correlate.uds.discover_signal_specs", lambda *a, **k: specs
    )


def _run(tmp_path, monkeypatch, argv):
    _redirect_store(tmp_path, monkeypatch, [("IGPM", "22BC03"), ("IGPM", "22BC05")])
    p = correlate.add_parser(argparse.ArgumentParser().add_subparsers())
    args = p.parse_args(["uds", *argv])
    return args.func(args)


class TestCrossMirrors:
    def test_finds_cross_pid_mirror(self, tmp_path, monkeypatch, capsys):
        _write(tmp_path)
        rc = _run(
            tmp_path, monkeypatch, ["IGPM", "--find-mirrors", "--bits", "--min-n", "3", "--json"]
        )
        assert rc == 0
        import json

        data = json.loads(capsys.readouterr().out)
        pairs = {(m["a"], m["b"]) for m in data["mirrors"]}
        assert any("22BC03:B10:7" in a and "22BC05" in b for a, b in pairs)

    def test_excludes_same_pid(self, tmp_path, monkeypatch, capsys):
        _write(tmp_path)
        _run(tmp_path, monkeypatch, ["IGPM", "--find-mirrors", "--bits", "--min-n", "3", "--json"])
        import json

        data = json.loads(capsys.readouterr().out)
        for m in data["mirrors"]:
            a_pid = m["a"].split(":")[1]
            b_pid = m["b"].split(":")[1]
            assert a_pid != b_pid  # same-PID mirrors are decode's job

    def test_no_keep_unique_banner_text_mode(self, tmp_path, monkeypatch, capsys):
        # No blanket keep:unique scope banner — only the --transform/--lag-scan
        # caveats mention it (see test_transform_caveat_*).
        _write(tmp_path)
        _run(tmp_path, monkeypatch, ["IGPM", "--min-n", "3"])
        assert "keep:unique" not in capsys.readouterr().out

    def test_keep_unique_transform_caveat(self, tmp_path, monkeypatch, capsys):
        _write(tmp_path)
        _run(tmp_path, monkeypatch, ["IGPM", "--min-n", "3", "--transform", "delta"])
        err = capsys.readouterr().err
        assert "warning: --transform delta on keep:unique data is unreliable" in err

    def test_keep_changes_banner_text_mode(self, tmp_path, monkeypatch, capsys):
        _write(tmp_path, keep_mode="changes")
        _run(tmp_path, monkeypatch, ["IGPM", "--min-n", "3"])
        captured = capsys.readouterr()
        assert "note: scope includes keep:changes" in captured.err
        assert "keep:unique" not in captured.out + captured.err


def _write_ramp(tmp_path):
    """One PID whose B10 ramps over four timed captures (≥4 distinct → byte series)."""
    caps = []
    for i, t in enumerate(["09:00:00", "09:00:02", "09:00:04", "09:00:06"]):
        v = 10 + i * 20  # 10,30,50,70
        caps.append(
            {"ecu": "IGPM", "pid": "22BC03", "payload": f"62BC03FDEE3C73{v:02X}0000", "time": t}
        )
    doc = {"sessions": [{"date": "2026-07-24", "vehicle_states": ["ready"], "captures": caps}]}
    (tmp_path / "2026-07-24.json").write_text(json.dumps(doc))


class TestAgainstFile:
    def test_external_reference_ranks_byte(self, tmp_path, monkeypatch, capsys):
        _write_ramp(tmp_path)
        csv = tmp_path / "meter.csv"
        csv.write_text(
            "timestamp,value\n"
            "2026-07-24 09:00:00,1.0\n"
            "2026-07-24 09:00:02,3.0\n"
            "2026-07-24 09:00:04,5.0\n"
            "2026-07-24 09:00:06,7.0\n"
        )
        monkeypatch.setattr(
            "canair.cli.commands.correlate.uds.discover_signal_specs",
            lambda *a, **k: [("IGPM", "22BC03")],
        )
        rc = _run(
            tmp_path,
            monkeypatch,
            [
                "IGPM",
                "--against-file",
                str(csv),
                "--bytes",
                "--min-n",
                "3",
                "--min-r",
                "0.5",
                "--json",
            ],
        )
        assert rc == 0
        import json

        data = json.loads(capsys.readouterr().out)
        assert data["reference"] == "meter.csv"
        assert any("B10" in h["signal"] for h in data["hits"])

    def test_against_and_against_file_mutually_exclusive(self, tmp_path, monkeypatch, capsys):
        _write_ramp(tmp_path)
        csv = tmp_path / "meter.csv"
        csv.write_text("2026-07-24 09:00:00,1.0\n")
        rc = _run(
            tmp_path,
            monkeypatch,
            ["--against", "IGPM:22BC03:B10", "--against-file", str(csv)],
        )
        assert rc == 2
        assert "mutually exclusive" in capsys.readouterr().err


class TestControl:
    def _write_confounded(self, tmp_path):
        # B4 == confounder Z; B9 == independent component W. Reference X = Z + W.
        z = [0, 1, 2, 3, 4, 5, 6, 7]
        w = [0, 3, 1, 4, 2, 5, 3, 6]
        caps = [
            {
                "ecu": "OBC",
                "pid": "2101",
                "payload": f"6101{z[i]:02X}000000{w[i]:02X}00",
                "time": f"09:00:0{i}",
            }
            for i in range(8)
        ]
        (tmp_path / "2026-07-24.json").write_text(
            json.dumps({"sessions": [{"date": "2026-07-24", "captures": caps}]})
        )
        x = tmp_path / "ref.csv"
        x.write_text("".join(f"2026-07-24 09:00:0{i},{z[i] + w[i]}\n" for i in range(8)))
        zc = tmp_path / "ctrl.csv"
        zc.write_text("".join(f"2026-07-24 09:00:0{i},{z[i]}\n" for i in range(8)))
        return x, zc

    def _run_obc(self, tmp_path, monkeypatch, argv):
        _redirect_store(tmp_path, monkeypatch, [("OBC", "2101")])
        p = correlate.add_parser(argparse.ArgumentParser().add_subparsers())
        args = p.parse_args(["uds", *argv])
        return args.func(args)

    def test_control_removes_the_confounder(self, tmp_path, monkeypatch, capsys):
        import json

        x, zc = self._write_confounded(tmp_path)

        def signals(argv):
            rc = self._run_obc(tmp_path, monkeypatch, argv)
            assert rc == 0
            return {h["signal"] for h in json.loads(capsys.readouterr().out)["hits"]}

        # Without control the confounder byte B4 shows up against the reference.
        plain = signals(
            ["--against-file", str(x), "--bytes", "--min-n", "4", "--min-r", "0.5", "--json"]
        )
        assert "OBC:2101:B4" in plain

        # Controlling for Z drops B4 (it *is* Z) while keeping the independent B9.
        controlled = signals(
            [
                "--against-file",
                str(x),
                "--control-file",
                str(zc),
                "--bytes",
                "--min-n",
                "4",
                "--min-r",
                "0.3",
                "--json",
            ]
        )
        assert "OBC:2101:B4" not in controlled
        assert "OBC:2101:B9" in controlled

    def test_control_rejects_categorical_method(self, tmp_path, monkeypatch, capsys):
        x, zc = self._write_confounded(tmp_path)
        rc = self._run_obc(
            tmp_path,
            monkeypatch,
            [
                "--against-file",
                str(x),
                "--control-file",
                str(zc),
                "--bytes",
                "--min-n",
                "4",
                "--method",
                "cramers_v",
            ],
        )
        assert rc == 2
        assert "undefined for a categorical" in capsys.readouterr().err


def _write_offset_mirror(tmp_path):
    """Two co-polled PIDs where one PID's byte is another's, offset by +100.

    The measured shape the exact-equality detector missed: ``AAF:2181:B19 - 100``
    is the OBC's temperature.
    """
    caps = []
    for i in range(20):
        t = f"09:00:{i * 2:02d}"
        v = 40 + i
        caps.append(
            {"ecu": "IGPM", "pid": "22BC03", "payload": f"62BC03FDEE3C73{v:02X}0000", "time": t}
        )
        caps.append(
            {
                "ecu": "IGPM",
                "pid": "22BC05",
                "payload": f"62BC057F1120{v + 100:02X}000000",
                "time": t,
            }
        )
    doc = {
        "sessions": [
            {"date": "2026-07-24", "keep_mode": "changes", "captures": caps},
        ]
    }
    (tmp_path / "2026-07-24.json").write_text(json.dumps(doc))


class TestMirrorTolerance:
    def _mirrors(self, tmp_path, monkeypatch, capsys, extra=()):
        rc = _run(
            tmp_path, monkeypatch, ["IGPM", "--find-mirrors", "--min-n", "5", "--json", *extra]
        )
        assert rc == 0
        return json.loads(capsys.readouterr().out)["mirrors"]

    def test_offset_mirror_needs_allow_offset(self, tmp_path, monkeypatch, capsys):
        _write_offset_mirror(tmp_path)
        assert self._mirrors(tmp_path, monkeypatch, capsys) == []
        hits = self._mirrors(tmp_path, monkeypatch, capsys, extra=["--allow-offset"])
        assert any(abs(h["offset"]) == 100 for h in hits)

    def test_near_mirror_reported_and_its_fraction_shown(self, tmp_path, monkeypatch, capsys):
        """One disagreeing row (poll skew) must not disqualify an obvious mirror."""
        caps = []
        for i in range(20):
            t = f"09:00:{i * 2:02d}"
            v = 40 + i
            w = v + 1 if i == 7 else v  # a single ±1 disagreement
            caps.append(
                {"ecu": "IGPM", "pid": "22BC03", "payload": f"62BC03FDEE3C73{v:02X}0000", "time": t}
            )
            caps.append(
                {
                    "ecu": "IGPM",
                    "pid": "22BC05",
                    "payload": f"62BC057F1120{w:02X}000000",
                    "time": t,
                }
            )
        (tmp_path / "2026-07-24.json").write_text(
            json.dumps({"sessions": [{"date": "2026-07-24", "captures": caps}]})
        )
        hits = self._mirrors(tmp_path, monkeypatch, capsys)
        near = [h for h in hits if h["n_match"] < h["n"]]
        assert near and near[0]["fraction"] < 1.0

    def test_unanimity_can_still_be_demanded(self, tmp_path, monkeypatch, capsys):
        _write_offset_mirror(tmp_path)
        hits = self._mirrors(
            tmp_path, monkeypatch, capsys, extra=["--allow-offset", "--mirror-match", "1"]
        )
        assert all(h["fraction"] == 1.0 for h in hits)

    def test_text_header_names_what_was_accepted(self, tmp_path, monkeypatch, capsys):
        _write_offset_mirror(tmp_path)
        _run(tmp_path, monkeypatch, ["IGPM", "--find-mirrors", "--min-n", "5", "--allow-offset"])
        out = capsys.readouterr().out
        assert "offset/scale" in out and "≥90%" in out


class TestWeakCorrelationHint:
    """The data-derived retry hint for an empty --min-r result (Part D)."""

    def test_names_the_strongest_subthreshold_and_a_reachable_min_r(self):
        from canair.cli.commands.correlate.render import weak_correlation_hint

        hint = weak_correlation_hint(-0.573, "A ~ B", min_r=0.6)
        assert hint is not None
        assert "A ~ B" in hint
        assert "0.573" in hint  # the achieved |r|
        # Suggested floor is rounded DOWN so re-running actually includes the hit.
        assert "--min-r 0.57" in hint

    def test_none_when_nothing_below(self):
        from canair.cli.commands.correlate.render import weak_correlation_hint

        assert weak_correlation_hint(None, None, min_r=0.6) is None
        assert weak_correlation_hint(0.0, None, min_r=0.6) is None


class TestOneRead:
    """Every loader of one `correlate` run draws on the same rows, so the store is read once."""

    def _count_reads(self, tmp_path, monkeypatch):
        from canair.captures import io as capture_io

        parsed = []
        real = capture_io.load_sessions

        def counting(path, *a, **k):
            parsed.append(path)
            return real(path, *a, **k)

        monkeypatch.setattr(capture_io, "load_sessions", counting)
        return parsed

    def test_a_ranking_run_parses_each_file_once(self, tmp_path, monkeypatch, capsys):
        _write(tmp_path)
        parsed = self._count_reads(tmp_path, monkeypatch)
        _run(tmp_path, monkeypatch, ["IGPM", "--bytes", "--min-n", "3", "--json"])
        assert len(parsed) == 1

    def test_a_reference_run_parses_each_file_once(self, tmp_path, monkeypatch, capsys):
        _write(tmp_path)
        parsed = self._count_reads(tmp_path, monkeypatch)
        _run(
            tmp_path,
            monkeypatch,
            ["IGPM", "--against", "IGPM:22BC03:B10", "--bytes", "--min-n", "3", "--json"],
        )
        assert len(parsed) == 1

    def test_the_mirror_view_parses_each_file_once(self, tmp_path, monkeypatch, capsys):
        _write(tmp_path)
        parsed = self._count_reads(tmp_path, monkeypatch)
        _run(tmp_path, monkeypatch, ["IGPM", "--find-mirrors", "--bits", "--min-n", "3", "--json"])
        assert len(parsed) == 1

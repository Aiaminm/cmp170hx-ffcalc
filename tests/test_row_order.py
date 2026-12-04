"""The order snapshot row keys land in -- and everything that still reads them.

Snapshots are serialized with ``sort_keys=True`` (one canonical shape, which is
also what ``atomic_write_json``'s read-back check compares the re-parsed file
against), and that sorts string keys as strings. Plain decimal row keys
therefore came out of a full 512-row snapshot as ``"100", "101", ... "199",
"2", "200"``: somebody going through the file to check a burn plan against the
rows it names was reading the card in an order no card is in. Writing the keys
at fixed width (``"000"`` to ``"511"``) makes the lexical order the row order,
and that is the only thing the writer changed -- so what has to be held to now
is that the text on disk really is in row order, and that every file written
before this -- unpadded keys, int values, a snapshot half rewritten into the new
shape -- still loads, still analyzes, and still refuses a key that cannot be a
physical row.

The order is asserted against the raw text (``disk_row_keys``), never through
``load_dump``: that returns an int-keyed dict, where the order the file was
written in no longer exists to be looked at.
"""
import io
import json
import os
import re
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                ".."))

from ffcalc import burntool, cli, ffmacro, ffrecord, ffrows, hardrows, ingest
from ffcalc import dump as snapshot
from ffcalc.analyze import analyze
from ffcalc.dump import BadSnapshot, load_dump
from ffcalc.generate import plan
from ffcalc.optionmap import PHYS_ROW_MAX, PHYS_ROW_MIN
from ffcalc.simulate import simulate

from test_burnops import BurnBar
from test_ffcalc import ALLLOG, SAMPLE, UUIDS, quiet, write_rows_file

# Row numbers of every key width the array has, chosen for the pairs the old
# file order got wrong: "100" ... "199" before "2", "11" after "100".
SPOT = [0, 2, 11, 42, 100, 199, 200, 222, 487, 508, 511]

# atomic_write_json indents by two spaces, so inside a snapshot the row map is
# the only place a digits-only key sits at four spaces. Matching the text is
# what keeps this a statement about the file rather than about a dict.
KEY_LINE = re.compile(r'^ {4}"([0-9]+)":', re.M)


def snapshot_text(path):
    """A snapshot's whole text, decoded -- for saying a refused write left the
    file exactly as it was."""
    with io.open(path, encoding="utf-8") as f:
        return f.read()


def disk_row_keys(path):
    """The row keys of a snapshot, in the order the file's own bytes have them."""
    return KEY_LINE.findall(snapshot_text(path))


def record(row):
    """A legal FF record to stand in row `row`: which chain and block it names
    is beside the point here, only that it is a real record and that two rows
    never hold the same value."""
    return ffrecord.encode(1, row % 8, row | 1)


def noop(_seconds):
    pass


def zero_clock():
    return 0.0


class OrderAssertions(unittest.TestCase):
    """Shared: assert a file's keys are the rows, in order, and fixed width."""

    def assert_disk_order(self, path, rows, why=""):
        keys = disk_row_keys(path)
        self.assertEqual(keys, [snapshot.row_key(r) for r in sorted(rows)],
                         "%s: the file does not list its rows in row order" % why)
        # The two halves of the claim: the order in the text is the numeric
        # order (above) and it is also what a string sort produces (here),
        # which together is what fixed-width keys buy.
        self.assertEqual(keys, sorted(keys),
                         "%s: the keys are not even in the order json.dumps "
                         "sorts them into, so they are not fixed width" % why)
        for key in keys:
            self.assertEqual(len(key), snapshot.ROW_KEY_WIDTH,
                             "%s: key %r is not %d wide"
                             % (why, key, snapshot.ROW_KEY_WIDTH))
        self.assertEqual(len(keys), len(rows), "%s: rows went missing" % why)


class TestOnDiskKeyOrder(OrderAssertions):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ffcalc-order-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _card(self, rows, name="card.json"):
        """Write a snapshot the way every writer here writes one: the codec,
        then the atomic save."""
        path = os.path.join(self.tmp, name)
        snapshot.atomic_write_json(
            path, snapshot.to_json_form({"sku": "8gb", "option_words": {},
                                         "ff_rows": rows}, path))
        return path

    def test_row_keys_are_the_array_width_in_decimal(self):
        """The width is derived from the bound the reader enforces, so the two
        cannot drift: a key the reader accepts is a key that sorts in place."""
        self.assertEqual(snapshot.ROW_KEY_WIDTH, len(str(PHYS_ROW_MAX)))
        self.assertEqual(snapshot.row_key(PHYS_ROW_MIN), "000")
        self.assertEqual(snapshot.row_key(2), "002")
        self.assertEqual(snapshot.row_key(PHYS_ROW_MAX), "511")

    def test_a_written_snapshot_lists_its_rows_in_row_order(self):
        """One row of every key width, read back out of the text: the order the
        file has is the order the card has."""
        rows = dict((r, record(r)) for r in SPOT)
        self.assert_disk_order(self._card(rows), rows, "spot rows")

    def test_the_order_that_file_used_to_have(self):
        """The bug, spelled out on the same row set: unpadded keys sort with row
        2 behind row 199 and row 11 behind row 100. The last two lines are the
        control -- three-digit keys were never in the wrong place, which is why
        a snapshot of nothing but FF rows never showed the bug."""
        unpadded = sorted("%d" % r for r in SPOT)
        self.assertLess(unpadded.index("199"), unpadded.index("2"), unpadded)
        self.assertLess(unpadded.index("100"), unpadded.index("11"), unpadded)
        self.assertLess(unpadded.index("487"), unpadded.index("508"), unpadded)
        self.assertLess(unpadded.index("508"), unpadded.index("511"), unpadded)

    def test_a_full_array_comes_out_row_by_row(self):
        """A capture writes all 512 keys; that file is what a person checks a
        plan against, so all 512 have to be in place."""
        rows = dict((r, record(r)) for r in range(PHYS_ROW_MAX + 1))
        self.assert_disk_order(self._card(rows), rows, "full array")


class TestRoundTrip(OrderAssertions):
    """Padding a key may not move a row: what goes in is what comes back."""

    FORMS = [("capture", lambda v: "0x%08x" % v),      # capture.py
             ("probe", lambda v: v),                   # ffprobe.ko / ingest
             ("mixed", lambda v: "0x00000000" if v == 0 else v)]

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ffcalc-rt-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_every_value_shape_survives_write_and_read(self):
        expected = dict((r, record(r)) for r in SPOT)
        expected[PHYS_ROW_MAX] = 0
        for name, fmt in self.FORMS:
            rows = dict((snapshot.row_key(r), fmt(v))
                        for r, v in sorted(expected.items()))
            path = os.path.join(self.tmp, "card-%s.json" % name)
            with open(path, "w") as f:
                json.dump({"sku": "8gb", "ff_rows": rows}, f)
            self.assertEqual(load_dump(path)["ff_rows"], expected, name)
            # and through the codec, which is what every writer calls
            saved = snapshot.atomic_write_json(
                path, snapshot.to_json_form({"sku": "8gb", "ff_rows": rows},
                                            path))
            self.assertEqual(load_dump(saved)["ff_rows"], expected, name)
            self.assert_disk_order(saved, expected, name)

    def test_the_codec_rewrites_any_key_shape_to_the_canonical_one(self):
        """Rows hand-written with hex keys and no padding are the same rows:
        after one save the file is in the shape this module promises."""
        rows = {"0xde": "0x00000141", "223": 0x60000181, "010": 0}
        path = os.path.join(self.tmp, "hand-made.json")
        with open(path, "w") as f:
            json.dump({"sku": "8gb", "ff_rows": rows}, f, indent=2,
                      sort_keys=True)
        before = load_dump(path)["ff_rows"]
        self.assertEqual(before, {222: 0x00000141, 223: 0x60000181, 10: 0})
        snapshot.atomic_write_json(path, snapshot.to_json_form(
            {"sku": "8gb", "ff_rows": before}, path))
        self.assertEqual(disk_row_keys(path), ["010", "222", "223"])
        self.assertEqual(load_dump(path)["ff_rows"], before)


class TestReadsWhatWasAlreadyWritten(OrderAssertions):
    """Nothing that is already on disk may have to be re-captured."""

    def setUp(self):
        self.base = load_dump(SAMPLE)
        self.tmp = tempfile.mkdtemp(prefix="ffcalc-legacy-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _whole_array(self, key, value=str):
        """The sample's FF rows, every other row blank -- the shape `capture`
        writes, with `key(row)` deciding how a row number is spelled."""
        rows = dict((key(r), value(v)) for r, v in self.base["ff_rows"].items())
        for row in range(PHYS_ROW_MAX + 1):
            rows.setdefault(key(row), value(0))
        return rows

    def _card(self, rows, name="legacy.json", **extra):
        """A snapshot as released ffcalc wrote it: ``indent=2, sort_keys=True``,
        the keys in whatever order that leaves them in."""
        path = os.path.join(self.tmp, name)
        body = {"sku": "8gb", "ff_rows": rows,
                "option_words": dict((k, "0x%x" % v)
                                     for k, v in self.base["option_words"].items())}
        body.update(extra)
        with open(path, "w") as f:
            json.dump(body, f, indent=2, sort_keys=True)
        return path

    def test_the_vendored_sample_is_already_in_the_new_shape(self):
        """266 FF rows are rows 222-487: three digits every one of them, so the
        sample reads the same before and after this change -- which is also why
        no committed snapshot had to be rewritten with the fix."""
        keys = disk_row_keys(SAMPLE)
        self.assertEqual(len(keys), 266)
        self.assertEqual(keys, sorted(keys))
        self.assertEqual(keys, [snapshot.row_key(int(k, 10)) for k in keys])
        rep = analyze(load_dump(SAMPLE))
        self.assertEqual(rep["fb_gib"], 80)
        self.assertEqual(rep["sm_count"], 112)

    def test_an_unpadded_snapshot_still_loads_and_still_plans(self):
        """Every snapshot in cards/ predates the padding, and both value shapes
        were written by released tools. They are believed exactly."""
        rows = self._whole_array(lambda r: "%d" % r)
        expected = dict(self.base["ff_rows"])
        for row in range(PHYS_ROW_MAX + 1):
            expected.setdefault(row, 0)
        card = self._card(rows)
        self.assertEqual(load_dump(card)["ff_rows"], expected)
        rc, out = quiet(["report", card])
        self.assertEqual(rc, 0, out)
        self._plan_and_simulate(card)

    def test_a_snapshot_half_rewritten_into_the_new_shape_loads(self):
        """A mergeff interrupted halfway, or a hand edit: padded and unpadded
        keys in one object, plus a hex key, are still one row map."""
        rows = {}
        for row, value in sorted(self.base["ff_rows"].items()):
            key = snapshot.row_key(row) if row % 2 else "%d" % row
            rows[key] = "0x%08x" % value
        rows["0x1a"] = "0x00000000"             # row 26, spelled in hex
        expected = dict(self.base["ff_rows"])
        expected[26] = 0
        card = self._card(rows, "half-rewritten.json")
        self.assertEqual(load_dump(card)["ff_rows"], expected)
        self.assertEqual(quiet(["report", card])[0], 0)

    def test_mergeff_rewrites_a_legacy_file_padded_and_in_order(self):
        """The way an existing snapshot gets into the new shape is the next
        mergeff, with no re-capture and nothing else in the file disturbed."""
        rows = self._whole_array(lambda r: "%d" % r, lambda v: "%d" % v)
        card = self._card(rows, "legacy-int-values.json",
                          uuid=self.base.get("uuid"),
                          fingerprint="f" * 16)
        # Before: not a row order in the file. The first key is the one a string
        # sort puts first, row 2 sits behind row 199, and no key is padded.
        legacy = disk_row_keys(card)
        self.assertEqual(legacy, sorted(legacy))
        self.assertEqual(legacy[0], "0")
        self.assertLess(legacy.index("199"), legacy.index("2"), legacy)
        self.assertLess(legacy.index("100"), legacy.index("11"), legacy)
        rows_file = write_rows_file(self.base,
                                    os.path.join(self.tmp, "ffrows.txt"))
        rc, out = quiet(["mergeff", card, rows_file])
        self.assertEqual(rc, 0, out)
        expected = dict((r, v) for r, v in self.base["ff_rows"].items()
                        if ffrows.FF_ROW_MIN <= r <= ffrows.FF_ROW_MAX)
        for row in range(PHYS_ROW_MAX + 1):
            expected.setdefault(row, 0)
        back = load_dump(card)["ff_rows"]
        self.assertEqual(dict((r, back[r]) for r in expected), expected)
        self.assert_disk_order(card, expected, "merged legacy snapshot")
        # The other fields are carried through, not re-written from scratch.
        with open(card) as f:
            self.assertEqual(json.load(f)["option_words"]["fbp_defective"],
                             "0x840")
        # Idempotent: the file mergeff wrote is one mergeff writes again as-is.
        before = snapshot_text(card)
        self.assertEqual(quiet(["mergeff", card, rows_file])[0], 0)
        self.assertEqual(snapshot_text(card), before)
        self._plan_and_simulate(card)

    def _plan_and_simulate(self, card):
        dump = load_dump(card)
        obj = plan(dump)
        self.assertEqual(simulate(dump, obj)["errors"], [])
        plan_path = os.path.join(self.tmp, "plan.json")
        snapshot.atomic_write_json(plan_path, obj)
        rc, out = quiet(["sim", card, plan_path])
        self.assertEqual(rc, 0, out)


class TestRowsFileGrammar(unittest.TestCase):
    def test_a_row_list_copied_out_of_a_snapshot_names_the_same_rows(self):
        """`mergeff` takes the same grammar as the keys it was read from, so a
        list copied out of a padded snapshot -- keys and all -- means row 10,
        not octal 8 and not a refusal (int("010", 0) is a ValueError)."""
        self.assertEqual(ffrows.parse_rows("010 0x0fe805c1\n002 0\n"),
                         {10: 0x0fe805c1, 2: 0})
        # hex keeps meaning hex, padding or not
        self.assertEqual(ffrows.parse_rows("0x0de 0\n"), {222: 0})

    def test_a_padded_rows_file_merges_into_a_snapshot(self):
        tmp = tempfile.mkdtemp(prefix="ffcalc-rowsfile-")
        self.addCleanup(shutil.rmtree, tmp, True)
        card = os.path.join(tmp, "card.json")
        snapshot.atomic_write_json(
            card, snapshot.to_json_form({"sku": "8gb", "ff_rows": {}}, card))
        listed = os.path.join(tmp, "padded.txt")
        with open(listed, "w") as f:
            for row in range(ffrows.FF_ROW_MIN, ffrows.FF_ROW_MAX + 1):
                f.write("%s 0\n" % snapshot.row_key(row))
        rc, out = quiet(["mergeff", card, listed])
        self.assertEqual(rc, 0, out)
        self.assertEqual(disk_row_keys(card),
                         [snapshot.row_key(r) for r in
                          range(ffrows.FF_ROW_MIN, ffrows.FF_ROW_MAX + 1)])


class TestBadKeysAreStillRefused(unittest.TestCase):
    """Padding widened what is accepted as a row key (a leading zero is now
    decimal, which is what a key this module writes looks like); it did not
    widen what is believed. Anything that cannot be one physical row is still
    refused, out loud (``FAIL:``, rc 2) and with the file untouched -- and the
    bases ``int(text, 0)`` took by accident (``0b10``, ``0o10``) are refused
    now, because a number in a snapshot says which base it is in."""

    INVALID = [
        ("not a number", "1a"),
        ("no key at all", ""),
        ("negative", "-1"),
        ("past the array", "512"),
        ("way past the array", "999"),
        ("a base this format does not have", "0b10"),
        ("digits and a letter", "0f"),
        ("a space inside", "1 0"),
    ]

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ffcalc-badkey-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.rows_file = os.path.join(self.tmp, "rows.txt")
        with open(self.rows_file, "w") as f:
            f.write("222 0\n223 0\n")

    def _card(self, rows, name="bad.json"):
        path = os.path.join(self.tmp, name)
        with open(path, "w") as f:
            json.dump({"sku": "8gb", "ff_rows": rows}, f, indent=2,
                      sort_keys=True)
        return path

    def test_a_key_that_is_not_a_row_is_refused_by_every_reader(self):
        for why, key in self.INVALID:
            card = self._card({key: "0x00000000"})
            with self.assertRaises(BadSnapshot) as cm:
                load_dump(card)
            self.assertIn(repr(key), str(cm.exception), why)
            before = snapshot_text(card)
            for cmd in (["report", card],
                        ["mergeff", card, self.rows_file]):
                rc, out = quiet(cmd)
                self.assertEqual(rc, 2, (why, cmd[0], out))
                self.assertIn("FAIL:", out, (why, cmd[0]))
                self.assertNotIn("Traceback", out, (why, cmd[0]))
            self.assertEqual(snapshot_text(card), before,
                             "%s: a refused read must not touch the file" % why)

    def test_burntool_refuses_it_without_touching_the_card(self):
        """The snapshot is what burntool re-reads every planned row against
        before an irreversible burn; a key it cannot place is a REFUSED line,
        not a traceback in front of a live card."""
        card = self._card({"1a": 0}, "burntool-bad.json")
        plan_path = os.path.join(self.tmp, "plan.json")
        with open(plan_path, "w") as f:
            json.dump({"uuid": "GPU-x", "targets": {}, "warnings": [],
                       "burn": [{"row": 315, "record": "0x420004c1",
                                 "chain": 1, "block": 19, "old": "0x4290",
                                 "new": "0x4200", "fields": ["fbp_disable"]}]}, f)
        bar = BurnBar(rows={315: 0})
        logs = []
        rc = burntool.cmd_burn(bar.rd, bar.wr, plan_path, card, sleep=noop,
                               clock=zero_clock, log=logs.append)
        self.assertEqual(rc, 1, logs)
        self.assertTrue(any("REFUSED" in line for line in logs), logs)
        self.assertEqual(bar.programs, [])

    def test_one_row_spelled_two_ways_is_still_one_row(self):
        """Padding must not let one row appear twice: the same value under two
        spellings is the same row, a different value under two spellings is a
        contradiction, and neither is decided by which entry came last."""
        same = self._card({"010": "0x00000001", "10": 1}, "same.json")
        self.assertEqual(load_dump(same)["ff_rows"], {10: 1})
        clash = self._card({"010": "0x00000001", "10": 2}, "clash.json")
        with self.assertRaises(BadSnapshot) as cm:
            load_dump(clash)
        self.assertIn("row 10 listed twice", str(cm.exception))
        rc, out = quiet(["report", clash])
        self.assertEqual(rc, 2, out)
        self.assertIn("FAIL:", out)


class TestWholeChainOnOneSnapshot(OrderAssertions):
    """Every command that reads or writes a snapshot, over one snapshot in the
    new shape: the file that lands is in row order and every reader still
    agrees about what it says."""

    FBP_DEFECTIVE = 0x840

    @classmethod
    def setUpClass(cls):
        """The probe log `scripts/ffscan.sh` collected, grouped the way
        ingest groups it, so `scan` has a collected dir to read."""
        cls.bybar = {}
        with io.open(ALLLOG, encoding="utf-8") as f:
            for line in f.read().splitlines():
                m = ingest.LINE.search(line)
                if m:
                    bar = int(m.group(2), 16) & 0xff000000
                    cls.bybar.setdefault(bar, []).append(line)

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ffcalc-chain-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        base = load_dump(SAMPLE)
        self.words = dict(base["option_words"])
        rows = {}
        # A factory array that carries fbp_defective where the table says it
        # lives (the layout test_hardrows.card() plants), so `defmap` and the
        # hard-ceiling arithmetic have something to read.
        for word in range(hardrows.LOGICAL_WORDS):
            rows[2 * word] = ((self.FBP_DEFECTIVE << 16) if word == 13
                              else 0)
            rows[2 * word + 1] = rows[2 * word]
        rows.update(base["ff_rows"])
        for row in range(PHYS_ROW_MAX + 1):
            rows.setdefault(row, 0)
        self.rows = rows
        self.card = os.path.join(self.tmp, "card.json")
        snapshot.atomic_write_json(
            self.card, snapshot.to_json_form(
                {"sku": "8gb", "uuid": "GPU-row-order",
                 "fingerprint": "roworder00000000", "ff_rows": rows,
                 "option_words": self.words}, self.card))
        self.rows_file = write_rows_file(
            {"ff_rows": dict((r, v) for r, v in rows.items()
                             if ffrows.FF_ROW_MIN <= r <= ffrows.FF_ROW_MAX)},
            os.path.join(self.tmp, "ffrows.txt"))
        self.plan = os.path.join(self.tmp, "plan.json")
        rc, out = quiet(["gen", self.card, "-o", self.plan])
        self.assertEqual(rc, 0, out)

    def test_the_starting_snapshot_is_written_in_row_order(self):
        self.assert_disk_order(self.card, self.rows, "fixture")

    def test_report_gen_sim(self):
        rc, out = quiet(["report", self.card])
        self.assertEqual(rc, 0, out)
        # the report reads the coverage straight out of the row map
        self.assertIn("free (rows %d-%d)" % (ffrows.FF_ROW_MIN,
                                             ffrows.FF_ROW_MAX), out)
        rc, out = quiet(["sim", self.card, self.plan])
        self.assertEqual(rc, 0, out)
        self.assertIn("SIMULATION OK", out)
        self.assert_disk_order(self.card, self.rows, "after report and sim")

    def test_mergeff_leaves_the_file_in_row_order(self):
        rc, out = quiet(["mergeff", self.card, self.rows_file])
        self.assertEqual(rc, 0, out)
        self.assert_disk_order(self.card, self.rows, "after mergeff")

    def test_verify_matches_the_card_the_plan_came_from(self):
        rc, out = quiet(["verify", self.plan, "--dump", self.card])
        self.assertEqual(rc, 0, out)
        self.assertIn("OK: plan", out)

    def test_defmap_reads_the_factory_rows(self):
        rc, out = quiet(["defmap", self.card])
        self.assertEqual(rc, 0, out)
        self.assertIn("hard rows = factory rows 0-%d" % hardrows.FACTORY_ROW_MAX,
                      out)
        self.assertNotIn("no factory rows", out)

    def test_scan_writes_its_snapshots_in_row_order(self):
        """`scan` is the command that creates a snapshot from a capture, so the
        order has to be the writer's, not something mergeff fixes up later."""
        collected = os.path.join(self.tmp, "collected")
        os.makedirs(collected)
        lines = ["FFPROBE ffrow.%d 08200008 %08x" % (r, self.rows.get(r, 0))
                 for r in range(PHYS_ROW_MAX + 1)]
        with open(os.path.join(collected, "bar0map.tsv"), "w") as f:
            for bar, (bdf, _uuid) in sorted(UUIDS.items()):
                f.write("%s\t0x%08x\t%s\n" % (bdf, bar, _uuid))
                with open(os.path.join(collected,
                                       "probe_%s.txt"
                                       % ingest.sanitize(bdf)), "w") as lf:
                    lf.write("\n".join(self.bybar[bar] + lines))
        out = os.path.join(self.tmp, "scanned")
        rc, text = quiet(["scan", "--dir", collected,
                          "--outdir", os.path.join(out, "cards"),
                          "--plans", os.path.join(out, "plans")])
        self.assertEqual(rc, 0, text)
        for _bdf, uuid in UUIDS.values():
            saved = os.path.join(out, "cards", uuid[4:] + ".json")
            self.assertEqual(disk_row_keys(saved),
                             [snapshot.row_key(r)
                              for r in range(PHYS_ROW_MAX + 1)], uuid)
            self.assertEqual(load_dump(saved)["ff_rows"], self.rows, uuid)

    def test_the_rows_argument_reads_rows_the_way_the_snapshot_does(self):
        """`--rows` is where a number read off the snapshot comes back into the
        tool, so it has to mean the same thing there -- and a typo there is a
        REFUSED line, not a ValueError in front of a live card."""
        self.assertEqual(burntool.wanted_rows("002,0x13b"), {2, 315})
        with io.open(self.plan, encoding="utf-8") as f:
            first = json.load(f)["burn"][0]
        bar = BurnBar(rows=dict(load_dump(self.card)["ff_rows"]))
        bar.reg[ffmacro.SBFE_SHADOW] = 0
        bar.reg[ffmacro.WDATA_WR_SECURE] = 0
        logs = []
        rc = burntool.cmd_burn(bar.rd, bar.wr, self.plan, self.card,
                               rows=snapshot.row_key(first["row"]), sleep=noop,
                               clock=zero_clock, log=logs.append,
                               # This snapshot predates the RECONFIG readout, which
                               # is on its own a reason to refuse the burn (see
                               # `test_burntool_checks_the_plan_against_it_offline`);
                               # here the question is only how `--rows` parses.
                               allow_incomplete=True)
        self.assertEqual(rc, 0, logs)
        self.assertEqual(bar.programs,
                         [(first["row"], int(first["record"], 0))], logs)
        bar = BurnBar(rows=dict(load_dump(self.card)["ff_rows"]))
        logs = []
        rc = burntool.cmd_burn(bar.rd, bar.wr, self.plan, self.card, rows="1a",
                               sleep=noop, clock=zero_clock, log=logs.append)
        self.assertEqual(rc, 1, logs)
        self.assertTrue(any("REFUSED" in line for line in logs), logs)
        self.assertEqual(bar.programs, [])

    def test_set_takes_numbers_the_same_way(self):
        """`--set` is the other place a number comes back in from the console, and
        it used to be `int(v, 0)`: the `0840` someone pasted off a dump was an
        uncaught ValueError in front of a plan, and `0b100` was accepted as if a
        register table had ever spelled a word that way."""
        self.assertEqual(cli._parse_sets(["fbp_disable=0x852"]),
                         {"fbp_disable": 0x852})
        self.assertEqual(cli._parse_sets(["fbp_disable=0852"]),
                         {"fbp_disable": 852})
        for bad in ("0b100", "1_0", "0x1g", "", "0o7"):
            with self.assertRaises(BadSnapshot) as caught:
                cli._parse_sets(["fbp_disable=%s" % bad])
            self.assertIn("--set fbp_disable", str(caught.exception))
        rc, out = quiet(["gen", SAMPLE, "-o", os.devnull,
                         "--set", "fbp_disable=0b100"])
        self.assertEqual(rc, 2, out)
        self.assertIn("FAIL:", out)
        self.assertNotIn("Traceback", out)

    def test_burntool_checks_the_plan_against_it_offline(self):
        """burntool walks the snapshot by row number, so what padding changed
        is the file's spelling, not what burntool refuses or allows.

        `allow_incomplete` is about the snapshot, not this test: the plan comes from
        the blog sample, captured before the readout map grew and so with no RECONFIG
        words at all, and burntool refuses to burn such a plan for that reason alone
        (the refusal is `test_incomplete_plan_refuses_before_any_card_access`'s own
        subject). What is checked here is that the row grammar did not change it.
        """
        bar = BurnBar(rows=dict(load_dump(self.card)["ff_rows"]))
        bar.reg[ffmacro.SBFE_SHADOW] = 0
        bar.reg[ffmacro.WDATA_WR_SECURE] = 0
        logs = []
        rc = burntool.cmd_burn(bar.rd, bar.wr, self.plan, self.card, sleep=noop,
                               clock=zero_clock, log=logs.append,
                               allow_incomplete=True)
        self.assertEqual(rc, 0, logs)
        with open(self.plan) as f:
            planned = json.load(f)["burn"]
        self.assertTrue(planned)
        self.assertEqual(bar.programs,
                         [(rec["row"], int(rec["record"], 0)) for rec in planned])


if __name__ == "__main__":
    unittest.main()

"""The RECONFIG term of the TPC status equation: derivation, refusal, re-check.

These tests are the reason the feature exists. A RECONFIG record's value is not a
target an operator picks, it is a claim about one die's Chain-1 bytes, so the only
honest test is one that feeds the tool a card's three readouts and demands the
record that card's silicon implies -- including the "demand" being a refusal when
the readout does not close. The two layouts here (one pair inside a single block,
one pair split across two) are the two shapes the 2026-12-03 external reading
carries; this bench's own die supplies the third (docs/BURNING.md section 14).
"""
import contextlib
import copy
import io
import json
import os
import tempfile
import unittest

from ffcalc import cli, ffrecord
from ffcalc.analyze import analyze
from ffcalc.dump import load_dump, to_json_form
from ffcalc.generate import plan
from ffcalc.optionmap import RECONFIG_KEYS
from ffcalc.reconfig import analyze as reconfig_analyze
from ffcalc.reconfig import check_record, section
from ffcalc.simulate import simulate

SAMPLE = os.path.join(os.path.dirname(__file__), "..",
                      "samples", "blog_card_example.json")
#: Rows the sample leaves free, used here for the factory RECONFIG records.
FACTORY_ROW = 300


def card(chain1=None, reconfig=None, ovr=0, latch=0, gpc_disable=0,
         gpc_defective=0, tpc_disable=None, tpc_status=None,
         tpc_defective=None, en_sw_override=0, info=None):
    """The blog sample plus a RECONFIG readout, as one card would report itself.

    ``chain1`` maps a Chain-1 block to the value its FF records replay. Every other
    readout then defaults to what the four-term equation has to say given those
    bytes -- DISABLE (``tpc_disable``) and DEFECTIVE (``tpc_defective``) are the two
    terms a test may add on top, and RECONFIG & ~OVR is what the fixtures put in --
    so a test states only the thing it is testing, and a card that contradicts
    itself has to say so on purpose through ``tpc_status``.
    """
    dump = load_dump(SAMPLE)
    reconfig = reconfig or {}
    ovr = ovr if isinstance(ovr, dict) else dict((g, ovr) for g in range(8))
    latch = latch if isinstance(latch, dict) else dict((g, latch)
                                                       for g in range(8))
    rows = dict(dump["ff_rows"])
    row = FACTORY_ROW
    for blk in sorted(chain1 or {}):
        rows[row] = ffrecord.encode(1, blk, chain1[blk])
        row += 1
    dump["ff_rows"] = rows

    gpc_off = (gpc_disable | gpc_defective) & 0xff
    words = dict(dump["option_words"])
    words.update({"gpc_disable": gpc_disable, "gpc_defective": gpc_defective})
    for g in range(8):
        disable = (tpc_disable or {}).get(g, 0)
        defective = (tpc_defective or {}).get(g, 0)
        status = (tpc_status or {}).get(
            g, disable | defective
            | ((reconfig.get(g, 0) & ~ovr[g]) & 0xff)
            | (0xff if (gpc_off >> g) & 1 else 0))
        words["tpc_gpc%d_disable" % g] = status
        words["tpc_gpc%d_disable__fused" % g] = disable
        words["tpc_gpc%d_defective" % g] = defective
    dump["option_words"] = words

    dump["info"] = info_new = dict(dump.get("info") or {})
    info_new.update(info or {})
    info_new["en_sw_override"] = en_sw_override
    for g in range(8):
        info_new["tpc_reconfig_gpc%d" % g] = reconfig.get(g, 0)
        info_new["tpc_reconfig_ovr_gpc%d" % g] = ovr[g]
        info_new["tpc_latch_gpc%d" % g] = latch.get(g, 0)
    return dump


def rc_of(dump, **kwargs):
    return section(reconfig_analyze(dump, **kwargs), 0, 0)


def records(obj):
    return [(rec["chain"], rec["block"], rec["record"]) for rec in obj["burn"]
            if rec["chain"] == 1 and 24 <= rec["block"] <= 28]


class DerivesTheRecordFromTheCard(unittest.TestCase):
    """The record value is computed, and the two shapes the data comes in."""

    def test_one_pair_in_one_block_is_one_record(self):
        """The Allspark-shaped card of the external reading: GPC3 and GPC4 side by
        side in blk26's two bytes, 0x0101, one factory record, one row."""
        dump = card({26: 0x0101}, {3: 1, 4: 1}, gpc_disable=0x20,
                    gpc_defective=0x20)
        rc = rc_of(dump)
        self.assertTrue(rc["read"])
        self.assertEqual([(b["block"], b["old"], b["new"], b["mask"], b["record"],
                           b["gpc"], b["evidence"], b["sm_confirmed"])
                          for b in rc["blocks"]],
                         [(26, 0x0101, 0x0000, 0x0101, "0x00000681", [3, 4],
                           ["status"], 4)])
        self.assertEqual(rc["sm_now"], rc["sm_after"] - 4)
        self.assertEqual(rc["counts"]["tpcs_contradicted"], 0)
        self.assertEqual(rc["unassigned"], [])

    def test_one_pair_split_across_two_blocks_is_two_records(self):
        """The converted-A100 pair of the external reading: GPC3 in blk26, GPC7 in
        blk28, which hardware lays out as two records because the bytes are 32 bits
        apart -- the row cost follows from the die, not from a template."""
        dump = card({26: 0x0001, 28: 0x0001}, {3: 1, 7: 1})
        rc = rc_of(dump)
        self.assertEqual([(b["block"], b["record"]) for b in rc["blocks"]],
                         [(26, "0x00000681"), (28, "0x00000701")])
        self.assertEqual(rc["counts"]["tpcs_confirmed"], 2)

    def test_the_two_shapes_cost_different_rows(self):
        """Same four SMs, one row in the first layout and two in the second, and
        neither number is hard-coded: it falls out of where the bytes sit. The plan
        has to say the number out loud in both shapes -- including the one where a
        single record carries two GPCs' bytes."""
        one = plan(card({26: 0x0101}, {3: 1, 4: 1}, gpc_disable=0x20,
                        gpc_defective=0x20), a100=True)
        two = plan(card({26: 0x0001, 28: 0x0001}, {3: 1, 7: 1}), a100=True)
        self.assertEqual([rec["record"] for rec in one["burn"]
                          if 24 <= rec["block"] <= 28 and rec["chain"] == 1],
                         ["0x00000681"])
        self.assertEqual([rec["record"] for rec in two["burn"]
                          if 24 <= rec["block"] <= 28 and rec["chain"] == 1],
                         ["0x00000681", "0x00000701"])
        def cost(obj):
            return [w for w in obj["warnings"]
                    if w.startswith("row cost of the RECONFIG clear")]
        self.assertEqual(len(cost(one)), 1, one["warnings"])
        self.assertEqual(len(cost(two)), 1, two["warnings"])
        self.assertIn("1 FF row(s)", cost(one)[0])
        self.assertIn("2 FF row(s)", cost(two)[0])

    def test_pair_of_tpcs_in_one_gpc_clears_both(self):
        """Nothing says a die only ever fuses TPC0: a byte of 0x03 is two TPCs of
        one GPC, and it is one mask, one record, four SMs -- and the note has to
        name both TPCs, because a note that says "TPC0" describes a different die."""
        rc = rc_of(card({26: 0x0003}, {3: 3}))
        self.assertEqual(rc["blocks"][0]["mask"], 0x0003)
        self.assertEqual(rc["blocks"][0]["new"], 0x0000)
        self.assertEqual(rc["counts"]["tpcs_confirmed"], 2)
        self.assertEqual(rc["blocks"][0]["tpcs"], "GPC3 TPC0/TPC1")
        said = " ".join(plan(card({26: 0x0003}, {3: 3}),
                             a100=True)["warnings"])
        self.assertIn("GPC3 TPC0/TPC1 (0x0003", said)

    def test_a_gpc_that_is_switched_off_is_insurance(self):
        """A disabled GPC reports whatever it likes in its status word (0xff on two
        of our three dies), so its bits are booked as insurance and its SMs are not
        promised: the evidence line says gpc-off and the SM count does not move."""
        dump = card({28: 0x0001}, {7: 1}, gpc_disable=0x80)
        entry = [e for e in rc_of(dump)["gpc"] if e["gpc"] == 7][0]
        self.assertTrue(entry["planned"])
        self.assertEqual(entry["evidence"], "gpc-off")
        self.assertEqual(entry["confirmed"], 0)
        self.assertTrue(any("insurance" in w for w in
                            analyze(dump, {}, reconfig_keys=RECONFIG_KEYS)
                            ["warnings"]))


class RefusesWhatTheCardDoesNotSupport(unittest.TestCase):
    """Every refusal is one irreversible row not spent on a guess."""

    def test_no_readout_says_so_once_for_the_family(self):
        """The sample as shipped was captured before this readout existed: the
        default plan asks for the family, so the plan says so once, naming the
        fields and the fix, and no record anywhere in the window."""
        dump = load_dump(SAMPLE)
        obj = plan(dump)
        self.assertEqual(records(obj), [])
        said = " ".join(obj["warnings"])
        self.assertIn("tpc_reconfig_gpc0", said)
        self.assertIn("0x820788", said)
        self.assertIn("re-capture", said)

    def test_a_word_reading_badf_is_not_read(self):
        """0xBADFxxxx is what unmapped BAR0 returns, not a value: one sentinel where
        the fourth term itself should be read and the family is refused, while a
        sentinel in the override word only costs that GPC's masking information."""
        dump = card({26: 0x0001}, {3: 1})
        dump["info"]["tpc_reconfig_gpc4"] = 0xBADF0000
        rc = rc_of(dump)
        self.assertFalse(rc["read"])
        self.assertIn("tpc_reconfig_gpc4", rc["reason"])
        dump = card({26: 0x0001}, {3: 1})
        dump["info"]["tpc_reconfig_ovr_gpc4"] = 0xBADF0000
        rc = rc_of(dump)
        self.assertTrue(rc["read"])
        entry = [e for e in rc["gpc"] if e["gpc"] == 4][0]
        self.assertFalse(entry["ovr_read"])
        self.assertIsNone(entry["ovr"])

    def test_a_snapshot_that_cannot_say_whether_the_route_is_live_refuses(self):
        """FUSE_EN_SW_OVERRIDE is not a formality: with that word absent there is no
        way to tell whether the volatile third term of the equation is live at all,
        and nothing can be attributed. Finding the bit SET is the different case, and
        it is judged rather than refused (``JudgedInsideABurnWindow``)."""
        dump = card({26: 0x0101}, {3: 1, 4: 1})
        del dump["info"]["en_sw_override"]
        rc = rc_of(dump)
        self.assertFalse(rc["read"])
        self.assertIn("0x820040", rc["reason"])
        self.assertIn("CTRL_OPT", rc["reason"])

    def test_a_disable_the_pool_does_not_own_is_not_burnt(self):
        """If 0x820788 bites where the FF pool holds 0, that RECONFIG did not come
        from the pool: burning the block would cost a row and change nothing, so the
        card is told so instead."""
        dump = card({26: 0x0000}, {3: 1, 4: 1})
        rc = rc_of(dump)
        self.assertEqual(rc["blocks"], [])
        self.assertEqual(rc["counts"]["tpcs_rcfg_only"], 2)
        said = " ".join(analyze(dump, {}, reconfig_keys=RECONFIG_KEYS)["warnings"])
        self.assertIn("does not come from the FF pool", said)

    def test_a_byte_the_status_word_denies_is_not_burnt(self):
        """Pool and register agreeing is still only two fused sources: the hardware
        has to admit it applies the disable. Where its status word does not, this
        card's byte does not mean what the layout says it means."""
        rc = rc_of(card({26: 0x0001}, {3: 1}, tpc_status={3: 0x00}))
        self.assertEqual(rc["blocks"], [])
        entry = [e for e in rc["gpc"] if e["gpc"] == 3][0]
        self.assertEqual(entry["contradicted"], 1)
        self.assertIn("not what the hardware agrees to", entry["reason"])

    def test_a_dead_gpc_is_not_worth_a_row(self):
        """GPC9-style bad news: gpc_defective is a hard row, so clearing the
        RECONFIG byte of a GPC that can never come back buys nothing."""
        rc = rc_of(card({28: 0x0001}, {7: 1}, gpc_defective=0x80))
        self.assertEqual(rc["blocks"], [])
        entry = [e for e in rc["gpc"] if e["gpc"] == 7][0]
        self.assertIn("dead GPC", entry["reason"])

    def test_the_rest_of_a_block_survives_the_burn(self):
        """A record rewrites a whole block, so what the readout cannot attribute is
        kept rather than cleared: 0x0103 becomes 0x0002, not 0x0000."""
        rc = rc_of(card({26: 0x0103}, {3: 1, 4: 1},
                        tpc_status={5: 0x00}))
        plan_ = rc["blocks"][0]
        self.assertEqual((plan_["old"], plan_["new"], plan_["residual"],
                          plan_["record"]),
                         (0x0103, 0x0002, 0x0002, "0x00020681"))

    def test_an_unexplained_status_bit_is_named_not_absorbed(self):
        """If STATUS disables a TPC that none of the four terms accounts for, the
        equation does not close: the SMs are reported as unreachable and no gain is
        promised. (The 0x820838 family, once it is read, stops being a mystery: it
        is named as the runtime term it is.)"""
        rc = rc_of(card({26: 0x0001}, {3: 1}, tpc_status={6: 0x10}))
        entry = [e for e in rc["gpc"] if e["gpc"] == 6][0]
        self.assertEqual(entry["unknown_bits"], 0x10)
        self.assertFalse(rc["closes"])
        self.assertEqual(rc["sm_after"] - rc["sm_now"], 2)

    def test_the_latch_family_is_explained_as_no_ff_lever(self):
        """This bench's burnt die loses eight SMs to the per-GPC word at 0x820838:
        attributed, said out loud, and not promised to any record."""
        rc = rc_of(card({}, {}, latch={0: 1}, tpc_status={0: 0x01}))
        entry = [e for e in rc["gpc"] if e["gpc"] == 0][0]
        self.assertEqual(entry["latch_bits"], 1)
        self.assertEqual(entry["unknown_bits"], 0)
        self.assertTrue(rc["closes"])
        self.assertEqual(rc["counts"]["sm_runtime"], 2)


class JudgedInsideABurnWindow(unittest.TestCase):
    """The readout of a card sitting in a burn window (and of the boot after a
    `burntool swiff`, which leaves FUSE_EN_SW_OVERRIDE set until a cold boot).

    This state used to refuse the whole family: the volatile term of the TPC status
    equation was live and its content unreadable, so the reasoning went, STATUS
    could not be attributed to RECONFIG. Measured on 2026-12-03 with one die read on
    both sides of a window, the two readings differed in that one bit and in
    DSOV_STATUS alone; every word used here, the eight STATUS words included, was
    bit-identical (docs/BURNING.md section 14). The refusal therefore bought nothing
    and cost a window -- the physical round trip out of it and back -- and the plan
    made in the meantime verified clean while short of the RECONFIG rows it could
    not see. What the armed route does change is how firmly a bit is attributed, and
    that is decided per GPC from the equation itself.
    """

    #: The card of ``one_pair_in_one_block_is_one_record``, in a burn window.
    ARMED = staticmethod(lambda: card({26: 0x0101}, {3: 1, 4: 1},
                                       en_sw_override=1))

    def test_a_window_does_not_stop_the_family_being_judged(self):
        """The same card planned inside and outside a window: the same records, the
        same values, and a plan that does not report itself incomplete."""
        calm = card({26: 0x0101}, {3: 1, 4: 1})
        armed = self.ARMED()
        rc = rc_of(armed)
        self.assertTrue(rc["read"], rc["reason"])
        self.assertTrue(rc["override_armed"])
        self.assertTrue(rc["closes"], "this card's words close without the term")
        self.assertEqual(rc["counts"]["tpcs_confirmed"], 2)
        self.assertEqual(rc["counts"]["tpcs_fused_window"], 0)
        self.assertEqual(records(plan(armed, a100=True)),
                         records(plan(calm, a100=True)))
        self.assertEqual(plan(armed, a100=True)["incomplete"], [])

    def test_a_word_that_does_not_close_downgrades_one_gpc_not_the_family(self):
        """One GPC whose status word disables a TPC none of the four terms explains
        says something else is disabling TPCs in that word, and while the route is
        armed that something could be the volatile term: this GPC's bits lose the
        status corroboration and are booked as insurance. Its neighbour, whose word
        the rest of the equation explains in full, keeps status evidence, and both
        records are still planned: the two fused sources are what a window leaves
        untouched, and they are the authority for the term."""
        rc = rc_of(card({26: 0x0101}, {3: 1, 4: 1}, en_sw_override=1,
                        tpc_status={3: 0x03}))
        self.assertTrue(rc["read"], rc["reason"])
        self.assertFalse(rc["closes"])
        self.assertTrue(rc["sm_partial"])
        by_gpc = dict((e["gpc"], e) for e in rc["gpc"])
        self.assertEqual((by_gpc[3]["confirmed"], by_gpc[3]["fused_window"]),
                         (0, 0x01))
        self.assertEqual(by_gpc[3]["evidence"], "fused-window")
        self.assertTrue(by_gpc[3]["planned"], "insurance, not a refusal")
        self.assertEqual((by_gpc[4]["confirmed"], by_gpc[4]["fused_window"]),
                         (0x01, 0))
        self.assertEqual(by_gpc[4]["evidence"], "status")
        self.assertEqual(rc["counts"]["tpcs_confirmed"], 1)
        self.assertEqual(rc["counts"]["tpcs_fused_window"], 1)
        self.assertEqual(rc["counts"]["sm_lost_now"], 2)
        self.assertEqual(rc["counts"]["sm_fused_window"], 2)
        blk = rc["blocks"][0]
        self.assertEqual((blk["mask"], blk["record"]), (0x0101, "0x00000681"))
        self.assertEqual(sorted(blk["evidence"]), ["fused-window", "status"])
        self.assertEqual((blk["sm_confirmed"], blk["sm_fused_window"]), (2, 2))

    def test_the_downgrade_is_said_in_the_plan(self):
        """A burn order that rests on the two fused sources alone has to say so on
        the line the operator reads before answering YES, in words that name the
        state it was measured in."""
        said = " ".join(plan(card({26: 0x0101}, {3: 1, 4: 1}, en_sw_override=1,
                                  tpc_status={3: 0x03}),
                             a100=True)["warnings"])
        self.assertIn("FUSE_EN_SW_OVERRIDE set", said)
        self.assertIn("the FF pool alone", said)

    def test_the_armed_readout_still_checks_a_copied_record(self):
        """Grading the evidence does not switch the anti-copying check off: the plan
        verifies against its own card, and a record that clears one bit more than the
        two fused sources name is refused, armed or not."""
        armed = self.ARMED()
        obj = plan(armed, a100=True)
        self.assertEqual(simulate(armed, obj)["errors"], [])
        copied = copy.deepcopy(obj)
        for rec in copied["burn"]:
            if rec["block"] == 26:
                rec["new"] = "0x00fd"
                rec["record"] = "0x%08x" % ffrecord.encode(1, 26, 0x00fd)
        errors = simulate(armed, copied)["errors"]
        self.assertTrue(any("is not a fused RECONFIG TPC disable on this card"
                            in e for e in errors), errors)


class APlanThatCouldNotAskSaysSo(unittest.TestCase):
    """The half of the fix that is not about the window.

    A plan missing a family of records is invisible to every offline check: `sim`
    and `verify` judge the records that exist, and rows that were never generated are
    not wrong. On 2026-12-03 a nine-record plan built from a snapshot the RECONFIG
    readout had refused simulated and verified with rc=0 and came within one `YES` of
    being burnt, two rows short of what the same card's own readout justified. So the
    gap is written into the plan file, and `burntool burn` refuses to execute it."""

    def test_a_snapshot_without_the_readout_marks_the_plan(self):
        obj = plan(load_dump(SAMPLE))
        self.assertEqual([gap.split(":")[0] for gap in obj["incomplete"]],
                         ["reconfig"])
        said = " ".join(obj["warnings"])
        self.assertIn("INCOMPLETE", said)
        self.assertIn("--allow-incomplete", said)
        self.assertIn("cannot see ones that were never generated", said)

    def test_declining_the_family_is_a_decision_not_a_gap(self):
        """`--skip tpc_reconfig` and a narrowed `--only` are the operator choosing a
        scope, and they already have their own warning; reading them as an incomplete
        readout would make the burn gate refuse every deliberately narrowed plan."""
        for obj in (plan(load_dump(SAMPLE), skip=list(RECONFIG_KEYS)),
                    plan(load_dump(SAMPLE), only=["fbp_disable"])):
            self.assertEqual(obj["incomplete"], [])
            self.assertNotIn("INCOMPLETE", " ".join(obj["warnings"]))

    def test_a_card_with_nothing_to_clear_is_not_marked(self):
        """Read and empty is a complete answer, not a missing one: a card whose
        RECONFIG bytes are already clear gets a plan with no RECONFIG record and no
        incompleteness claim."""
        obj = plan(card({26: 0x0000}, {3: 0}), skip=["rate_select"])
        self.assertEqual(obj["incomplete"], [])
        self.assertEqual(records(obj), [])


class CarriedThroughAPlan(unittest.TestCase):
    """A plan is a burn order, so this has to survive gen, sim and --skip."""

    def test_the_default_plan_carries_the_family_without_an_identity_change(self):
        """The bytes cost this die their TPCs in any boot where nothing cancels them,
        which is a property of the card and not of a planned identity, so the records
        are not something `--a100` has to be talked into: the same card planned with
        and without an identity change carries the same RECONFIG records, and the only
        fields the identity adds are the identity's own."""
        dump = card({26: 0x0001, 28: 0x0001}, {3: 1, 7: 1})
        plain, ident = plan(dump), plan(dump, a100=True)
        self.assertEqual(records(plain), [(1, 26, "0x00000681"),
                                          (1, 28, "0x00000701")])
        self.assertEqual(records(ident), records(plain))

        def fields(obj):
            return set(f for rec in obj["burn"] for f in rec["fields"])

        added = fields(ident) - fields(plain)
        self.assertTrue(added <= {"pcie_devida", "pcie_devidb", "magic_d"}, added)
        self.assertIn("pcie_devida", fields(ident))
        self.assertEqual(simulate(dump, plain)["errors"], [])

    def test_the_chain1_rows_come_before_the_identity_rows(self):
        """Chain-1 before Chain-2 (docs/BURNING.md sections 10 and 14): the fused id
        is what stops the override write for good, so a plan that burned the id first
        and lost power in between would come up short of the rows that protect the
        count."""
        obj = plan(card({26: 0x0001, 28: 0x0001}, {3: 1, 7: 1}), a100=True)
        where = dict(((rec["chain"], rec["block"]), rec["row"])
                     for rec in obj["burn"])
        for blk in (26, 28):
            self.assertLess(where[(1, blk)], where[(2, 37)])
        self.assertEqual(obj["targets"]["tpc_reconfig_gpc3"], "0x0")
        self.assertEqual(simulate(card({26: 0x0001, 28: 0x0001}, {3: 1, 7: 1}),
                                  obj)["errors"], [])

    def test_a_copied_record_fails_the_replay(self):
        """The self-consistency half of the design: a record that came from another
        card (here one that also clears a bit this card's readout does not name) is
        refused by `sim` against this snapshot, instead of being burnt because a plan
        file says so."""
        dump = card({26: 0x0103}, {3: 1, 4: 1})
        obj = plan(dump, a100=True)
        copied = copy.deepcopy(obj)
        for rec in copied["burn"]:
            if rec["block"] == 26:
                rec["new"] = "0x0000"
                rec["record"] = "0x%08x" % ffrecord.encode(1, 26, 0)
        errors = simulate(dump, copied)["errors"]
        self.assertTrue(any("is not a fused RECONFIG TPC disable on this card"
                            in e for e in errors), errors)

    def test_a_record_for_a_block_with_nothing_to_clear_fails(self):
        """A row spent on a block that reads 0 and justifies nothing is the same
        mistake one step earlier: `sim` refuses it."""
        dump = card({26: 0x0000}, {3: 1})
        obj = plan(dump, a100=True)
        self.assertEqual(records(obj), [])
        obj["burn"].append({"row": 400, "chain": 1, "block": 26,
                            "old": "0x0000", "new": "0x0000",
                            "record": "0x00000681",
                            "fields": ["tpc_reconfig_gpc3"]})
        self.assertTrue(any("spends an irreversible row on nothing" in e
                            for e in simulate(dump, obj)["errors"]))

    def test_check_record_only_cares_about_the_reconfig_window(self):
        """A Chain-2 record, or a Chain-1 block outside the window, is not this
        check's business: it must stay silent rather than invent an opinion."""
        rc = reconfig_analyze(card({26: 0x0001}, {3: 1}))
        self.assertEqual(check_record(rc, 2, 26, 0xffff, 0), [])
        self.assertEqual(check_record(rc, 1, 23, 0x002f, 0), [])

    def test_skip_tpc_reconfig_leaves_the_rest_of_a100_alone(self):
        """The family is opt-out-able by name, and opting out may not silently drop
        the identity rows that --a100 asks for (or the rate records, which the
        default plan carries anyway)."""
        dump = card({26: 0x0001, 28: 0x0001}, {3: 1, 7: 1})
        with_reconfig = plan(dump, a100=True)
        without = plan(dump, a100=True, skip=list(RECONFIG_KEYS))
        self.assertEqual(records(without), [])
        self.assertEqual({rec["block"] for rec in without["burn"]},
                         {rec["block"] for rec in with_reconfig["burn"]}
                         - {26, 28})

    def test_a_set_value_must_stay_inside_the_attribution(self):
        """--set states a wish, not a fact about the die: asking to clear a bit no
        readout attributes is refused, and asking for less than the card justifies
        is honoured -- the record keeps what the readout does not explain. The
        family is in the default scope, so each case narrows the request to the one
        byte under test rather than relying on nothing else being asked for."""
        others = [k for k in RECONFIG_KEYS if k != "tpc_reconfig_gpc3"]
        dump = card({26: 0x0103}, {3: 1, 4: 1})
        obj = plan(dump, overrides={"tpc_reconfig_gpc3": 0x0}, skip=others)
        self.assertEqual(records(obj), [])
        self.assertTrue(any("not what this card's readout supports" in w
                            for w in obj["warnings"]))
        path = os.path.join(tempfile.mkdtemp(), "plan.json")
        rc, out = _quiet(["gen", _write(dump), "--set", "tpc_reconfig_gpc3=0x2",
                          "--skip", "tpc_reconfig_gpc4", "-o", path])
        self.assertEqual(rc, 0, out)
        with open(path) as handle:
            obj = json.load(handle)
        self.assertEqual([rec["record"] for rec in obj["burn"]
                          if rec["chain"] == 1 and 24 <= rec["block"] <= 28],
                         ["0x01020681"])


    def test_the_plan_warns_when_the_family_is_skipped(self):
        """`--skip tpc_reconfig` is an exit, not silence: on a card whose own readout
        asks for these rows, any plan has to say what that exit costs, because the
        bytes cost the SMs in every boot without the host-side write
        (`--skip rate_select` gets the same treatment). An identity change in the
        plan is the one case that says when the write definitely stops."""
        dump = card({26: 0x0101}, {3: 1, 4: 1})
        obj = plan(dump, a100=True, skip=list(RECONFIG_KEYS))
        self.assertEqual(records(obj), [])
        said = " ".join(obj["warnings"])
        self.assertIn("tpc_reconfig skipped", said)
        self.assertIn("tpc_reconfig_gpc3", said)
        self.assertIn("rewrite the device id", said)
        # A card that stays a CMP pays the same price in any boot with no unlocker,
        # so the exit is not free here either -- it just has no dated deadline.
        obj = plan(dump, skip=list(RECONFIG_KEYS))
        said = " ".join(obj["warnings"])
        self.assertIn("tpc_reconfig skipped", said)
        self.assertNotIn("rewrite the device id", said)

    def test_the_warnings_quote_the_sm_count_at_stake_not_today(self):
        """Under a live SM_RECONFIG_OVR the SM difference this plan makes today is zero
        by construction -- the status words do not show a term the host is cancelling --
        so both warnings have to quote what the bytes withhold in a boot without that
        write (6 SMs here, three TPCs), never that zero."""
        dump = card({26: 0x0101, 28: 0x0001}, {3: 1, 4: 1, 7: 1}, ovr=0xff)
        obj = plan(dump, a100=True)
        self.assertEqual(obj["analysis"]["reconfig"]["sm_gain"], 0)
        said = " ".join(w for w in obj["warnings"]
                        if "same window as the id rows" in w)
        self.assertIn("6 SM(s)", said)
        said = " ".join(plan(dump, skip=list(RECONFIG_KEYS))["warnings"])
        self.assertIn("6 SM(s)", said)

    def test_the_identity_bill_only_claims_rows_this_plan_carries(self):
        """The bill an --a100 plan prints for the identity change has to survive that
        plan's own `--skip`. The family is in the default scope, so the usual answer is
        "the plan pays it", but a plan that took the family out still changes the id --
        and then the bill has to name the SM debt instead of claiming rows that are not
        in the burn order (`--skip rate_select` gets the same treatment in
        test_ffcalc)."""
        dump = card({26: 0x0101, 28: 0x0001}, {3: 1, 4: 1, 7: 1})
        said = " ".join(w for w in plan(dump, a100=True)["warnings"]
                        if "an FF record can pay" in w)
        self.assertIn("this card's own RECONFIG records", said)
        self.assertNotIn("leaves unfused", said)
        said = " ".join(w for w in plan(dump, a100=True,
                                        skip=list(RECONFIG_KEYS))["warnings"]
                        if "an FF record can pay" in w)
        self.assertIn("6 SM(s) of fused RECONFIG disable", said)
        self.assertIn("paid in SMs or in rate from that boot", said)

    def test_a_partially_carried_family_quotes_the_record_it_burns(self):
        """--only/--skip can carry less of the family than the card justifies. The
        note, the row count and the plan's own analysis section then have to speak of
        the record in `burn` (0x01000681 here), not of the whole-block record the
        card would have justified -- and the kept byte has to be named as declined,
        not as unexplained."""
        dump = card({26: 0x0101}, {3: 1, 4: 1})
        obj = plan(dump, a100=True, skip=["tpc_reconfig_gpc4"])
        self.assertEqual(records(obj), [(1, 26, "0x01000681")])
        blocks = obj["analysis"]["reconfig"]["blocks"]
        self.assertEqual([(b["record"], b["mask"], b["residual"], b["not_carried"],
                           b["tpcs"]) for b in blocks],
                         [("0x01000681", 0x0001, 0x0100, 0x0100, "GPC3 TPC0")])
        entry = [e for e in obj["analysis"]["reconfig"]["gpc"]
                 if e["gpc"] == 4][0]
        self.assertFalse(entry["planned"])
        self.assertEqual(entry["not_carried"], 0x01)
        self.assertIn("does not carry that field", entry["reason"])
        said = " ".join(obj["warnings"])
        self.assertIn("0x01000681", said)      # the note and the row count
        self.assertIn("does not carry that field", said)


class PrintedForAHuman(unittest.TestCase):
    """A report is where an operator learns what the card itself says."""

    def test_report_shows_the_derived_record_and_both_counts(self):
        rc, out = _quiet(["report", _write(card({26: 0x0101}, {3: 1, 4: 1},
                                                gpc_disable=0x20,
                                                gpc_defective=0x20))])
        self.assertEqual(rc, 0)
        section = out[out.index("[RECONFIG"):out.index("[Other unlocks]")]
        self.assertIn("STATUS_OPT_TPC = DISABLE | DEFECTIVE", section)
        self.assertIn("gpc3  chain1 blk26", section)
        self.assertIn("gpc4  chain1 blk26", section)
        self.assertIn("0x0101 -> 0x0000 = 0x00000681", section)
        # A report shows a card, not a burn order, so the derived record has to say
        # that the default plan is what would burn it.
        self.assertIn("the default plan burns this", section)
        self.assertIn("+4", section)

    def test_report_of_a_card_without_the_readout_says_why(self):
        rc, out = _quiet(["report", SAMPLE])
        self.assertEqual(rc, 0)
        self.assertIn("not checked", out)
        self.assertIn("0x820788", out)

    def test_a_plan_names_kept_bits_by_the_reason_they_are_kept(self):
        """Kept bits of a RECONFIG block come in two kinds and one number cannot
        tell them apart: a bit the card's readout attributes to nothing (burning it
        would spend a row on an unexplained bit) and a bit the card does attribute
        but this plan was told to leave out (`--skip`, i.e. the operator's own
        decision). Printed as one number the second reads like the first and sends
        the reader looking for a missing readout. A record the plan does carry also
        needs no "not in this plan" disclaimer: the kept bits now say that."""
        dump = card({26: 0x0103}, {3: 1, 4: 1})    # 0x0002: FF bit, no RECONFIG bit
        path = _write(dump)
        rc, out = _quiet(["gen", path, "-o", path + ".json",
                          "--skip", "tpc_reconfig_gpc4"])
        self.assertEqual(rc, 0)
        line = [l for l in out.splitlines() if l.strip().startswith("record:")]
        self.assertEqual(len(line), 1)
        self.assertIn("0x0103 -> 0x0102 = 0x01020681", line[0])
        self.assertIn("keeps 0x0002 nothing attributes", line[0])
        self.assertIn("0x0100 this plan leaves out", line[0])
        self.assertNotIn("not in this plan", line[0])
        # Without the skip only the unexplained half is kept, and it is the only
        # kind the line then has to name.
        rc, out = _quiet(["gen", path, "-o", path + ".json"])
        self.assertEqual(rc, 0)
        line = [l for l in out.splitlines() if l.strip().startswith("record:")]
        self.assertIn("0x0103 -> 0x0002 = 0x00020681", line[0])
        self.assertIn("keeps 0x0002 nothing attributes", line[0])
        self.assertNotIn("leaves out", line[0])


def _write(dump):
    """One of these dicts as a snapshot on disk, through the module's own codec."""
    import json
    import tempfile
    from ffcalc.dump import to_json_form
    path = os.path.join(tempfile.mkdtemp(), "card.json")
    with open(path, "w") as handle:
        json.dump(to_json_form(dump, "test fixture"), handle, indent=2,
                  sort_keys=True)
    return path


def _quiet(argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = cli.main(list(argv))
    return rc, buf.getvalue()

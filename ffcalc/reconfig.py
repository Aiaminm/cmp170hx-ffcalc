"""RECONFIG: the TPC disables the Chain-1 fuse layer owns.

Hardware assembles every GPC's TPC status from four terms:

    STATUS_OPT_TPC_GPCn (0x820c38+4n) =
          OPT_TPC_GPCn_DISABLE (0x820760+4n)              an FF record
        | TPC_GPCn_DEFECTIVE                              a hard row
        | CTRL_OPT                                        volatile override route
        | RECONFIG (0x820788+4n) & ~SM_RECONFIG_OVR (0x820a40+4n)

That equation is why a card can live below the SM ceiling `analyze` computes, and
the fourth term is where the gap comes from on every die this repo and the
2026-12-03 external reading have examined. It is not a runtime invention either:
it equals a byte of Chain 1, one byte per GPC (`optionmap.RECONFIG_BYTE0`), so an
appended FF record clears it -- which is also why the value of that record has to
be computed per card. The third term is alive only while FUSE_EN_SW_OVERRIDE
(0x820040) reads 1: that is the state inside a burn window, and it stays set until
the next cold boot after one. Measured on 2026-12-03 with the same die read on both
sides of a window (docs/BURNING.md section 14), those two readings differed in that
bit and in DSOV_STATUS alone -- every word this module decides with, including the
eight STATUS words, was bit-identical. An armed override route therefore changes how
firmly a bit is attributed, per GPC and in :func:`_classify`, and is not a reason to
refuse the family: a refusal here costs a window, and a window is a physical cost.

Why this is in the default plan and not only with `--a100`: the host-side unlocker
writes the OVR words to 0xff, which cancels the whole family, and it does that only
while the PCI id reads 0x20C2/0x2082. As long as that write happens the card reads
its full SM count and never sees its own RECONFIG bytes -- so the bytes are already
costing this die their TPCs in every boot without the unlocker, whatever id it
carries, and a card taking an A100 id loses the cancelling write outright and comes
up short by exactly the TPCs those bytes name (the external pair: 118 live against
122 allowed, from GPC3/GPC7 TPC0 in blk26/blk28). Same reasoning as the two rate
records -- see docs/BURNING.md sections 10 and 14.

Nothing here is copied from another card's record. What a record writes comes from
this card's own readout, and only where that readout closes:

* a bit has to be in the Chain-1 byte **and** in the 0x820788 register of that
  GPC -- those are the two fused sources, and if the register says more than the
  pool holds then this card's RECONFIG does not come from the FF pool and no
  record reaches it (burning one would be a no-op that costs a row);
* a bit has to appear in that GPC's TPC status word once DISABLE and DEFECTIVE
  are taken out -- that is the hardware admitting it applies the disable. With the
  override route armed this witness is weaker, since the volatile term can disable
  the same TPC and its content is not readable: a status word the rest of the
  equation explains in full needs nothing from that term and keeps this grade, while
  a word that leaves residue drops that GPC's bits to ``fused-window`` insurance
  (still planned, named as what it is, never promised as a gain);
* a bit the driver currently cancels (OVR set), or that sits on a GPC that is
  switched off, cannot be measured this boot: it is planned as insurance with the
  evidence level named, never promised as a gain;
* what the status word adds that none of the four terms explains is reported by
  name (the 0x820838 family does exactly that on this bench's burnt die) and those
  SMs are called what they are: not reachable by an FF record.

A block is never written 0 wholesale: the record writes `old & ~mask`, so a byte
the readout cannot attribute survives the burn and gets a warning instead of
turning into collateral damage. That is the difference between this tool's
`0x00000681` and somebody else's: it is derived, and it is only emitted when this
card's data says the whole block is explained.
"""
from . import ffrecord
from .dump import int_value
from .optionmap import (FF_ROW_MAX, FF_ROW_MIN, RECONFIG_BLOCKS,
                        RECONFIG_KEYS, RECONFIG_LATCH_KEYS, RECONFIG_OVR_KEYS,
                        RECONFIG_UNASSIGNED, SM_PER_TPC, TPC_PER_GPC,
                        popcount, reconfig_byte)

CHAIN = 1
#: An unmapped BAR0 word reads 0xBADFxxxx: "no register here", not a value.
SENTINEL = 0xBADF


def _present(word):
    return word is not None and (word >> 16) != SENTINEL


def label(keys):
    """How to name a set of RECONFIG fields in one message: the whole family gets
    its range shorthand, a subset is listed (an operator who asked for two of them
    needs to see which two were refused)."""
    keys = tuple(keys)
    if len(keys) == len(RECONFIG_KEYS):
        return "tpc_reconfig_gpc0..7"
    return "/".join(sorted(keys))


def chain1_blocks(dump):
    """Chain-1 block values as this card's own FF records replay them."""
    rows = dict((row, value) for row, value in dump["ff_rows"].items()
                if FF_ROW_MIN <= row <= FF_ROW_MAX)
    return ffrecord.replay(rows).get(CHAIN, {})


def _flat(dump, section):
    return dict((k, int_value(v, "%s.%s" % (section, k)))
                for k, v in (dump.get(section) or {}).items())


def _tpc_words(words, gpc):
    """(status, disable, defective) for one GPC; status None if not read.

    ``option_words`` holds the STATUS word (``0x820c38+4n``, the left side of the
    equation) and keeps the DISABLE word (``0x820760+4n``) under ``xxx__fused``
    when the two differ -- so defaulting ``disable`` to ``status`` is not a guess,
    it is what "the two words agree" looks like in this snapshot format.
    """
    key = "tpc_gpc%d_disable" % gpc
    status = words.get(key)
    if status is None:
        return None, None, words.get("tpc_gpc%d_defective" % gpc, 0) & 0xff
    return (status & 0xff,
            words.get(key + "__fused", status) & 0xff,
            words.get("tpc_gpc%d_defective" % gpc, 0) & 0xff)


def analyze(dump, blocks_by_chain=None):
    """Everything this snapshot says about RECONFIG, per GPC and per block.

    Read-only and target-independent: the same object serves `report`, a plan's
    warnings and `sim`'s re-check of a plan written earlier.
    """
    words = _flat(dump, "option_words")
    info = _flat(dump, "info")
    blocks = (chain1_blocks(dump) if blocks_by_chain is None else
              blocks_by_chain.get(CHAIN, {}))
    rc = {"read": True, "reason": None, "gpc": [], "by_key": {}, "blocks": [],
          "keys": (), "unassigned": [], "closes": True, "counts": {},
          "chain1": blocks, "override_armed": False, "pool_holds_all": True}

    missing = [name for name in RECONFIG_KEYS if not _present(info.get(name))]
    if missing:
        return _unread(rc, "the RECONFIG readout is not in this snapshot (%s never "
                           "read; the family is at 0x820788+4*gpc, with GPC6/GPC7 at "
                           "the mirrored pair 0x820b94/0x820b90), so the fourth term "
                           "of the TPC status equation is unknown here and no FF row "
                           "was planned for it -- re-capture with the current readout "
                           "map before asking for it" % label(missing))
    if any(words.get("tpc_gpc%d_disable" % g) is None for g in range(8)):
        return _unread(rc, "the per-GPC TPC status words (STATUS_OPT_TPC_GPCn, "
                           "0x820c38+4*gpc) are not in this snapshot, so a RECONFIG "
                           "bit cannot be told apart from any other runtime disable "
                           "-- re-capture and ask again")
    en = info.get("en_sw_override")
    if en is None:
        return _unread(rc, "FUSE_EN_SW_OVERRIDE (0x820040) is not in this snapshot: "
                           "without it the CTRL_OPT term of the TPC status equation "
                           "cannot be excluded, so no RECONFIG bit can be attributed "
                           "-- re-capture and ask again")
    # Whether the volatile third term is live is recorded, not acted on as a refusal:
    # it decides how firmly each GPC's status word can be used (:func:`_classify`),
    # and a snapshot taken with it set -- inside a burn window, or in the boot after a
    # `burntool swiff` rehearsal -- is still a readout of the same four registers.
    # Refusing the family here used to send the operator out of an open window and
    # back through a power cycle, and one such plan then simulated and verified clean
    # while short of the RECONFIG records it could not see (2026-12-03, and the
    # measurement that settles it is in docs/BURNING.md section 14).
    rc["override_armed"] = bool(en)

    gpc_off = ((words.get("gpc_disable") or 0) |
               (words.get("gpc_defective") or 0)) & 0xff
    gpc_dead = (words.get("gpc_defective") or 0) & 0xff
    for g in range(8):
        status, disable, defective = _tpc_words(words, g)
        blk, shift = reconfig_byte(g)
        e = {"gpc": g, "key": RECONFIG_KEYS[g], "block": blk, "shift": shift,
             "byte_mask": ((0xff << shift) & 0xffff),
             "ff": (blocks.get(blk, 0) >> shift) & 0xff,
             "rcfg": info[RECONFIG_KEYS[g]] & 0xff,
             "ovr": None, "latch": None, "ovr_read": False, "latch_read": False,
             "disable": disable, "defective": defective, "status": status,
             "gpc_off": bool((gpc_off >> g) & 1),
             "gpc_dead": bool((gpc_dead >> g) & 1)}
        if _present(info.get(RECONFIG_OVR_KEYS[g])):
            e["ovr"], e["ovr_read"] = info[RECONFIG_OVR_KEYS[g]] & 0xff, True
        if _present(info.get(RECONFIG_LATCH_KEYS[g])):
            e["latch"], e["latch_read"] = info[RECONFIG_LATCH_KEYS[g]] & 0xff, True
        _classify(e, rc["override_armed"])
        rc["closes"] = rc["closes"] and e["closes"]
        if e["rcfg_only"]:
            rc["pool_holds_all"] = False
        rc["gpc"].append(e)
        rc["by_key"][e["key"]] = e

    for blk, mask in RECONFIG_UNASSIGNED:
        value = blocks.get(blk, 0) & mask
        if value:
            rc["unassigned"].append({"block": blk, "mask": mask, "value": value})

    rc["keys"] = tuple(e["key"] for e in rc["gpc"] if e["planned"])
    rc["blocks"] = _block_plans(rc, blocks)
    rc["counts"] = _count(rc["gpc"])
    return rc


def _unread(rc, reason):
    rc["read"] = False
    rc["reason"] = reason
    return rc


def _classify(e, armed=False):
    """Sort one GPC's RECONFIG bits into what the card's readout can prove.

    ``judged`` is whether the hardware's answer is readable for this GPC at all: a
    GPC that is switched off reports whatever it likes in its TPC status word (0xff
    on two of our three dies), so its STATUS word neither confirms nor contradicts
    anything, and bits on it are booked as insurance rather than measured loss.

    ``armed`` is FUSE_EN_SW_OVERRIDE: with it set, the volatile CTRL_OPT term of the
    equation can be what disables a TPC and its content is not readable here, so a
    status bit is no longer proof of what set it. That is decided per GPC from the
    equation itself, because it is decidable -- a word the other three terms explain
    in full needs nothing from the volatile one, and a word that leaves residue does
    not say so. Bits of the second kind are still planned, at the ``fused-window``
    grade and labelled as insurance; one GPC's residue says nothing about the other
    seven, which is why the family is not refused wholesale.

    The register (0x820788) is the authority for what the fourth term *applies*;
    the Chain-1 byte decides which of those bits an FF record can actually reach.
    A bit the register has and the pool does not is a real RECONFIG disable with
    no FF lever behind it, and it is reported as such instead of being burnt away
    in the hope that it moves.
    """
    e["extra"] = (e["status"] & ~e["disable"] & ~e["defective"]) & 0xff
    e["fused"] = e["rcfg"] & e["ff"]                 # both fused sources agree
    e["ff_only"] = e["ff"] & ~e["rcfg"]              # pool says, register says no
    e["rcfg_only"] = e["rcfg"] & ~e["ff"]            # register says, pool says no
    e["dead_tpc"] = e["fused"] & e["defective"]      # the TPC is dead anyway
    e["masked"] = (e["fused"] & ~e["dead_tpc"] & e["ovr"]) if e["ovr_read"] else 0
    live_reg = e["rcfg"] & ~(e["ovr"] if e["ovr_read"] else 0) & 0xff
    live_pool = e["fused"] & ~e["dead_tpc"] & ~(e["ovr"] if e["ovr_read"]
                                                              else 0) & 0xff
    e["judged"] = not e["gpc_off"]
    if e["judged"]:
        e["confirmed"] = live_pool & e["extra"] & 0xff
        e["contradicted"] = live_pool & ~e["extra"] & 0xff
        # RECONFIG applies this and the pool does not own it: no record of ours
        # would have touched it, so it is not "unexplained", just unreachable.
        e["not_pool"] = live_reg & ~e["fused"] & e["extra"] & 0xff
        rest = e["extra"] & ~live_reg & 0xff
        e["latch_bits"] = (rest & e["latch"]) if e["latch_read"] else 0
        e["unknown_bits"] = rest & ~e["latch_bits"] & 0xff
    else:
        e["confirmed"] = e["contradicted"] = 0
        e["not_pool"] = live_reg & ~e["fused"] & 0xff
        e["latch_bits"] = e["unknown_bits"] = 0
    #: Bits the two fused sources support and the status word cannot corroborate
    #: this boot because the override route is armed and this word does not close.
    e["fused_window"] = 0
    if armed and e["judged"] and e["unknown_bits"]:
        e["fused_window"], e["confirmed"] = e["confirmed"], 0
    e["off_gpc"] = 0 if e["judged"] else \
        (e["fused"] & ~e["dead_tpc"] & ~e["confirmed"] & ~e["masked"]) & 0xff
    e["clear"] = (0 if e["gpc_dead"] else
                  (e["confirmed"] | e["masked"] | e["off_gpc"]
                   | e["fused_window"]) & 0xff)
    #: Bits this card justifies and one plan does not carry (`planned_view` fills
    #: this in; a whole-family view has nothing to drop).
    e["not_carried"] = 0
    _tally(e)
    e["target"] = e["ff"] & ~e["clear"] & 0xff
    e["planned"] = bool(e["clear"])
    e["closes"] = not e["unknown_bits"]
    e["evidence"] = _grade(e)
    e["reason"] = _reason(e)
    # Whether this GPC's byte is worth a line in a report at all: an empty byte in
    # an eight-byte family is the normal case, and eight warnings where six say
    # "nothing here" is how a warning list stops being read.
    e["noteworthy"] = bool(e["ff"] or e["rcfg"] or e["contradicted"]
                           or e["unknown_bits"] or e["not_pool"]
                           or e["dead_tpc"])


#: The evidence grades, strongest first. One GPC's clear mask carries every grade
#: its bits are justified at, so a mixed byte names both (:func:`_grade`).
GRADES = ("status", "ovr-off", "gpc-off", "fused-window")


def _grade(e):
    """The evidence name for one GPC's clear mask: its grades, strongest first."""
    return " + ".join(name for name, mask in
                      zip(GRADES, (e["confirmed"], e["masked"], e["off_gpc"],
                                   e["fused_window"])) if mask) or None


def _reason(e):
    """One line on why this GPC's byte does or does not earn a record."""
    where = "chain1 blk%d[%d:%d]" % (e["block"], e["shift"] + 7, e["shift"])
    if e["planned"]:
        if e["gpc_off"]:
            return ("%s: GPC%d is switched off today, so this byte's %d TPC(s) are "
                    "only reachable once the GPC itself is opened -- the record is "
                    "insurance, not a measured gain"
                    % (e["key"], e["gpc"], popcount(e["clear"])))
        if e["fused_window"]:
            return ("%s: %s rest on the two fused sources alone -- OPT_TPC_RECONFIG "
                    "and %s agree on them, and this snapshot has the override route "
                    "armed (FUSE_EN_SW_OVERRIDE) while this GPC's status word "
                    "disables TPC(s) none of the four terms explains, so the "
                    "volatile term cannot be excluded as the reason it disables "
                    "these ones; the record comes from this card's own bytes and is "
                    "booked as insurance, not as a measured gain"
                    % (e["key"], bit_names(e["fused_window"]), where))
        return ""
    if e["not_carried"]:
        # Only a narrowed view can say this: the card does justify these bits, the
        # plan the caller is holding (--only / --skip of one member) does not.
        return ("%s: this card's readout does justify clearing 0x%02x here, and this "
                "plan does not carry that field (--only/--skip), so the byte stays "
                "as it is and the SMs behind it stay unavailable"
                % (e["key"], e["not_carried"]))
    if e["gpc_dead"]:
        return ("%s: GPC%d is marked defective (a hard row), and no FF record opens "
                "a dead GPC, so clearing its RECONFIG byte buys nothing"
                % (e["key"], e["gpc"]))
    if not e["ff"] and not e["rcfg"]:
        return ""       # nothing to clear: the common case, and no news for anyone
    if e["rcfg_only"] and not e["fused"]:
        return ("%s: the RECONFIG register reads 0x%02x where this card's FF pool "
                "holds 0x%02x in %s, so that disable does not come from the FF pool "
                "and no record can reach it -- burning the block would be a no-op "
                "that costs a row" % (e["key"], e["rcfg"], e["ff"], where))
    if e["dead_tpc"] and not (e["fused"] & ~e["dead_tpc"]):
        return ("%s: the TPC(s) its RECONFIG byte names (%s) are also marked "
                "defective, so those SMs are dead silicon either way and a row "
                "spent here buys nothing" % (e["key"], bit_names(e["dead_tpc"])))
    if e["ff_only"] and not e["fused"]:
        return ("%s: %s holds 0x%02x where the RECONFIG register of this GPC reads "
                "0x%02x, so that byte is not this term and is left alone"
                % (e["key"], where, e["ff"], e["rcfg"]))
    if e["contradicted"]:
        return ("%s: RECONFIG 0x%02x (OVR %s) says TPCs %s are disabled while this "
                "GPC's status word 0x%02x does not disable them -- %s. Not planned: "
                "on this card that byte's GPC attribution is not what the hardware "
                "agrees to"
                % (e["key"], e["rcfg"],
                   "not read" if not e["ovr_read"] else "0x%02x" % e["ovr"],
                   bit_names(e["contradicted"]), e["status"],
                   "the override word was not read here, so it cannot be excluded "
                   "as the reason" if not e["ovr_read"] else
                   "the override word reads 0x%02x, so it is not the reason"
                   % e["ovr"]))
    return "%s: nothing this card's readout justifies clearing" % e["key"]


def bit_names(mask):
    """A mask's set bits as a TPC list, for the prose that names which TPCs."""
    return "/".join("TPC%d" % n for n in range(8) if (mask >> n) & 1)


def _tally(entry):
    """The two fields every entry carries for whoever prints it: which TPCs the
    clear mask names and how many SMs that is. Recomputed by :func:`planned_view`,
    which narrows the mask, so it lives in one place."""
    entry["bit_names"] = bit_names(entry["clear"])
    entry["sm_clear"] = popcount(entry["clear"]) * SM_PER_TPC


def _block_plans(rc, blocks):
    """One entry per Chain-1 block a record would rewrite, with what it keeps."""
    out = []
    for blk in RECONFIG_BLOCKS:
        at_block = [e for e in rc["gpc"] if e["block"] == blk]
        entries = [e for e in at_block if e["planned"]]
        if not entries:
            continue
        old = blocks.get(blk, 0)
        mask = _layer(entries, "clear")
        new = (old & ~mask) & 0xffff
        out.append({
            "block": blk, "old": old, "mask": mask, "new": new,
            "gpc": [e["gpc"] for e in entries],
            "keys": [e["key"] for e in entries],
            # Which TPCs of which GPC the mask names, spelled out: a byte of 0x03
            # is two TPCs of one GPC and a note that says "TPC0" would be a wrong
            # claim about this die, not a shorthand.
            "tpcs": " and ".join("GPC%d %s" % (e["gpc"], e["bit_names"])
                                 for e in entries),
            "residual": (old & ~mask) & 0xffff,
            # Over every byte of the block, planned or not: a GPC the card explains
            # but this plan --only'd away leaves its bit in the block too, and the
            # note about the kept bytes has to be able to say which half is which.
            "not_carried": _layer(at_block, "not_carried"),
            "record": "0x%08x" % ffrecord.encode(CHAIN, blk, new),
            "sm_confirmed": popcount(_layer(entries, "confirmed")) * SM_PER_TPC,
            "sm_insurance": popcount(_layer(entries, "masked") |
                                     _layer(entries, "off_gpc")) * SM_PER_TPC,
            # Its own tally, not folded into `sm_insurance`: those SMs are hidden by
            # a word this readout can see, these are unsupported by a word it cannot
            # read while the override route is armed, and the plan note says so.
            "sm_fused_window":
                popcount(_layer(entries, "fused_window")) * SM_PER_TPC,
            "evidence": sorted(set(e["evidence"] for e in entries)),
        })
    return out


def _layer(entries, name):
    mask = 0
    for e in entries:
        mask |= e[name] << e["shift"]
    return mask & 0xffff


def mask_for(rc, block):
    """Every bit of `block` this card's readout justifies clearing."""
    return sum(plan["mask"] for plan in rc["blocks"] if plan["block"] == block)


def check_record(rc, chain, block, old, new):
    """Re-check one planned record against the snapshot. [] means it holds.

    This is `sim`'s half of the same rule the generator follows: a record inside
    the RECONFIG window may only move bits this card's own readout attributes to a
    fused RECONFIG TPC disable. That is what stops a record copied from another
    card -- or from this card's own older plan -- from being burnt blind.
    """
    if chain != CHAIN or block not in RECONFIG_BLOCKS:
        return []
    if not rc["read"]:
        return [("chain1 blk%d is a RECONFIG block and this snapshot cannot check "
                 "it: %s" % (block, rc["reason"]))]
    just = mask_for(rc, block)
    delta = (old ^ new) & 0xffff
    if delta & ~just:
        return [("chain1 blk%d: the record moves 0x%04x, of which 0x%04x is not a "
                 "fused RECONFIG TPC disable on this card (its own readout "
                 "justifies 0x%04x there); burning it would clear bits nobody has "
                 "attributed -- old %s, new %s"
                 % (block, delta, delta & ~just, just,
                    "0x%04x" % old, "0x%04x" % new))]
    if not just:
        return [("chain1 blk%d: this card's readout justifies no RECONFIG clear "
                 "here, so the record spends an irreversible row on nothing (old "
                 "0x%04x, new 0x%04x)" % (block, old, new))]
    return []


def planned_view(rc, cleared):
    """A readout narrowed to the bits a plan actually clears (`gen`'s and `sim`'s).

    `cleared` maps a Chain-1 block to the bits the plan moves there. Everything the
    card justifies but the plan leaves alone stops being a planned record and is
    kept as `not_carried` on its GPC entry, so the SM numbers of the copy are the
    plan's rather than the card's whole potential and the block note can still tell
    a declined bit from an unexplained one -- and since :func:`check_record` has
    already refused bits the card does not justify, what is left is exactly the
    intersection of the two.
    """
    if not rc["read"]:
        return rc
    # The block values may come from a snapshot's replay (int keys) or from a plan
    # file that was written and read back (string keys, a value as "0x.."), so they
    # are parsed rather than trusted: a missed lookup here would read as "block
    # empty" and drop a record.
    values = rc.get("window") or rc.get("chain1") or {}
    blocks = dict((int(blk), int_value(value, "reconfig window blk%s" % blk))
                  for blk, value in values.items())
    entries = []
    for e in rc["gpc"]:
        bits = (cleared.get(e["block"], 0) >> e["shift"]) & 0xff
        e = dict(e)
        # What the card justifies and this plan leaves in the block: still the
        # card's own fact, so it is kept as its own kind of news rather than
        # quietly reported as "nothing to clear".
        e["not_carried"] = e["clear"] & ~bits & 0xff
        for name in ("confirmed", "masked", "off_gpc", "fused_window"):
            e[name] &= bits
        e["clear"] = (e["confirmed"] | e["masked"] | e["off_gpc"]
                      | e["fused_window"]) & 0xff
        e["target"] = e["ff"] & ~e["clear"] & 0xff
        e["planned"] = bool(e["clear"])
        _tally(e)
        e["evidence"] = _grade(e)
        e["reason"] = _reason(e)
        entries.append(e)
    view = dict(rc, gpc=entries,
                keys=tuple(e["key"] for e in entries if e["planned"]))
    # No by_key index here: it would duplicate every GPC entry in a serialized
    # view, and an index that points at the un-narrowed entries is worse than none.
    view.pop("by_key", None)
    view["blocks"] = _block_plans(view, blocks)
    view["counts"] = _count(entries)
    if "gpc_off_now" in view:
        # The view carries its own SM numbers, so they have to be the narrowed
        # ones: what THIS plan takes back, not what the die could give somebody.
        sm = sm_summary(view, view["gpc_off_now"], view["gpc_off_after"])
        view.update(sm_now=sm["now"], sm_after=sm["after"],
                    sm_gain=sm["gain"], sm_partial=sm["partial"])
    return view


def _count(entries):
    """The per-kind TPC tallies of a set of GPC entries, plus their SM totals."""
    counts = dict(("tpcs_" + out, sum(popcount(e[src]) for e in entries))
                  for out, src in (("confirmed", "confirmed"),
                                   ("masked", "masked"),
                                   ("off_gpc", "off_gpc"),
                                   ("fused_window", "fused_window"),
                                   ("contradicted", "contradicted"),
                                   ("latch", "latch_bits"),
                                   ("unknown", "unknown_bits"),
                                   ("rcfg_only", "rcfg_only"),
                                   ("ff_only", "ff_only")))
    counts["tpcs_clearable"] = (counts["tpcs_confirmed"] + counts["tpcs_masked"] +
                                counts["tpcs_off_gpc"] +
                                counts["tpcs_fused_window"])
    counts["sm_clearable"] = counts["tpcs_clearable"] * SM_PER_TPC
    counts["sm_lost_now"] = counts["tpcs_confirmed"] * SM_PER_TPC
    counts["sm_masked"] = counts["tpcs_masked"] * SM_PER_TPC
    counts["sm_fused_window"] = counts["tpcs_fused_window"] * SM_PER_TPC
    counts["sm_runtime"] = (counts["tpcs_latch"] +
                            counts["tpcs_unknown"]) * SM_PER_TPC
    return counts


def section(rc, gpc_off_now, gpc_off_after):
    """The report's RECONFIG block: the readout, the derived records, the numbers.

    A trimmed view of :func:`analyze` plus the two SM counts, so `report`, a plan
    file and `sim` all show the same shape.
    """
    sm = sm_summary(rc, gpc_off_now, gpc_off_after)
    return {"read": rc["read"], "reason": rc["reason"],
            "gpc": rc["gpc"], "blocks": rc["blocks"], "keys": list(rc["keys"]),
            "unassigned": rc["unassigned"], "counts": rc["counts"],
            # The five block values these records were derived from, and the two
            # GPC masks the SM numbers were computed under: enough to narrow this
            # view to one plan's records later (`planned_view` does exactly that)
            # and to check a burnt plan file against the card it came from.
            "window": dict((blk, rc["chain1"].get(blk, 0))
                           for blk in RECONFIG_BLOCKS),
            "gpc_off_now": gpc_off_now, "gpc_off_after": gpc_off_after,
            "override_armed": rc["override_armed"], "closes": rc["closes"],
            "sm_now": sm["now"], "sm_after": sm["after"],
            "sm_gain": sm["gain"], "sm_partial": sm["partial"]}


def plan_notes(rc, keys):
    """What a plan carrying RECONFIG records has to state, one string per block.

    Said here rather than in a manual because the three things an operator can
    only learn after a cold boot are per card: which GPCs this card's byte names,
    how firmly the card's own readout says so, and the fact that the SM count
    they are comparing against today is only right because a driver-side write
    cancels the byte they are about to erase.
    """
    out = []
    for plan in rc["blocks"]:
        named = [key for key in keys if key in plan["keys"]]
        if not named:
            continue
        paid = (" and ".join(
            part for part in (
                "%d SM(s) this card's own status words withhold today"
                % plan["sm_confirmed"] if plan["sm_confirmed"] else "",
                "%d SM(s) more from the boot SM_RECONFIG_OVR stops being written "
                "(0xff on this GPC today, which is the only thing hiding them)"
                % plan["sm_insurance"] if plan["sm_insurance"] else "",
                "%d SM(s) whose status word cannot be attributed to a term while "
                "the override route is armed, planned on OPT_TPC_RECONFIG and the "
                "FF pool alone"
                % plan["sm_fused_window"] if plan["sm_fused_window"] else "") if part))
        out.append(
            "%s: chain1 blk%d 0x%04x -> 0x%04x clears the fused RECONFIG disable of "
            "%s (0x%04x of this block). Evidence: %s. What that is worth: "
            "%s. Nothing changes until SM_RECONFIG_OVR (0x820a40+4*gpc) stops being "
            "written to 0xff -- any boot with no unlocker running, or a device id its "
            "gate does not match -- which an identity change makes certain; these rows "
            "are what keeps the SM count at the fuse ceiling after that"
            % ("/".join(named), plan["block"], plan["old"], plan["new"],
               plan["tpcs"], plan["mask"],
               evidence_text(plan["evidence"]), paid))
        if plan["residual"]:
            # Every kept bit has a reason, and the two reasons are different news:
            # "nobody can explain this" versus "this plan was told to leave it".
            why = []
            unexplained = plan["residual"] & ~plan["not_carried"] & 0xffff
            if unexplained:
                why.append("0x%04x of it because this card's readout attributes "
                           "none of it to a RECONFIG TPC disable" % unexplained)
            if plan["not_carried"]:
                why.append("0x%04x of it because this plan does not carry that "
                           "field (--only/--skip)" % plan["not_carried"])
            out.append(
                "chain1 blk%d: 0x%04x of the block is left as it is (%s). A record "
                "rewrites the whole block, so the alternative to keeping it was "
                "burning bits nobody can explain (see docs/BURNING.md section 14)"
                % (plan["block"], plan["residual"], "; ".join(why)))
    return out


#: How each kind of evidence is worded in a plan note.
_EVIDENCE = {
    "status": ("OPT_TPC_RECONFIG agrees with the FF pool and this GPC's "
               "STATUS_OPT_TPC word disables the same TPC(s), with no override "
               "active"),
    "ovr-off": ("OPT_TPC_RECONFIG agrees with the FF pool, and the TPC(s) are "
                "invisible today only because SM_RECONFIG_OVR is 0xff this boot"),
    "gpc-off": ("OPT_TPC_RECONFIG agrees with the FF pool, on a GPC that is "
                "switched off today so its status word says nothing either way"),
    "fused-window": ("OPT_TPC_RECONFIG agrees with the FF pool; this snapshot was "
                     "taken with FUSE_EN_SW_OVERRIDE set, and this GPC's "
                     "STATUS_OPT_TPC word disables TPC(s) none of the four terms "
                     "explains, so the volatile CTRL_OPT term cannot be excluded as "
                     "the reason it disables the planned ones"),
}


def evidence_text(evidence):
    """How to say a set of evidence grades in prose, every grade on its own.

    Takes one grade (a GPC entry's ``evidence``), several as a list (a block's), or
    the compound string one GPC gets when its bits are justified at two grades. An
    unknown grade is a bug rather than a formatting problem, so it raises.
    """
    if isinstance(evidence, str):
        evidence = evidence.split(" + ") if evidence else []
    return " and ".join(_EVIDENCE[name] for name in evidence if name)


def sm_summary(rc, gpc_off_now, gpc_off_after=None):
    """SM counts the TPC status words support: today, and with RECONFIG gone.

    `analyze`'s ``sm_count`` is the fuse ceiling (DISABLE|DEFECTIVE only). These
    two numbers are what the card runs with and what the planned records would
    make it, both read off STATUS_OPT_TPC_GPCn -- the only readout that contains
    the RECONFIG term at all, which is why `analyze` alone could never show a +4
    (docs/BURNING.md section 14).
    """
    if gpc_off_after is None:
        gpc_off_after = gpc_off_now
    now = after = None
    if rc["read"]:
        now, after = 0, 0
        for e in rc["gpc"]:
            if not ((gpc_off_now >> e["gpc"]) & 1):
                now += (TPC_PER_GPC - popcount(e["status"])) * SM_PER_TPC
            if not ((gpc_off_after >> e["gpc"]) & 1):
                after += (TPC_PER_GPC -
                          popcount((e["status"] & ~e["clear"]) & 0xff)) * SM_PER_TPC
    return {"now": now, "after": after,
            "gain": None if now is None else after - now,
            "partial": bool(rc["read"]) and not rc["closes"]}
